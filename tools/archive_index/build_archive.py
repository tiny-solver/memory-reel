"""Build archive.sqlite3 from the index outputs (runs on the GPU machine; needs numpy).

python build_archive.py --work out --videos videos.jsonl --tags tags-carry.json \
    --people timeline-people.json --people-config people-config.json \
    --geonames geonames --root /Volumes/home/Photos --db archive.sqlite3

people-config.json (kept outside git, next to the private data):
  {"aliases": {"<tag>": "<person name>"}, "groups": {"<group>": ["<person name>", ...]}}

Order of evidence:
  date   EXIF → video creation date → Takeout photoTakenTime → file name → folder (YYYY/YYYY-MM) → file time
  place  EXIF GPS → video GPS → Takeout geoData → the closest photo in time on the same day (within 2 hours)
  people faces clustered with Chinese whispers on ArcFace similarity; names suggested from carried tags
"""

from argparse import ArgumentParser
import base64
from contextlib import closing
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import random
import re
import sqlite3
import sys
import unicodedata

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from memory_reel.archive import SCHEMA  # noqa: E402

KST = timezone(timedelta(hours=9))
NAME_DATE = re.compile(r"(?<!\d)((?:19|20)\d\d)[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])(?:[-_ T]?([01]\d|2[0-3])[-_.:]?([0-5]\d)[-_.:]?([0-5]\d))?(?!\d)")
FOLDER = re.compile(r"^((?:19|20)\d\d)/\1-(0[1-9]|1[0-2])/")
HANGUL = re.compile(r"[가-힣]")
REGIONS_KR = {"01": "제주", "03": "전북", "05": "충북", "06": "강원", "10": "부산", "11": "서울", "12": "인천",
              "13": "경기", "14": "경북", "15": "대구", "16": "전남", "17": "충남", "18": "광주", "19": "대전",
              "20": "경남", "21": "울산", "22": "세종"}
COUNTRIES_KO = {"KR": "대한민국", "JP": "일본", "VN": "베트남", "PH": "필리핀", "TH": "태국", "US": "미국", "CN": "중국",
                "TW": "대만", "HK": "홍콩", "SG": "싱가포르", "MY": "말레이시아", "ID": "인도네시아", "AT": "오스트리아",
                "DE": "독일", "FR": "프랑스", "IT": "이탈리아", "ES": "스페인", "GB": "영국", "CH": "스위스", "CZ": "체코",
                "HU": "헝가리", "AU": "호주", "NZ": "뉴질랜드", "CA": "캐나다", "GU": "괌", "MP": "사이판", "LA": "라오스",
                "KH": "캄보디아", "MO": "마카오", "NL": "네덜란드", "BE": "벨기에", "TR": "튀르키예", "AE": "아랍에미리트"}


def nfc(text):
    return unicodedata.normalize("NFC", text or "")


def lines(path):
    if not path or not Path(path).is_file():
        return
    with open(path, encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


# Dates --------------------------------------------------------------------
def local_time(value, offset):
    """EXIF and QuickTime local times are wall clock already; UTC ('Z') becomes KST."""
    try:
        moment = datetime.fromisoformat(value[:19])
    except (TypeError, ValueError):
        return None
    if moment.year < 1990 or moment.year > 2030 or (moment.year, moment.month, moment.day) == (2000, 1, 1):
        return None
    if offset == "Z":
        moment = moment.replace(tzinfo=timezone.utc).astimezone(KST).replace(tzinfo=None)
    return moment.isoformat(timespec="seconds")


def name_time(rel):
    for match in NAME_DATE.finditer(rel.rsplit("/", 1)[-1]):
        year, month, day, hh, mm, ss = match.groups()
        try:
            moment = datetime(int(year), int(month), int(day), int(hh or 12), int(mm or 0), int(ss or 0))
        except ValueError:
            continue
        if 1990 <= moment.year <= 2030:
            return moment.isoformat(timespec="seconds")
    return None


def pick_date(rel, meta, sidecar):
    if meta.get("taken") and (value := local_time(meta["taken"], meta.get("offset"))):
        return value, "exif" if meta.get("kind") == "photo" else "video"
    if sidecar and sidecar.get("taken"):
        return datetime.fromtimestamp(sidecar["taken"], KST).replace(tzinfo=None).isoformat(timespec="seconds"), "takeout"
    folder = FOLDER.match(rel)
    if (value := name_time(rel)) and (not folder or value[:7] == f"{folder[1]}-{folder[2]}"):
        return value, "filename"
    if folder:
        return f"{folder[1]}-{folder[2]}-01T00:00:00", "folder"
    return datetime.fromtimestamp(meta.get("mtime") or 0, KST).replace(tzinfo=None).isoformat(timespec="seconds"), "mtime"


def sidecar_index(path):
    """Map 'dir/filename' → Takeout sidecar."""
    found = {}
    pattern = re.compile(r"^(.+?\.(?:jpe?g|heic|heif|png|webp|gif|mp4|mov|m4v|3gp|tiff?))", re.I)
    for entry in lines(path):
        rel = nfc(entry.get("rel"))
        folder, _, name = rel.rpartition("/")
        keys = []
        if match := pattern.match(name):
            keys.append(match[1])
        if entry.get("title"):
            keys.append(nfc(entry["title"]))
        for key in keys:
            found.setdefault(f"{folder}/{key}".lower(), entry)
    return found


# Places -------------------------------------------------------------------
def hangul_name(alternates, endings, strict=True):
    """The shortest Korean name with one of the endings; with strict=False any Korean name will do."""
    names = [n for n in alternates.split(",") if HANGUL.search(n) and not re.search(r"[A-Za-z]", n)]
    pool = [n for n in names if n.endswith(endings) and not n.endswith("거리")] or ([] if strict else names)
    return min(pool, key=len) if pool else None


class Geocoder:
    """Nearest named place from GeoNames files; nothing leaves the machine."""

    def __init__(self, folder):
        folder = Path(folder)
        self.kr_adm2 = {}
        kr_points, kr_rows = [], []
        with open(folder / "KR.txt", encoding="utf-8") as stream:
            for line in stream:
                f = line.rstrip("\n").split("\t")
                name, alternates, lat, lon, cls, code, admin1, admin2 = f[1], f[3], float(f[4]), float(f[5]), f[6], f[7], f[10], f[11]
                if code == "ADM2" and (ko := hangul_name(alternates, ("시", "군", "구"))):
                    self.kr_adm2[(admin1, admin2)] = ko
                if cls == "P" and code in ("PPL", "PPLX", "PPLA", "PPLA2", "PPLA3", "PPLA4", "PPLL", "PPLC") and \
                        (ko := hangul_name(alternates, ("동", "리", "읍", "면", "가"))):
                    kr_points.append((lat, lon))
                    kr_rows.append((ko, admin1, admin2))
        self.kr = (np.radians(np.array(kr_points)), kr_rows)
        world_points, world_rows = [], []
        admin1 = {}
        with open(folder / "admin1CodesASCII.txt", encoding="utf-8") as stream:
            for line in stream:
                f = line.rstrip("\n").split("\t")
                admin1[f[0]] = f[1]
        countries = {}
        with open(folder / "countryInfo.txt", encoding="utf-8") as stream:
            for line in stream:
                if not line.startswith("#"):
                    f = line.split("\t")
                    countries[f[0]] = f[4]
        with open(folder / "cities500.txt", encoding="utf-8") as stream:
            for line in stream:
                f = line.rstrip("\n").split("\t")
                if int(f[14] or 0) < 1000 and f[8] != "KR":
                    continue
                city = hangul_name(f[3], ("시", "군", "구"), strict=f[8] == "KR") or f[2] or f[1]
                country = COUNTRIES_KO.get(f[8]) or countries.get(f[8], f[8])
                region = REGIONS_KR.get(f[10]) if f[8] == "KR" else admin1.get(f"{f[8]}.{f[10]}", "")
                world_points.append((float(f[4]), float(f[5])))
                world_rows.append((f[8], country, region or "", city))
        self.world = (np.radians(np.array(world_points)), world_rows)

    @staticmethod
    def nearest(table, lat, lon):
        points, rows = table
        la, lo = math.radians(lat), math.radians(lon)
        d = np.sin((points[:, 0] - la) / 2) ** 2 + np.cos(la) * np.cos(points[:, 0]) * np.sin((points[:, 1] - lo) / 2) ** 2
        index = int(np.argmin(d))
        return rows[index], 2 * 6371 * math.asin(math.sqrt(d[index]))

    def lookup(self, lat, lon):
        (code, country, region, city), km = self.nearest(self.world, lat, lon)
        if km > 80:
            return (country if km < 300 else "알 수 없는 곳", "", "", "")
        if code != "KR":
            return (country, region, city, "")
        (local, admin1, admin2), local_km = self.nearest(self.kr, lat, lon)
        region = REGIONS_KR.get(admin1, region)
        city = self.kr_adm2.get((admin1, admin2), city)
        return (country, region, city, local if local_km < 4 else "")


def fill_by_time(assets):
    """Give undated-place assets the place of the closest located asset on the same day (≤ 2 h)."""
    by_day = defaultdict(list)
    for asset in assets.values():
        by_day[asset["day"]].append(asset)
    filled = 0
    for items in by_day.values():
        located = [(datetime.fromisoformat(a["taken"]), a) for a in items if a.get("lat") is not None]
        if not located:
            continue
        for asset in items:
            if asset.get("lat") is not None or asset["date_source"] in ("folder", "mtime"):
                continue
            moment = datetime.fromisoformat(asset["taken"])
            gap, near = min(((abs((moment - t).total_seconds()), a) for t, a in located), key=lambda x: x[0])
            if gap <= 7200:
                asset["lat"], asset["lon"], asset["gps_source"] = near["lat"], near["lon"], "nearby"
                filled += 1
    return filled


# Faces --------------------------------------------------------------------
def chinese_whispers(vectors, threshold, k=30, rounds=25, seed=7):
    count = len(vectors)
    neighbours = []
    for start in range(0, count, 1024):
        block = vectors[start:start + 1024] @ vectors.T
        for row, sims in enumerate(block):
            index = np.argpartition(-sims, min(k, count - 1))[:k + 1]
            neighbours.append([(int(j), float(sims[j])) for j in index if j != start + row and sims[j] >= threshold])
    labels = list(range(count))
    order = list(range(count))
    rng = random.Random(seed)
    for _ in range(rounds):
        rng.shuffle(order)
        changed = 0
        for node in order:
            if not neighbours[node]:
                continue
            weight = defaultdict(float)
            for other, sim in neighbours[node]:
                weight[labels[other]] += sim
            best = max(weight.items(), key=lambda x: x[1])[0]
            if best != labels[node]:
                labels[node] = best
                changed += 1
        if changed < count * 0.001:
            break
    return labels


def merge_similar(groups, matrix, threshold):
    """Join clusters whose mean faces are alike, so a child photographed over years becomes one person."""
    centroids = []
    for members in groups:
        mean = matrix[members].mean(axis=0)
        centroids.append(mean / (np.linalg.norm(mean) + 1e-9))
    if len(centroids) < 2:
        return groups
    sims = np.stack(centroids) @ np.stack(centroids).T
    parent = list(range(len(groups)))
    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for a, b in zip(*np.nonzero(np.triu(sims, 1) >= threshold)):
        parent[root(int(a))] = root(int(b))
    merged = defaultdict(list)
    for index, members in enumerate(groups):
        merged[root(index)].extend(members)
    print("clusters", len(groups), "after merging similar", len(merged), flush=True)
    return list(merged.values())


def keep_edits(conn, old_path):
    """Carry names, confirmations, hidden flags, birthdays, merges and groups from a previous build.

    Face IDs (content ID + number) stay the same between builds, so an old person maps to the new person
    holding most of its faces. A new person whose faces mostly belonged to that old person is merged in.
    """
    old = sqlite3.connect(f"file:{old_path}?mode=ro", uri=True)
    new_person = dict(conn.execute("SELECT face, person_id FROM faces WHERE person_id IS NOT NULL"))
    sizes = Counter(new_person.values())
    old_faces = defaultdict(list)
    for face, person in old.execute("SELECT face, person_id FROM faces WHERE person_id IS NOT NULL"):
        old_faces[person].append(face)
    mapped, claimed = {}, set()
    rows = old.execute("SELECT id, name, confirmed, hidden, birth FROM persons ORDER BY confirmed DESC, id").fetchall()
    for person, name, confirmed, hidden, birth in rows:
        counts = Counter(new_person[f] for f in old_faces.get(person, ()) if f in new_person)
        if not counts:
            continue
        main = counts.most_common(1)[0][0]
        for other, shared in counts.items():
            if main in claimed:
                break
            if other != main and other not in claimed and other in sizes and shared >= 0.3 * sizes[other]:
                conn.execute("UPDATE faces SET person_id=? WHERE person_id=?", (main, other))
                conn.execute("DELETE FROM persons WHERE id=?", (other,))
                sizes[main] += sizes.pop(other)
                for face, owner in list(new_person.items()):
                    if owner == other:
                        new_person[face] = main
        if main in claimed:
            # 새 묶음 하나에 예전 인물 둘이 모였다 — 예전대로 따로 둔다(얼굴은 아래에서 예전 인물로 돌아간다).
            main = conn.execute("INSERT INTO persons(name, confirmed) VALUES (?, 0)", (name,)).lastrowid
        claimed.add(main)
        mapped[person] = main
        conn.execute("UPDATE persons SET name=?, confirmed=?, hidden=?, birth=COALESCE(?, birth) WHERE id=?",
                     (name, confirmed, hidden, birth, main))
    # 예전 색인에 있던 얼굴은 예전 인물에 그대로 둔다(화면에서 한 장씩 옮긴 것 · 묶음 밖이던 것까지).
    every_face = {face for (face,) in conn.execute("SELECT face FROM faces")}
    for person, faces in old_faces.items():
        if person in mapped:
            conn.executemany("UPDATE faces SET person_id=? WHERE face=?",
                             [(mapped[person], face) for face in faces if face in every_face])
    # 다른 경로(@키/)에서 온 새 얼굴은 이미 있던 인물에 넣지 않는다. 묶음마다 새 '인물 N'으로 두고 화면에서 합친다.
    # (아이 얼굴은 점수만으로 잘 갈리지 않아, 어린이집 앨범 얼굴이 한 아이에게 쏠렸다.)
    known = set(mapped.values())
    spill = defaultdict(list)
    for face, person in conn.execute("""SELECT f.face, f.person_id FROM faces f JOIN assets a ON a.id=f.asset_id
                                        WHERE a.rel LIKE '@%' AND f.person_id IS NOT NULL"""):
        if person in known:
            spill[person].append(face)
    number = conn.execute("SELECT max(id) FROM persons").fetchone()[0] or 0
    for person, faces in spill.items():
        number += 1
        moved = conn.execute("INSERT INTO persons(name, confirmed, cover) VALUES (?, 0, ?)",
                             (f"인물 {number}", faces[0])).lastrowid
        conn.executemany("UPDATE faces SET person_id=? WHERE face=?", [(moved, face) for face in faces])
    conn.execute("DELETE FROM persons WHERE id NOT IN (SELECT DISTINCT person_id FROM faces WHERE person_id IS NOT NULL)")
    conn.execute("""UPDATE persons SET cover=(SELECT face FROM faces WHERE person_id=persons.id ORDER BY score DESC LIMIT 1)
                    WHERE cover IS NULL OR cover NOT IN (SELECT face FROM faces WHERE person_id=persons.id)""")
    # 새로 생긴 이름 없는 인물은 예전 번호 다음부터 번호를 붙인다(같은 '인물 N' 이 둘이 되지 않게).
    used = {name for (name,) in conn.execute("SELECT name FROM persons WHERE id IN (%s)" % ",".join("?" * len(claimed)),
                                             tuple(claimed))} if claimed else set()
    number = max([int(n.split()[-1]) for n in used if re.fullmatch(r"인물 \d+", n)] + [0])
    for (person,) in conn.execute("SELECT id FROM persons WHERE name LIKE '인물 %' ORDER BY id").fetchall():
        if person not in claimed:
            number += 1
            conn.execute("UPDATE persons SET name=? WHERE id=?", (f"인물 {number}", person))
    groups = old.execute("SELECT id, name FROM person_groups").fetchall()
    if groups:
        conn.execute("DELETE FROM person_groups")
        for group, name in groups:
            group_id = conn.execute("INSERT INTO person_groups(name) VALUES (?)", (name,)).lastrowid
            members = {mapped[m] for (m,) in old.execute("SELECT person_id FROM group_members WHERE group_id=?", (group,))
                       if m in mapped}
            conn.executemany("INSERT OR IGNORE INTO group_members VALUES (?, ?)", [(group_id, m) for m in members])
    conn.executemany("""INSERT OR IGNORE INTO asset_tags SELECT id, ?, 'studio' FROM assets WHERE id=?""",
                     old.execute("SELECT name, asset_id FROM asset_tags WHERE source='studio'").fetchall())
    old.close()
    print("kept edits from", old_path, "persons", len(mapped), "groups", len(groups), flush=True)


def main():
    parser = ArgumentParser()
    for name in ("work", "videos", "tags", "people", "people-config", "geonames", "root", "db"):
        parser.add_argument("--" + name, required=name not in ("videos", "tags", "people", "people-config"))
    parser.add_argument("--threshold", type=float, default=0.5)
    parser.add_argument("--min-person", type=int, default=6)
    parser.add_argument("--source", action="append", default=[], metavar="KEY=이름=경로",
                        help='기본 경로(--root) 밖의 사진 경로. rel 이 "@KEY/" 로 시작하는 자료가 여기서 왔다')
    parser.add_argument("--keep-from", help="a previous archive.sqlite3 whose names, merges and groups to keep")
    parser.add_argument("--trash", help="trash.sqlite3 from the studio: items in it stay out of the new index")
    parser.add_argument("--merge", type=float, default=0.6, help="join clusters whose mean faces are this similar")
    args = parser.parse_args()
    work = Path(args.work)
    sources = {}
    for spec in args.source:
        key, name, path = (spec.split("=", 2) + ["", ""])[:3]
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", key) or not name or not path:
            parser.error(f"--source 는 KEY=이름=경로 입니다(KEY 는 영문 소문자 · 숫자 · -): {spec}")
        sources[key] = {"name": name, "path": path}

    # Assets
    assets = {}
    def add(meta):
        if not meta.get("rel"):
            return
        current = assets.get(meta["id"])
        # 같은 파일이 기본 사진 폴더와 다른 경로에 다 있으면 기본 사진 폴더 쪽을 쓴다.
        moved_home = (current is not None and current["rel"].startswith("@") and not meta["rel"].startswith("@")
                      and not meta.get("stub"))
        if current is None or moved_home or (current.get("stub") and not meta.get("stub")):
            assets[meta["id"]] = dict(meta)
    for meta in lines(work / "media.jsonl"):
        add(meta)  # videos not yet read by nas_videos.py stay as stubs dated by name or folder
    for meta in lines(args.videos):
        meta["kind"] = "video"
        add(meta)
    if args.trash:
        with closing(sqlite3.connect(f"file:{args.trash}?mode=ro", uri=True)) as trash:
            for (identifier,) in trash.execute("SELECT asset_id FROM removed"):
                assets.pop(identifier, None)
    sidecars = sidecar_index(work / "sidecars.jsonl")
    thumbs, previews = work / "thumbs", work / "previews"
    def valid(lat, lon):
        try:
            lat, lon = float(lat), float(lon)
        except (TypeError, ValueError):
            return False
        return math.isfinite(lat) and math.isfinite(lon) and abs(lat) <= 90 and abs(lon) <= 180 and (lat or lon)
    for identifier, meta in assets.items():
        if meta.get("lat") is not None and not valid(meta["lat"], meta.get("lon")):
            meta["lat"] = meta["lon"] = None  # broken EXIF such as 0/0
        rel = nfc(meta["rel"])
        sidecar = sidecars.get(rel.lower())
        meta["taken"], meta["date_source"] = pick_date(rel, meta, sidecar)
        meta["day"] = meta["taken"][:10]
        if meta.get("lat") is not None:
            meta["gps_source"] = "exif" if meta["kind"] == "photo" else "video"
        elif sidecar and valid(sidecar.get("lat"), sidecar.get("lon")):
            meta["lat"], meta["lon"], meta["gps_source"] = sidecar["lat"], sidecar["lon"], "takeout"
        meta["thumb"] = int((thumbs / identifier[:2] / f"{identifier}.jpg").is_file() or bool(meta.get("poster")))
        meta["preview"] = int((previews / identifier[:2] / f"{identifier}.jpg").is_file())
    nearby = fill_by_time(assets)
    print("assets", len(assets), "places filled by time", nearby, flush=True)

    geocoder = Geocoder(args.geonames)
    places = {}
    for meta in assets.values():
        if meta.get("lat") is None:
            continue
        key = geocoder.lookup(meta["lat"], meta["lon"])
        places.setdefault(key, [])
        places[key].append(meta)
    print("places", len(places), flush=True)

    # Faces
    latest = {}
    for entry in lines(work / "faces.jsonl"):
        if entry["id"] in assets:
            latest[entry["face"]] = entry  # a resumed run may write the same face again
    faces = list(latest.values())
    vectors = [np.frombuffer(base64.b64decode(f["emb"]), dtype=np.float16).astype(np.float32) for f in faces]
    matrix = np.stack(vectors) if vectors else np.zeros((0, 512), np.float32)
    matrix /= np.linalg.norm(matrix, axis=1, keepdims=True) + 1e-9
    good = np.array([f["score"] >= 0.72 and f["size"] >= 48 for f in faces], dtype=bool)
    print("faces", len(faces), "clustered", int(good.sum()), flush=True)
    labels = chinese_whispers(matrix[good], args.threshold)
    good_index = np.flatnonzero(good)
    clusters = defaultdict(list)
    for position, label in zip(good_index, labels):
        clusters[label].append(int(position))
    persons = [members for members in clusters.values() if len(members) >= args.min_person]
    persons = merge_similar(persons, matrix, args.merge)
    persons.sort(key=len, reverse=True)
    person_of = {}
    centroids = []
    for number, members in enumerate(persons):
        for position in members:
            person_of[position] = number
        centroid = matrix[members].mean(axis=0)
        centroids.append(centroid / np.linalg.norm(centroid))
    if centroids:
        centroids = np.stack(centroids)
        rest = [i for i in range(len(faces)) if i not in person_of]
        if rest:
            sims = matrix[rest] @ centroids.T
            for position, row in zip(rest, sims):
                best = int(np.argmax(row))
                if row[best] >= args.threshold + 0.05:
                    person_of[position] = best
    print("persons", len(persons), "assigned faces", len(person_of), flush=True)

    # Tags carried from the old folders and Memory Reel
    tags = defaultdict(set)
    if args.tags:
        carry = json.loads(Path(args.tags).read_text(encoding="utf-8"))
        by_rel = {nfc(m["rel"]): i for i, m in assets.items()}
        for field, source in (("memory_reel_tags", "memory-reel"), ("folder_events", "folder")):
            for rel, names in carry.get(field, {}).items():
                if (identifier := by_rel.get(nfc(rel))):
                    for name in names:
                        tags[identifier].add((nfc(name), source))
    births = {}
    if args.people and Path(args.people).is_file():
        births = {nfc(p["name"]): p.get("birth") for p in json.loads(Path(args.people).read_text(encoding="utf-8"))}

    # Suggest names: a person tag names the cluster that appears in most of its photos.
    config = {}
    if args.people_config:
        config = json.loads(Path(args.people_config).read_text(encoding="utf-8"))
    person_tags = {nfc(tag): nfc(name) for tag, name in config.get("aliases", {}).items()}
    assets_of = defaultdict(set)
    for position, number in person_of.items():
        assets_of[number].add(faces[position]["id"])
    tagged = defaultdict(set)
    for identifier, names in tags.items():
        for name, _ in names:
            if name in person_tags:
                tagged[person_tags[name]].add(identifier)
    # Tags are per photo, so compare within the period each cluster exists: of the tagged photos taken
    # in that period, how many show this face. Then pair names and clusters one to one, best pairs first,
    # because a child also appears in the photos tagged with a parent.
    day_of = {i: m["day"] for i, m in assets.items()}
    pairs = []
    for number, own in assets_of.items():
        if len(own) < args.min_person:
            continue
        days = sorted(day_of[i] for i in own)
        low, high = days[len(days) // 10], days[len(days) * 9 // 10]
        for name, ids in tagged.items():
            window = [i for i in ids if low <= day_of.get(i, "") <= high]
            if len(window) >= 20:
                pairs.append((len(own & set(window)) / len(window), len(own), name, number))
    names, used = {}, set()
    for coverage, _, name, number in sorted(pairs, reverse=True):
        if coverage >= 0.4 and name not in used and number not in names:
            names[number] = name
            used.add(name)
    print("named clusters", Counter(names.values()), flush=True)

    # Write
    db = Path(args.db)
    if db.exists():
        db.unlink()
    conn = sqlite3.connect(db)
    conn.executescript(SCHEMA)
    with conn:
        conn.executemany("INSERT INTO meta VALUES (?, ?)", [
            ("root", args.root), ("built", datetime.now(KST).isoformat(timespec="minutes")),
            ("face_model", "InsightFace buffalo_l (SCRFD + ArcFace)"), ("threshold", str(args.threshold)),
            ("sources", json.dumps(sources, ensure_ascii=False))])
        place_ids = {}
        for key, members in places.items():
            lat = sum(m["lat"] for m in members) / len(members)
            lon = sum(m["lon"] for m in members) / len(members)
            place_ids[key] = conn.execute("INSERT INTO places(country, region, city, local, lat, lon) VALUES (?,?,?,?,?,?)",
                                          (*key, lat, lon)).lastrowid
            for meta in members:
                meta["place_id"] = place_ids[key]
        conn.executemany("""INSERT OR IGNORE INTO assets(id, kind, rel, size, mtime, taken, day, date_source, width, height,
                duration, lat, lon, gps_source, place_id, camera, thumb, preview)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", [
            (i, m["kind"], m["rel"], m.get("size") or 0, m.get("mtime") or 0, m["taken"], m["day"], m["date_source"],
             m.get("width"), m.get("height"), m.get("duration"), m.get("lat"), m.get("lon"), m.get("gps_source"),
             m.get("place_id"), m.get("camera"), m["thumb"], m["preview"]) for i, m in assets.items()])
        person_ids = {}
        merged = {}
        for number in range(len(persons)):
            name = names.get(number)
            if name and name in merged:
                person_ids[number] = merged[name]
                continue
            members = [p for p, n in person_of.items() if n == number]
            cover = max(members, key=lambda p: faces[p]["score"] * min(faces[p]["size"], 160))
            person_ids[number] = conn.execute(
                "INSERT INTO persons(name, confirmed, birth, cover) VALUES (?, 0, ?, ?)",
                (name or f"인물 {number + 1}", births.get(name) if name else None, faces[cover]["face"])).lastrowid
            if name:
                merged[name] = person_ids[number]
        conn.executemany("INSERT OR IGNORE INTO faces(face, asset_id, person_id, box, score, size) VALUES (?,?,?,?,?,?)", [
            (f["face"], f["id"], person_ids.get(person_of.get(p)) if p in person_of else None,
             json.dumps(f["box"]), f["score"], f["size"]) for p, f in enumerate(faces)])
        conn.executemany("INSERT OR IGNORE INTO asset_tags VALUES (?, ?, ?)",
                         [(i, name, source) for i, names_ in tags.items() for name, source in names_])
        for group, members in config.get("groups", {}).items():
            members = [nfc(m) for m in members]
            group_id = conn.execute("INSERT INTO person_groups(name) VALUES (?)", (group,)).lastrowid
            conn.executemany("INSERT INTO group_members VALUES (?, ?)",
                             [(group_id, merged[m]) for m in members if m in merged])
    if args.keep_from and Path(args.keep_from).is_file():
        with conn:
            keep_edits(conn, args.keep_from)
    conn.execute("VACUUM")
    conn.close()
    print("built", db, flush=True)


if __name__ == "__main__":
    main()
