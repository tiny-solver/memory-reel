"""The archive index: every photo and video with its date, place, people and tags.

Built on a GPU machine by tools/archive_index/build_archive.py and read by the studio.
IDs come from file contents (size + first and last 64 KiB), so moving files keeps names, groups and tags.
"""

from collections import Counter, defaultdict
from contextlib import closing
from datetime import date
from itertools import combinations
import math
import json
from pathlib import Path
import re
import sqlite3
import unicodedata

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS places (
    id INTEGER PRIMARY KEY,
    country TEXT NOT NULL, region TEXT NOT NULL, city TEXT NOT NULL, local TEXT NOT NULL,
    lat REAL NOT NULL, lon REAL NOT NULL,
    UNIQUE(country, region, city, local)
);
CREATE TABLE IF NOT EXISTS assets (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK(kind IN ('photo','video')),
    rel TEXT NOT NULL UNIQUE,
    size INTEGER NOT NULL,
    mtime INTEGER NOT NULL,
    taken TEXT NOT NULL,
    day TEXT NOT NULL,
    date_source TEXT NOT NULL,
    width INTEGER, height INTEGER, duration REAL,
    lat REAL, lon REAL, gps_source TEXT,
    place_id INTEGER REFERENCES places(id),
    camera TEXT,
    thumb INTEGER NOT NULL DEFAULT 0,
    preview INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS assets_taken ON assets(taken);
CREATE INDEX IF NOT EXISTS assets_place ON assets(place_id);
CREATE TABLE IF NOT EXISTS persons (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    confirmed INTEGER NOT NULL DEFAULT 0,
    birth TEXT,
    hidden INTEGER NOT NULL DEFAULT 0,
    cover TEXT
);
CREATE TABLE IF NOT EXISTS faces (
    face TEXT PRIMARY KEY,
    asset_id TEXT NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    person_id INTEGER REFERENCES persons(id) ON DELETE SET NULL,
    box TEXT NOT NULL,
    score REAL NOT NULL,
    size INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS faces_person ON faces(person_id, asset_id);
CREATE INDEX IF NOT EXISTS faces_asset ON faces(asset_id);
CREATE TABLE IF NOT EXISTS person_groups (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS group_members (
    group_id INTEGER NOT NULL REFERENCES person_groups(id) ON DELETE CASCADE,
    person_id INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    PRIMARY KEY(group_id, person_id)
);
CREATE TABLE IF NOT EXISTS asset_tags (
    asset_id TEXT NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY(asset_id, name)
);
CREATE INDEX IF NOT EXISTS asset_tags_name ON asset_tags(name);
"""

ASSET_ID = re.compile(r"[a-f0-9]{20}")
FACE_ID = re.compile(r"[a-f0-9]{20}-\d{1,3}")
PAGE = 120
# Places to look for photos to remove. A person still picks each one.
CAPTURE = ("(a.kind='photo' AND (lower(a.rel) LIKE '%.png' OR lower(a.rel) LIKE '%screenshot%'"
           " OR a.rel LIKE '%스크린샷%' OR lower(a.rel) LIKE '%kakaotalk%'))")
NOFACE = ("(a.kind='photo' AND (a.camera LIKE 'Apple%' OR a.camera LIKE 'samsung%')"
          " AND NOT EXISTS (SELECT 1 FROM faces f WHERE f.asset_id=a.id)"
          " AND NOT EXISTS (SELECT 1 FROM asset_tags t WHERE t.asset_id=a.id))")
DESK_DATES = {"filename": "path", "folder": "path", "video": "video-metadata"}


# 기본 경로 밖 사진의 rel 앞머리: "@<키>/…" (사진 폴더 이름은 "@" 로 시작하지 않는다 — 색인이 건너뛴다)
SOURCE_MARK = "@"


TRIP_KM = 40  # 집에서 이만큼 떨어진 곳에서 찍은 날을 여행 · 나들이로 본다
TRIP_MIN = 15  # 이보다 적게 찍은 나들이는 묶지 않는다


def distance_km(lat1, lon1, lat2, lon2):
    rad = math.pi / 180
    h = (math.sin((lat2 - lat1) * rad / 2) ** 2
         + math.cos(lat1 * rad) * math.cos(lat2 * rad) * math.sin((lon2 - lon1) * rad / 2) ** 2)
    return 12742 * math.asin(math.sqrt(h))


def nfc(text):
    return unicodedata.normalize("NFC", text or "")


def fold(text):
    return nfc(text).casefold()


HINTS = """
CREATE TABLE IF NOT EXISTS face_hints (
    face TEXT PRIMARY KEY REFERENCES faces(face) ON DELETE CASCADE,
    person_id INTEGER NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
    score REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS face_hints_person ON face_hints(person_id, score);
"""


def connect(path, *, create=False):
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    if create:
        conn.executescript(SCHEMA)
    if create or not conn.execute("SELECT 1 FROM sqlite_master WHERE name='face_hints'").fetchone():
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='faces'").fetchone():
            conn.executescript(HINTS)
    return conn


def place_label(row):
    if row["place_id"] is None:
        return None
    parts = [row["local"], row["city"], row["region"] if row["country"] == "대한민국" else row["country"]]
    seen, label = set(), []
    for part in parts:
        if part and part not in seen:
            seen.add(part)
            label.append(part)
    return " · ".join(label)


def item(row):
    return {"id": row["id"], "kind": row["kind"], "taken": row["taken"], "day": row["day"],
            "dateSource": row["date_source"], "width": row["width"], "height": row["height"],
            "duration": row["duration"], "place": place_label(row), "name": nfc(row["rel"].rsplit("/", 1)[-1])}


class Archive:
    """Read and edit queries for the studio."""

    def __init__(self, path):
        self.path = path
        self.marked = lambda: []  # set by the studio: IDs picked for removal

    def open(self):
        return closing(connect(self.path))

    def ready(self):
        return self.path.is_file()

    def root(self):
        with self.open() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key='root'").fetchone()
        return row[0] if row else None

    def sources(self):
        """색인한 사진 경로들. 기본 경로(root) 밖의 것은 rel 이 "@<키>/" 로 시작한다."""
        with self.open() as conn:
            meta = dict(conn.execute("SELECT key, value FROM meta WHERE key IN ('root', 'sources')").fetchall())
        extra = json.loads(meta.get("sources") or "{}")
        return {"": {"name": "NAS 사진", "path": meta.get("root") or ""}, **extra}

    def source_counts(self):
        with self.open() as conn:
            counts = dict(conn.execute(
                "SELECT CASE WHEN rel LIKE '@%' THEN substr(rel, 2, instr(rel, '/') - 2) ELSE '' END, count(*) "
                "FROM assets GROUP BY 1").fetchall())
        return [{"key": key, "name": source["name"], "path": source["path"], "cached": False,
                 "count": counts.get(key, 0)} for key, source in self.sources().items()]

    def locate(self, rel):
        """rel 을 (경로 뿌리, 뿌리 아래 상대 경로)로 나눈다."""
        if rel.startswith(SOURCE_MARK):
            key, _, rest = rel[1:].partition("/")
            source = self.sources().get(key)
            if not source or not key:
                raise FileNotFoundError("색인에 없는 사진 경로입니다.")
            return Path(source["path"]), rest
        return Path(self.root() or "/"), rel

    def asset_row(self, identifier):
        if not ASSET_ID.fullmatch(identifier):
            raise ValueError("자료 번호가 올바르지 않습니다.")
        with self.open() as conn:
            row = conn.execute("SELECT * FROM assets WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise FileNotFoundError("색인에서 이 자료를 찾을 수 없습니다.")
        return row

    def summary(self):
        with self.open() as conn:
            counts = dict(conn.execute("SELECT kind, count(*) FROM assets GROUP BY kind").fetchall())
            meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
            persons = conn.execute("SELECT count(*) FROM persons WHERE hidden=0").fetchone()[0]
            places = conn.execute("SELECT count(DISTINCT place_id) FROM assets WHERE place_id IS NOT NULL").fetchone()[0]
            located = conn.execute("SELECT count(*) FROM assets WHERE place_id IS NOT NULL").fetchone()[0]
            albums = conn.execute("SELECT count(DISTINCT name) FROM asset_tags").fetchone()[0]
        return {"photos": counts.get("photo", 0), "videos": counts.get("video", 0), "persons": persons,
                "places": places, "located": located, "albums": albums, "built": meta.get("built"),
                "faceModel": meta.get("face_model")}

    def filter_clause(self, query):
        get = lambda key: (query.get(key) or [""])[0]
        clauses, params, title = [], [], None
        if person := get("person"):
            clauses.append("a.id IN (SELECT asset_id FROM faces WHERE person_id=?)")
            params.append(int(person))
        if group := get("group"):
            members = [r[0] for r in self._group_members(int(group))]
            if not members:
                clauses.append("0")
            elif get("together") == "1":
                for member in members:
                    clauses.append("a.id IN (SELECT asset_id FROM faces WHERE person_id=?)")
                    params.append(member)
            else:
                clauses.append(f"a.id IN (SELECT asset_id FROM faces WHERE person_id IN ({','.join('?' * len(members))}))")
                params.extend(members)
        if tag := get("tag"):
            clauses.append("a.id IN (SELECT asset_id FROM asset_tags WHERE name=? OR name LIKE ? ESCAPE '\\')")
            escaped = tag.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            params.extend((tag, escaped + "/%"))
        for key in ("country", "region", "city", "local"):
            if value := get(key):
                clauses.append(f"p.{key}=?")
                params.append(value)
        if get("place") == "none":
            clauses.append("a.place_id IS NULL")
        if kind := get("kind"):
            if kind not in ("photo", "video"):
                raise ValueError("자료 종류를 다시 골라 주세요.")
            clauses.append("a.kind=?")
            params.append(kind)
        if trash := get("trash"):
            if trash == "marked":
                clauses.append("a.id IN (SELECT value FROM json_each(?))")
                params.append(json.dumps(self.marked()))
            elif trash in ("capture", "noface"):
                clauses.append(CAPTURE if trash == "capture" else NOFACE)
            else:
                raise ValueError("보기를 다시 골라 주세요.")
        for key, op in (("from", ">="), ("to", "<=")):
            if value := get(key):
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                    raise ValueError("날짜를 다시 골라 주세요.")
                clauses.append(f"a.day {op} ?")
                params.append(value)
        if people := get("people"):
            ids = [int(x) for x in people.split(",") if x.isdigit()][:12]
            clauses.append(f"a.id IN (SELECT asset_id FROM faces WHERE person_id IN ({','.join('?' * len(ids))}))" if ids else "0")
            params.extend(ids)
        if year := get("year"):
            if not re.fullmatch(r"\d{4}", year):
                raise ValueError("연도를 다시 골라 주세요.")
            clauses.append("a.day BETWEEN ? AND ?")
            params.extend((year + "-01-01", year + "-12-31"))
        return (" WHERE " + " AND ".join(clauses)) if clauses else "", params

    def _group_members(self, group):
        with self.open() as conn:
            return conn.execute("SELECT person_id FROM group_members WHERE group_id=?", (group,)).fetchall()

    def timeline(self, query):
        where, params = self.filter_clause(query)
        before = (query.get("before") or [""])[0]
        order = "ASC" if (query.get("order") or [""])[0] == "oldest" else "DESC"
        base = f"FROM assets a LEFT JOIN places p ON p.id=a.place_id{where}"
        with self.open() as conn:
            months = [{"month": r[0], "count": r[1]} for r in conn.execute(
                f"SELECT substr(a.day,1,7) AS m, count(*) {base} GROUP BY m ORDER BY m {order}", params)]
            page_where, page_params = where, list(params)
            if before:
                op = ">" if order == "ASC" else "<"
                page_where += (" AND " if where else " WHERE ") + f"(a.taken || a.id) {op} ?"
                page_params.append(before)
            rows = conn.execute(
                f"SELECT a.*, p.country, p.region, p.city, p.local FROM assets a LEFT JOIN places p ON p.id=a.place_id"
                f"{page_where} ORDER BY a.taken {order}, a.id {order} LIMIT ?", (*page_params, PAGE)).fetchall()
        items = [item(r) for r in rows]
        cursor = rows[-1]["taken"] + rows[-1]["id"] if len(rows) == PAGE else None
        return {"total": sum(m["count"] for m in months), "months": months, "items": items, "next": cursor}

    def desk_filters(self):
        with self.open() as conn:
            tags = [r[0] for r in conn.execute("SELECT DISTINCT name FROM asset_tags WHERE source<>'folder' ORDER BY name LIMIT 80")]
            years = [r[0] for r in conn.execute("SELECT DISTINCT substr(day,1,4) AS y FROM assets ORDER BY y DESC")]
        return tags, years

    def desk_page(self, query, size):
        """One page of the reel desk. `after` is the cursor of the last item already shown."""
        get = lambda key: (query.get(key) or [""])[0]
        chosen = {key: [get(key)] for key in ("tag", "year")}
        chosen["kind"] = [{"all": "", "": "photo"}.get(get("media"), get("media"))]
        where, params = self.filter_clause(chosen)
        clauses = [where.removeprefix(" WHERE ")] if where else []
        if path := get("source"):
            key = next((k for k, s in self.sources().items() if s["path"] == path), None)
            if key is None:
                raise ValueError("색인에 없는 사진 경로입니다.")
            clauses.append("a.rel LIKE ?" if key else "a.rel NOT LIKE ?")
            params = [*params, f"{SOURCE_MARK}{key}/%" if key else f"{SOURCE_MARK}%"]
        if text := fold(get("q").strip()[:180]):
            clauses.append("""(instr(fold(a.rel), ?) > 0
                OR a.id IN (SELECT asset_id FROM asset_tags WHERE instr(fold(name), ?) > 0)
                OR a.id IN (SELECT f.asset_id FROM faces f JOIN persons n ON n.id=f.person_id
                            WHERE n.hidden=0 AND instr(fold(n.name), ?) > 0))""")
            params = [*params, text, text, text]
        base = "FROM assets a" + (" WHERE " + " AND ".join(clauses) if clauses else "")
        order, op = ("ASC", ">") if get("sort") == "oldest" else ("DESC", "<")
        page, page_params = base, list(params)
        if after := get("after"):
            taken, _, identifier = after.rpartition("|")
            if not taken or not ASSET_ID.fullmatch(identifier):
                raise ValueError("목록을 새로고침해 주세요.")
            page += (" AND " if clauses else " WHERE ") + f"(a.taken, a.id) {op} (?, ?)"
            page_params += [taken, identifier]
        with self.open() as conn:
            conn.create_function("fold", 1, fold, deterministic=True)
            total = conn.execute(f"SELECT count(*) {base}", params).fetchone()[0]
            rows = conn.execute(f"SELECT a.* {page} ORDER BY a.taken {order}, a.id {order} LIMIT ?",
                                (*page_params, size + 1)).fetchall()
            more, rows = len(rows) > size, rows[:size]
            tags = {}
            for identifier, name in conn.execute(
                    f"SELECT asset_id, name FROM asset_tags WHERE asset_id IN ({','.join('?' * len(rows))}) ORDER BY name",
                    [r["id"] for r in rows]):
                tags.setdefault(identifier, []).append(name)
        items = []
        for row in rows:
            identifier, video = row["id"], row["kind"] == "video"
            entry = {"id": identifier, "kind": row["kind"], "title": nfc(Path(row["rel"]).stem), "day": row["day"],
                     "dateSource": DESK_DATES.get(row["date_source"], row["date_source"]), "tags": tags.get(identifier, []),
                     "thumbnail": f"/api/{'recording' if video else 'photo'}/{identifier}" + ("/poster" if video else "")}
            if video:
                entry["stream"] = f"/api/recording/{identifier}"
            items.append(entry)
        return {"total": total, "items": items, "next": f"{rows[-1]['taken']}|{rows[-1]['id']}" if more else None}

    def tag_assets(self, label, ids):
        label = nfc(label.strip())
        marks = ",".join("?" * len(ids))
        with self.open() as conn, conn:
            found = conn.execute(f"SELECT count(*) FROM assets WHERE id IN ({marks})", ids).fetchone()[0]
            if found != len(ids):
                raise ValueError("색인에 없는 자료가 있습니다. 목록을 새로고침해 주세요.")
            conn.executemany("INSERT OR IGNORE INTO asset_tags VALUES (?, ?, 'studio')", [(i, label) for i in ids])
        return {"tag": label, "photos": len(ids)}

    def month_cursor(self, query):
        """The cursor that starts a timeline at a chosen month."""
        month = (query.get("month") or [""])[0]
        if not re.fullmatch(r"\d{4}-\d\d", month):
            raise ValueError("월을 다시 골라 주세요.")
        order = (query.get("order") or [""])[0]
        return {"before": (month + "-00" if order == "oldest" else month + "-99")}

    def people(self):
        with self.open() as conn:
            rows = conn.execute("""
                SELECT p.id, p.name, p.confirmed, p.birth, p.hidden, p.cover,
                       (SELECT count(*) FROM face_hints h WHERE h.person_id=p.id) AS hints,
                       count(DISTINCT f.asset_id) AS assets, min(a.day) AS first, max(a.day) AS last
                FROM persons p JOIN faces f ON f.person_id=p.id JOIN assets a ON a.id=f.asset_id
                GROUP BY p.id ORDER BY p.confirmed DESC, assets DESC
            """).fetchall()
            groups = conn.execute("""
                SELECT g.id, g.name, group_concat(m.person_id) AS members FROM person_groups g
                LEFT JOIN group_members m ON m.group_id=g.id GROUP BY g.id ORDER BY g.name
            """).fetchall()
        return {"people": [dict(r) for r in rows],
                "groups": [{"id": g["id"], "name": g["name"],
                            "members": [int(x) for x in (g["members"] or "").split(",") if x]} for g in groups]}

    def places(self):
        with self.open() as conn:
            rows = conn.execute("""
                SELECT p.country, p.region, p.city, p.local, count(*) AS n, min(a.day) AS first, max(a.day) AS last,
                       (SELECT b.id FROM assets b WHERE b.place_id=p.id AND b.thumb=1 ORDER BY b.taken DESC LIMIT 1) AS cover
                FROM assets a JOIN places p ON p.id=a.place_id GROUP BY p.id ORDER BY n DESC
            """).fetchall()
            unknown = conn.execute("SELECT count(*) FROM assets WHERE place_id IS NULL").fetchone()[0]
        return {"places": [dict(r) for r in rows], "unknown": unknown}

    def albums(self):
        with self.open() as conn:
            rows = conn.execute("""
                SELECT t.name, t.source, count(*) AS n, min(a.day) AS first, max(a.day) AS last,
                       (SELECT u.asset_id FROM asset_tags u JOIN assets b ON b.id=u.asset_id
                        WHERE u.name=t.name AND b.thumb=1 ORDER BY b.taken LIMIT 1) AS cover
                FROM asset_tags t JOIN assets a ON a.id=t.asset_id GROUP BY t.name ORDER BY last DESC
            """).fetchall()
        return {"albums": [dict(r) for r in rows]}

    def trips(self):
        """집에서 40 km 넘게 떨어진 곳에서 찍은 날을 이어 여행 · 나들이로 묶는다(2일 넘게 비면 끊는다)."""
        with self.open() as conn:
            rows = conn.execute("""SELECT a.id, a.day, a.thumb, p.country, p.region, p.city, p.lat, p.lon
                                   FROM assets a LEFT JOIN places p ON p.id=a.place_id""").fetchall()
        located = [r for r in rows if r["lat"] is not None]
        if not located:
            return {"trips": [], "home": None}
        home = Counter((r["region"], r["city"]) for r in located).most_common(1)[0][0]
        near = [r for r in located if (r["region"], r["city"]) == home]
        lat, lon = sum(r["lat"] for r in near) / len(near), sum(r["lon"] for r in near) / len(near)
        per_day, located_day = Counter(r["day"] for r in rows), defaultdict(list)
        for r in located:
            located_day[r["day"]].append(r)
        away = {}
        for day, items in located_day.items():
            far = [r for r in items if distance_km(lat, lon, r["lat"], r["lon"]) > TRIP_KM]
            if len(far) >= max(3, len(items) / 2):
                away[day] = far
        runs, current = [], []
        for day in sorted(away):
            if current and (date.fromisoformat(day) - date.fromisoformat(current[-1])).days > 2:
                runs.append(current)
                current = []
            current.append(day)
        if current:
            runs.append(current)
        trips = []
        for days in runs:
            count = sum(per_day[d] for d in days)
            if count < TRIP_MIN:
                continue
            far = [r for d in days for r in away[d]]
            abroad = Counter(r["country"] for r in far).most_common(1)[0][0]
            towns = [t for t, _ in Counter(r["city"] or r["region"] for r in far if r["country"] == abroad).most_common(2) if t]
            place = " · ".join(([abroad] if abroad != "대한민국" else []) + towns[:1 if abroad != "대한민국" else 2])
            first, last = days[0], days[-1]
            cover = next((r["id"] for r in far if r["thumb"]), far[0]["id"])
            trips.append({"first": first, "last": last, "days": (date.fromisoformat(last) - date.fromisoformat(first)).days + 1,
                          "count": count, "place": place, "abroad": abroad != "대한민국", "cover": cover,
                          "title": f"{int(first[:4])}년 {int(first[5:7])}월 · {place}"})
        trips.reverse()
        return {"trips": trips, "home": " ".join(x for x in home if x)}

    def family_candidates(self):
        """이름 없는 인물 가운데 서로 가장 자주 함께 나오는 둘을 잇고, 그 둘과 주로 나오는 사람을 붙인다(6명까지).
        이미 이름을 붙였거나 그룹에 넣은 사람은 뺀다. 다른 경로(@)의 사진은 세지 않는다."""
        with self.open() as conn:
            names = dict(conn.execute("SELECT id, name FROM persons WHERE hidden=0"))
            covers = dict(conn.execute("SELECT id, cover FROM persons"))
            known = {p for p, n in names.items() if not n.startswith("인물 ")}
            known |= {p for (p,) in conn.execute("SELECT person_id FROM group_members")}
            together = defaultdict(set)
            for asset, person in conn.execute("""SELECT f.asset_id, f.person_id FROM faces f JOIN assets a ON a.id=f.asset_id
                                                 WHERE f.person_id IS NOT NULL AND a.rel NOT LIKE '@%'"""):
                if person in names:
                    together[asset].add(person)
        size = Counter(p for people in together.values() for p in people)
        pairs = defaultdict(Counter)
        for people in together.values():
            people = [p for p in people if size[p] >= 20]
            for x, y in combinations(people, 2):
                pairs[x][y] += 1
                pairs[y][x] += 1
        def partner(p):
            return next(((q, n) for q, n in pairs[p].most_common() if q not in known), (None, 0))
        candidates = sorted((p for p in size if size[p] >= 20 and p not in known), key=lambda p: -size[p])
        groups, used = [], set()
        for p in candidates:
            q, n = partner(p)
            if p in used or q is None or q in used or partner(q)[0] != p or n < 10 or n < 0.3 * min(size[p], size[q]):
                continue
            members = [p, q]
            for r in candidates:
                b, m = partner(r)
                if len(members) < 6 and r not in used and r not in members and b in members and m >= 10 and m >= 0.3 * size[r]:
                    members.append(r)
            used.update(members)
            shared = sum(1 for people in together.values() if len(people & set(members)) >= 2)
            with_known = sum(1 for people in together.values() if people & set(members) and people & known)
            groups.append({"members": [{"id": m, "name": names[m], "cover": covers.get(m), "assets": size[m]} for m in members],
                           "together": shared, "withFamily": with_known})
        return {"candidates": groups[:20]}

    def asset(self, identifier):
        row = self.asset_row(identifier)
        with self.open() as conn:
            place = conn.execute("SELECT * FROM places WHERE id=?", (row["place_id"],)).fetchone()
            faces = conn.execute("""
                SELECT f.face, f.box, f.person_id, p.name, p.confirmed FROM faces f
                LEFT JOIN persons p ON p.id=f.person_id AND p.hidden=0 WHERE f.asset_id=? ORDER BY f.face
            """, (identifier,)).fetchall()
            tags = [r[0] for r in conn.execute("SELECT name FROM asset_tags WHERE asset_id=? ORDER BY name", (identifier,))]
        data = dict(row)
        data["rel"] = nfc(data["rel"])
        data["place"] = dict(place) if place else None
        data["faces"] = [dict(f) for f in faces]
        data["tags"] = tags
        return data

    # Edits -----------------------------------------------------------------
    def edit_person(self, data):
        person = data.get("id")
        if type(person) is not int:
            raise ValueError("인물을 다시 골라 주세요.")
        with self.open() as conn, conn:
            if "name" in data:
                name = data["name"]
                if not isinstance(name, str) or not name.strip() or len(name) > 40:
                    raise ValueError("40자 이내의 이름을 적어 주세요.")
                conn.execute("UPDATE persons SET name=?, confirmed=1 WHERE id=?", (name.strip(), person))
            if "confirmed" in data:
                conn.execute("UPDATE persons SET confirmed=? WHERE id=?", (1 if data["confirmed"] else 0, person))
            if "hidden" in data:
                conn.execute("UPDATE persons SET hidden=? WHERE id=?", (1 if data["hidden"] else 0, person))
            if "birth" in data:
                birth = data["birth"] or None
                if birth is not None and not re.fullmatch(r"\d{4}(-\d\d-\d\d)?", str(birth)):
                    raise ValueError("생일은 2000-01-31 처럼 적어 주세요.")
                conn.execute("UPDATE persons SET birth=? WHERE id=?", (birth, person))
        return {"ok": True}

    def merge(self, data):
        target, sources = data.get("into"), data.get("ids")
        if type(target) is not int or not isinstance(sources, list) or not all(type(s) is int for s in sources):
            raise ValueError("합칠 인물을 다시 골라 주세요.")
        sources = [s for s in sources if s != target]
        if not sources:
            raise ValueError("합칠 다른 인물을 골라 주세요.")
        marks = ",".join("?" * len(sources))
        with self.open() as conn, conn:
            conn.execute(f"UPDATE faces SET person_id=? WHERE person_id IN ({marks})", (target, *sources))
            conn.execute(f"""INSERT OR IGNORE INTO group_members(group_id, person_id)
                SELECT group_id, ? FROM group_members WHERE person_id IN ({marks})""", (target, *sources))
            conn.execute(f"DELETE FROM persons WHERE id IN ({marks})", sources)
        return {"ok": True, "id": target}

    def hints(self, query):
        """이 사람일 수도 있는 얼굴(같은 시기 얼굴과 닮은 순). 사람이 보고 맞는 것만 넣는다."""
        person = int((query.get("person") or ["0"])[0])
        with self.open() as conn:
            total = conn.execute("SELECT count(*) FROM face_hints WHERE person_id=?", (person,)).fetchone()[0]
            rows = conn.execute("""SELECT h.face, h.score, a.id AS asset, a.day FROM face_hints h
                                   JOIN faces f ON f.face=h.face JOIN assets a ON a.id=f.asset_id
                                   WHERE h.person_id=? ORDER BY h.score DESC LIMIT 60""", (person,)).fetchall()
        return {"total": total, "faces": [dict(r) for r in rows]}

    def answer_hints(self, data):
        person, yes, no = data.get("person"), data.get("yes") or [], data.get("no") or []
        if type(person) is not int or not all(isinstance(f, str) and FACE_ID.fullmatch(f) for f in yes + no):
            raise ValueError("얼굴을 다시 골라 주세요.")
        with self.open() as conn, conn:
            conn.executemany("UPDATE faces SET person_id=? WHERE face=?", [(person, f) for f in yes])
            conn.executemany("DELETE FROM face_hints WHERE face=? AND person_id=?", [(f, person) for f in yes + no])
        return {"ok": True, "added": len(yes)}

    def move_face(self, data):
        face, person = data.get("face"), data.get("person")
        if not isinstance(face, str) or not FACE_ID.fullmatch(face) or (person is not None and type(person) is not int):
            raise ValueError("얼굴과 인물을 다시 골라 주세요.")
        with self.open() as conn, conn:
            conn.execute("UPDATE faces SET person_id=? WHERE face=?", (person, face))
        return {"ok": True}

    def edit_group(self, data):
        with self.open() as conn, conn:
            group = data.get("id")
            if group is None:
                name = data.get("name")
                if not isinstance(name, str) or not name.strip() or len(name) > 40:
                    raise ValueError("40자 이내의 그룹 이름을 적어 주세요.")
                group = conn.execute("INSERT INTO person_groups(name) VALUES (?)", (name.strip(),)).lastrowid
            elif type(group) is not int:
                raise ValueError("그룹을 다시 골라 주세요.")
            if data.get("delete"):
                conn.execute("DELETE FROM person_groups WHERE id=?", (group,))
                return {"ok": True}
            if isinstance(data.get("rename"), str) and data["rename"].strip():
                conn.execute("UPDATE person_groups SET name=? WHERE id=?", (data["rename"].strip()[:40], group))
            members = data.get("members")
            if members is not None:
                if not isinstance(members, list) or not all(type(m) is int for m in members):
                    raise ValueError("그룹 인물을 다시 골라 주세요.")
                conn.execute("DELETE FROM group_members WHERE group_id=?", (group,))
                conn.executemany("INSERT OR IGNORE INTO group_members VALUES (?, ?)", [(group, m) for m in members])
        return {"ok": True, "id": group}
