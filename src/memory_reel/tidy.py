"""Tidy a photo library by the rules in docs/photo-rules.md.

`plan` reads the library and writes what would move. `apply` moves files and writes a manifest.
`undo` reads manifests back. Nothing is deleted.
"""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import unicodedata
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageOps

from . import catalog

PHOTOS = catalog.EXTENSIONS
VIDEOS = frozenset({".mp4", ".m4v", ".mov", ".3gp", ".avi", ".mts"})
SIDECARS = frozenset({".json", ".aae", ".xmp"})
UNDATED = "날짜확인"
QUARANTINE_PREFIX = "정리-"
ORIGINALS_BEFORE_FIX = "방향고침-원본"
DATED = re.compile(r"^(\d{4})/(\d{4})-(\d{2})/")
BANDS = 8
NEAR_BITS = 12
NEAR_LUMA = 14.0
SAME_SIZE_LUMA = 2.0
MB = 1 << 20


def nfc(text):
    return unicodedata.normalize("NFC", text)


def camera_default(day):
    return day.year in (2000, 2001, 2002) and day.month == 1 and day.day in (1, 2)


def usable(moment):
    return moment if moment and 1990 <= moment.year <= datetime.now().year + 1 and not camera_default(moment) else None


def quick_hash(path):
    digest = sha256()
    size = path.stat().st_size
    with path.open("rb") as handle:
        digest.update(handle.read(MB))
        if size > 2 * MB:
            handle.seek(-MB, os.SEEK_END)
            digest.update(handle.read(MB))
    digest.update(str(size).encode())
    return digest.hexdigest()


def full_hash(path):
    digest = sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(4 * MB), b""):
            digest.update(block)
    return digest.hexdigest()


def takeout_time(path, zone):
    for candidate in (path.with_name(path.name + ".json"), path.with_name(path.name + ".supplemental-metadata.json"),
                      path.with_suffix(".json")):
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
            stamp = int(data["photoTakenTime"]["timestamp"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        return datetime.fromtimestamp(stamp, timezone.utc).astimezone(zone).replace(tzinfo=None)
    return None


def video_time(path, zone):
    try:
        output = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags:stream_tags", "-of", "json",
                                 str(path)], capture_output=True, check=True, text=True, timeout=30)
        metadata = json.loads(output.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    tag_sets = [metadata.get("format", {}).get("tags", {})] + [s.get("tags", {}) for s in metadata.get("streams", [])]
    for wanted in ("com.apple.quicktime.creationdate", "creation_time"):
        for tags in tag_sets:
            value = {k.lower(): v for k, v in tags.items()}.get(wanted)
            if not value:
                continue
            try:
                moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                continue
            if moment.tzinfo:
                moment = moment.astimezone(zone).replace(tzinfo=None)
            if usable(moment):
                return moment
    return None


NAME_TIME = re.compile(r"(?<!\d)(20\d\d)(\d\d)(\d\d)[_-]?(\d\d)(\d\d)(\d\d)\d{0,3}(?!\d)")
NAME_EPOCH_MS = re.compile(r"(?<!\d)(1[2-7]\d{11})(?!\d)")


def name_time(name, zone):
    """Times written into file names: 20231006160422025 (phone, messenger) or 1570319412552 (Unix ms, KakaoTalk)."""
    if found := NAME_TIME.search(name):
        try:
            return usable(datetime(*map(int, found.groups())))
        except ValueError:
            pass
    if found := NAME_EPOCH_MS.search(name):
        moment = datetime.fromtimestamp(int(found[1]) / 1000, tz=timezone.utc)
        return usable(moment.astimezone(zone).replace(tzinfo=None) if zone else moment.replace(tzinfo=None))
    return None


def path_day(parts):
    for part in reversed(parts):
        found = catalog.dated_path(Path(part))
        if found and usable(datetime.fromisoformat(found)):
            return datetime.fromisoformat(found)
    return None


def read_file(root, rel, zone):
    """Date evidence, size, and (for photos) a display-orientation fingerprint."""
    path = root / rel
    item = {"rel": rel, "size": path.stat().st_size, "kind": "photo" if path.suffix.lower() in PHOTOS else "video"}
    moment, source = None, None
    if item["kind"] == "photo":
        try:
            with Image.open(path) as image:
                moment = usable(catalog.camera_time(image))
                source = "exif" if moment else None
                sub = image.getexif().get_ifd(catalog.EXIF_SUB_IFD).get(37521)
                item["subsec"] = str(sub).strip() if sub else None
                width, height = image.size
                if image.getexif().get(274) in (5, 6, 7, 8):
                    width, height = height, width
                item["pixels"] = width * height
                image.draft("RGB", (128, 128))
                upright = ImageOps.exif_transpose(image).convert("RGB")
                item["prints"] = [catalog.fingerprint(upright.rotate(-90 * turn, expand=True)).hex()
                                  for turn in range(4)]
        except (OSError, ValueError, SyntaxError):
            item["unreadable"] = True
    else:
        moment = video_time(path, zone)
        source = "video-metadata" if moment else None
    if not moment and (moment := takeout_time(path, zone)):
        source = "takeout"
    if not moment and (moment := name_time(Path(rel).name, zone)):
        source = "file-name"
    if not moment and (moment := path_day([Path(rel).name])):
        source = "file-name"
    if not moment and (moment := path_day(Path(rel).parts[:-1])):
        source = "folder-name"
    item["taken"] = moment.isoformat() if moment else None
    item["date_source"] = source
    return item


def library(root, quarantine):
    """Group each main file with its sidecars and Live Photo video (sidecars-follow)."""
    groups = defaultdict(list)
    for folder, dirs, names in os.walk(root):
        folder = Path(folder)
        dirs[:] = sorted(d for d in dirs if not d.startswith((".", "@")) and folder / d != quarantine)
        for name in sorted(names):
            if name.startswith("."):
                continue
            path = folder / name
            stem = nfc(name).split(".")[0].casefold()
            groups[(folder, stem)].append(path)
    units = []
    for paths in groups.values():
        photos = [p for p in paths if p.suffix.lower() in PHOTOS]
        videos = [p for p in paths if p.suffix.lower() in VIDEOS]
        extras = [p for p in paths if p.suffix.lower() in SIDECARS]
        mains = photos or videos
        if not mains:
            continue
        for i, main in enumerate(mains):
            followers = [p for p in extras if nfc(p.name).casefold().startswith(nfc(main.name).casefold())]
            if i == 0:
                followers += [p for p in extras if p not in followers and
                              not any(nfc(p.name).casefold().startswith(nfc(m.name).casefold()) for m in mains)]
                if photos:
                    followers += videos
            units.append((main.relative_to(root).as_posix(), [f.relative_to(root).as_posix() for f in followers]))
    return units


def band_keys(hex_print):
    bits = bytes.fromhex(hex_print)[:32]
    step = 32 // BANDS
    return [(band, bits[band * step:(band + 1) * step]) for band in range(BANDS)]


def near(a, b):
    hashes, luma = catalog.distance(bytes.fromhex(a), bytes.fromhex(b))
    return hashes <= NEAR_BITS and luma <= NEAR_LUMA


def duplicate_groups(items):
    """Union exact copies, recompressed copies, and rotated copies. Returns {root: (members, kind)}."""
    parent = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    turns = {}

    def join(a, b, turn):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra
        turns[(a, b)] = turn

    by_size = defaultdict(list)
    for rel, item in items.items():
        by_size[(item["kind"], item["size"])].append(rel)
    hashed = {}
    for rels in by_size.values():
        if len(rels) > 1:
            for rel in rels:
                hashed.setdefault(full_hash(items[rel]["path"]), []).append(rel)
    for rels in hashed.values():
        for other in rels[1:]:
            join(rels[0], other, 0)

    buckets = defaultdict(set)
    photos = [rel for rel, item in items.items() if item.get("prints")]
    for rel in photos:
        for key in band_keys(items[rel]["prints"][0]):
            buckets[key].add(rel)
    for rel in photos:
        prints = items[rel]["prints"]
        for turn in range(4):
            candidates = set()
            for key in band_keys(prints[turn]):
                candidates |= buckets.get(key, set())
            for other in candidates:
                if other <= rel or find(other) == find(rel) and turn == 0:
                    continue
                if near(prints[turn], items[other]["prints"][0]) and not burst(rel, other, prints[turn], items):
                    join(rel, other, turn)
    members = defaultdict(list)
    for rel in items:
        members[find(rel)].append(rel)
    rotated = {find(a) for (a, b), turn in turns.items() if turn}
    return {head: (sorted(rels), "rotated" if head in rotated else "copy")
            for head, rels in members.items() if len(rels) > 1}


def burst(a, b, print_a, items):
    """Frames from a burst share a size but differ slightly in brightness samples. A recompressed
    copy at the same size keeps them nearly identical (difference-hash bits alone are noisy here)."""
    if items[a].get("pixels") != items[b].get("pixels"):
        return False
    _, luma = catalog.distance(bytes.fromhex(print_a), bytes.fromhex(items[b]["prints"][0]))
    return luma > SAME_SIZE_LUMA


def best(rels, items):
    """keep-best: most pixels, then larger file, then earlier capture, then shorter path."""
    return min(rels, key=lambda r: (-items[r].get("pixels", 0), -items[r]["size"], items[r]["taken"] or "9999",
                                    len(r), r))


def same_moment(rels, items):
    """Copies of one shot carry the same capture time, to the fraction of a second when recorded."""
    stamps = {(items[r]["taken"], items[r].get("subsec")) for r in rels
              if items[r]["taken"] and items[r]["date_source"] in ("exif", "video-metadata")}
    times = {taken for taken, _ in stamps}
    subsecs = {sub for _, sub in stamps if sub}
    return len(times) <= 1 and len(subsecs) <= 1


def destination(rel, item):
    if item["taken"]:
        taken = datetime.fromisoformat(item["taken"])
        folder = f"{taken:%Y}/{taken:%Y-%m}"
        if rel.startswith(folder + "/"):
            return rel
        return f"{folder}/{Path(rel).name}"
    if rel.startswith(UNDATED + "/") or DATED.match(rel):
        return rel
    return f"{UNDATED}/{rel}"


def plan(root, quarantine, *, timezone_name=None, workers=4, sheet=None):
    root = Path(root).resolve(strict=True)
    quarantine = Path(quarantine).resolve()
    if quarantine == root or root in quarantine.parents:
        raise ValueError("Put the quarantine folder outside the library.")
    if quarantine.exists() and os.stat(quarantine).st_dev != os.stat(root).st_dev:
        raise ValueError("Put the quarantine folder on the same disk as the library.")
    zone = ZoneInfo(timezone_name) if timezone_name else datetime.now().astimezone().tzinfo
    units = library(root, quarantine)
    with ThreadPoolExecutor(workers) as pool:
        read = list(pool.map(lambda unit: read_file(root, unit[0], zone), units))
    items = {}
    for (rel, followers), item in zip(units, read):
        item["path"] = root / rel
        item["followers"] = followers
        items[rel] = item

    actions, review = [], []
    taken_out = set()
    for members, kind in duplicate_groups(items).values():
        keep = best(members, items)
        if kind == "rotated" or not same_moment(members, items):
            review.append({"reason": "rotated" if kind == "rotated" else "capture-times-differ",
                           "keep": keep, "others": [r for r in members if r != keep]})
            continue
        for rel in members:
            if rel != keep:
                taken_out.add(rel)
                actions.append({"op": "quarantine", "reason": "duplicate", "rel": rel, "kept": keep})

    targets = {}
    for rel in sorted(items):
        if rel in taken_out:
            continue
        item = items[rel]
        target = destination(rel, item)
        if target == rel:
            targets[nfc(target).casefold()] = rel
            continue
        base, suffix = target.rsplit(".", 1) if "." in Path(target).name else (target, "")
        candidate, n = target, 1
        while True:
            key = nfc(candidate).casefold()
            holder = targets.get(key)
            existing = root / candidate
            clash = holder or (existing.exists() and existing != item["path"])
            if not clash:
                break
            other = items[holder]["path"] if holder else existing
            if other.stat().st_size == item["size"] and quick_hash(other) == quick_hash(item["path"]):
                candidate = None
                break
            n += 1
            candidate = f"{base}_{n}.{suffix}" if suffix else f"{base}_{n}"
        if candidate is None:
            actions.append({"op": "quarantine", "reason": "same-name-duplicate", "rel": rel, "kept": holder or target})
            continue
        targets[nfc(candidate).casefold()] = rel
        top = Path(rel).parent.as_posix()
        actions.append({"op": "move", "rel": rel, "to": candidate, "date_source": item["date_source"],
                        "folder_tag": None if DATED.match(rel) or top == "." else top})

    summary = defaultdict(int)
    for action in actions:
        summary[action["op"] if action["op"] == "move" else action["reason"]] += 1
    summary["review"] = len(review)
    summary["undated"] = sum(1 for a in actions if a["op"] == "move" and a["to"].startswith(UNDATED + "/"))
    summary["unchanged"] = len(items) - len([a for a in actions])
    result = {"root": str(root), "quarantine": str(quarantine), "created": date.today().isoformat(),
              "summary": dict(summary), "actions": actions, "review": review,
              "files": {rel: {"size": items[rel]["size"], "followers": items[rel]["followers"]} for rel in items}}
    if sheet:
        review_sheet(root, actions, review, sheet)
        result["sheet"] = str(sheet)
    return result


def review_sheet(root, actions, review, output, rows=12):
    """A contact sheet of duplicate and review groups: the kept copy first, then what would move."""
    pairs = [("review: " + g["reason"], g["keep"], g["others"]) for g in review[:rows // 2]]
    dupes = defaultdict(list)
    for action in actions:
        if action["op"] == "quarantine":
            dupes[action["kept"]].append(action["rel"])
    pairs += [("duplicate", keep, others) for keep, others in list(dupes.items())[:rows - len(pairs)]]
    if not pairs:
        return
    cell = 180
    sheet = Image.new("RGB", (cell * 5, (cell + 24) * len(pairs)), "#231f20")
    draw = ImageDraw.Draw(sheet)
    for row, (label, keep, others) in enumerate(pairs):
        y = row * (cell + 24)
        note = "a person decides which copy stays" if label.startswith("review") else "green = kept, others move aside"
        draw.text((6, y + 4), f"{label}: {note}", fill="#f6ebe8")
        for column, rel in enumerate([keep, *others][:5]):
            try:
                with Image.open(root / rel) as image:
                    image.draft("RGB", (cell, cell))
                    thumb = ImageOps.exif_transpose(image).convert("RGB")
            except (OSError, ValueError, SyntaxError):
                continue
            thumb.thumbnail((cell - 8, cell - 8))
            sheet.paste(thumb, (column * cell + 4, y + 24))
            if column == 0 and not label.startswith("review"):
                draw.rectangle((column * cell + 2, y + 22, column * cell + cell - 2, y + cell + 22), outline="#7fd4a8",
                               width=3)
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output)


def move(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError(f"{target} already exists.")
    os.rename(source, target)


def apply(plan_data, now=None):
    root = Path(plan_data["root"])
    quarantine = Path(plan_data["quarantine"])
    stamp = (now or datetime.now()).strftime("%Y%m%dT%H%M%S")
    box = quarantine / f"{QUARANTINE_PREFIX}{plan_data['created']}"
    box.mkdir(parents=True, exist_ok=True)
    manifest = box / f"manifest-{stamp}.jsonl"
    tags = {}
    done = skipped = 0
    with manifest.open("a", encoding="utf-8") as log:
        for action in plan_data["actions"]:
            rel = action["rel"]
            source = root / rel
            known = plan_data["files"][rel]
            if not source.exists() or source.stat().st_size != known["size"]:
                skipped += 1
                continue
            if action["op"] == "move":
                target_rel = action["to"]
                target_root = root
            else:
                target_rel, target_root = rel, box / "Photos"
            pairs = [(rel, target_rel)]
            for follower in known["followers"]:
                pairs.append((follower, str(Path(target_rel).parent / Path(follower).name)))
            for from_rel, to_rel in pairs:
                source, target = root / from_rel, target_root / to_rel
                if not source.exists():
                    continue
                move(source, target)
                log.write(json.dumps({"from": str(source), "to": str(target),
                                      "reason": action.get("reason", "date-folder")}, ensure_ascii=False) + "\n")
            if action["op"] == "move" and action.get("folder_tag"):
                tags[target_rel] = action["folder_tag"]
            done += 1
    if tags:
        (box / f"folder-tags-{stamp}.json").write_text(json.dumps(tags, ensure_ascii=False, indent=1), encoding="utf-8")
    emptied = remove_empty_folders(root)
    return {"applied": done, "skipped": skipped, "manifest": str(manifest), "folder_tags": len(tags),
            "empty_folders_removed": emptied}


def remove_empty_folders(root):
    removed = 0
    for folder, dirs, names in os.walk(root, topdown=False):
        folder = Path(folder)
        if folder == root or any(part.startswith(("@", ".")) for part in folder.relative_to(root).parts):
            continue
        try:
            if not any(folder.iterdir()):
                folder.rmdir()
                removed += 1
        except OSError:
            continue
    return removed


def undo(manifests):
    """Put files back, newest manifest first and last line first (manifest-undo)."""
    lines = []
    for manifest in sorted((Path(m) for m in manifests), key=lambda p: p.name, reverse=True):
        lines += reversed(manifest.read_text(encoding="utf-8").splitlines())
    restored = missing = 0
    for line in lines:
        entry = json.loads(line)
        source, target = Path(entry["to"]), Path(entry["from"])
        if not source.exists() or target.exists():
            missing += 1
            continue
        move(source, target)
        restored += 1
    return {"restored": restored, "skipped": missing}


def save(plan_data, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {**plan_data}
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"plan": str(path), "summary": plan_data["summary"], "sheet": plan_data.get("sheet"),
            "review": len(plan_data["review"])}


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))
