"""Index photo locations and match a reference image without a model download."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timezone
from hashlib import sha256
from functools import partial
import heapq
import os
from pathlib import Path
import re
import sqlite3
import stat
import unicodedata

from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

register_heif_opener(thumbnails=False)

EXTENSIONS = frozenset({".jpg", ".jpeg", ".heic", ".heif", ".png", ".webp", ".tif", ".tiff"})
SIZE = (17, 16)
EXIF_SUB_IFD = 34665
DATE_PATTERN = re.compile(r"(?<!\d)((?:19|20)\d\d)[-_. ]?(\d\d)[-_. ]?(\d\d)(?!\d)")

SCHEMA = """
CREATE TABLE IF NOT EXISTS photos (
    id TEXT PRIMARY KEY,
    root TEXT NOT NULL,
    rel TEXT NOT NULL,
    label TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime INTEGER NOT NULL,
    day TEXT NOT NULL,
    date_source TEXT NOT NULL,
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    signature BLOB NOT NULL,
    UNIQUE(root, rel)
);
CREATE INDEX IF NOT EXISTS photos_day ON photos(day);
CREATE TABLE IF NOT EXISTS videos (
    id TEXT PRIMARY KEY,
    root TEXT NOT NULL,
    rel TEXT NOT NULL,
    label TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime INTEGER NOT NULL,
    day TEXT NOT NULL,
    date_source TEXT NOT NULL,
    UNIQUE(root, rel)
);
CREATE INDEX IF NOT EXISTS videos_day ON videos(day);
CREATE TABLE IF NOT EXISTS source_options (
    root TEXT PRIMARY KEY,
    synology_cache INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tags (
    photo_id TEXT NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    PRIMARY KEY(photo_id, name)
);
CREATE INDEX IF NOT EXISTS tags_name ON tags(name);
CREATE TABLE IF NOT EXISTS video_tags (
    video_id TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    PRIMARY KEY(video_id, name)
);
CREATE INDEX IF NOT EXISTS video_tags_name ON video_tags(name);
"""


@dataclass(frozen=True)
class File:
    root: Path
    rel: Path
    size: int
    mtime: int

    @property
    def path(self):
        return self.root / self.rel

    @property
    def id(self):
        return sha256(os.fsencode(self.path)).hexdigest()[:20]


def open_catalog(path):
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    return conn


def normalize(text):
    return unicodedata.normalize("NFC", text).casefold()


def files(root, ignore=None, extensions=EXTENSIONS):
    pending = [root]
    while pending:
        folder = pending.pop()
        with os.scandir(folder) as entries:
            children = sorted(entries, key=lambda entry: entry.name)
        for entry in children:
            if entry.name.startswith((".", "@")):
                continue
            path = folder / entry.name
            if entry.is_dir(follow_symlinks=False):
                if path != ignore:
                    pending.append(path)
            elif path.suffix.lower() in extensions:
                metadata = entry.stat(follow_symlinks=False)
                if stat.S_ISREG(metadata.st_mode):
                    yield File(root, path.relative_to(root), metadata.st_size, metadata.st_mtime_ns)


def camera_time(image):
    exif = image.getexif()
    sub = exif.get_ifd(EXIF_SUB_IFD)
    for value in (sub.get(36867), exif.get(36867), sub.get(36868), exif.get(36868), exif.get(306)):
        if not isinstance(value, str):
            continue
        try:
            return datetime.fromisoformat(value[:10].replace(":", "-") + value[10:19])
        except ValueError:
            continue
    return None


def camera_day(image):
    captured = camera_time(image)
    return captured.date().isoformat() if captured else None


def dated_path(relative):
    for part in reversed(relative.parts):
        for match in DATE_PATTERN.finditer(part):
            try:
                return date(*map(int, match.groups())).isoformat()
            except ValueError:
                continue
    return None


def fingerprint(image):
    """A 256-bit difference hash plus 17×16 grayscale samples for tie-breaking."""
    pixels = image.convert("L").resize(SIZE, Image.Resampling.LANCZOS).tobytes()
    bits = 0
    for i, sample in enumerate(pixels):
        if i % SIZE[0] != SIZE[0] - 1:
            bits = (bits << 1) | (sample > pixels[i + 1])
    return bits.to_bytes(32, "big") + pixels


def signature(path):
    with Image.open(path) as image:
        image.draft("RGB", (128, 128))
        return fingerprint(ImageOps.exif_transpose(image))


def cached_preview(item):
    cache = item.path.parent / "@eaDir" / item.path.name
    for name in ("SYNOPHOTO_THUMB_M.jpg", "SYNOPHOTO_THUMB_SM.jpg"):
        path = cache / name
        try:
            if path.stat().st_mtime_ns < item.mtime:
                continue
            with Image.open(path) as photo:
                return (*photo.size, fingerprint(ImageOps.exif_transpose(photo)))
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            continue
    return None


def inspect(item, use_cache):
    hinted_day = dated_path(item.rel)
    if use_cache and hinted_day:
        preview = cached_preview(item)
        if preview:
            width, height, digest = preview
            return (item.id, str(item.root), item.rel.as_posix(), normalize(item.rel.as_posix()),
                    item.size, item.mtime, hinted_day, "path", width, height, digest)
    try:
        with Image.open(item.path) as image:
            day = camera_day(image)
            width, height = image.size
            if image.getexif().get(274) in {5, 6, 7, 8}:
                width, height = height, width
            image.draft("RGB", (128, 128))
            digest = fingerprint(ImageOps.exif_transpose(image))
        origin = "exif"
        if day is None:
            day, origin = hinted_day, "path"
        if day is None:
            modified = datetime.fromtimestamp(item.mtime / 1e9, timezone.utc)
            day, origin = modified.date().isoformat(), "mtime"
        return (
            item.id, str(item.root), item.rel.as_posix(), normalize(item.rel.as_posix()),
            item.size, item.mtime, day, origin, width, height, digest,
        )
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None


def index(conn, root, workers, ignore=None, use_cache=False):
    root = root.expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"Expected a directory: {root}")
    if workers < 1:
        raise ValueError("Workers must be positive.")
    # Lock the transaction before reading previous state, so concurrent scans cannot interleave.
    conn.execute("BEGIN IMMEDIATE")
    try:
        previous = {
            row["rel"]: (row["size"], row["mtime"]) for row in conn.execute(
                "SELECT rel, size, mtime FROM photos WHERE root = ?", (str(root),)
            )
        }
        current = {item.rel.as_posix(): item for item in files(root, ignore)}
        if previous and not current:
            raise ValueError(f"The indexed source is empty. Check whether it is mounted: {root}")
        settings = conn.execute("SELECT synology_cache FROM source_options WHERE root = ?", (str(root),)).fetchone()
        previous_mode = bool(settings[0]) if settings else False
        changed = [item for rel, item in current.items()
                   if use_cache != previous_mode or previous.get(rel) != (item.size, item.mtime)]
        removed = previous.keys() - current.keys()
        failed = 0
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for offset in range(0, len(changed), workers * 16):
                batch = changed[offset:offset + workers * 16]
                for item, row in zip(batch, pool.map(partial(inspect, use_cache=use_cache), batch)):
                    if row is None:
                        failed += 1
                        conn.execute("DELETE FROM photos WHERE id = ?", (item.id,))
                        continue
                    conn.execute(
                        """INSERT INTO photos VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET root=excluded.root, rel=excluded.rel, label=excluded.label,
                        size=excluded.size, mtime=excluded.mtime,
                        day=excluded.day, date_source=excluded.date_source, width=excluded.width,
                        height=excluded.height, signature=excluded.signature""", row,
                    )
        conn.executemany("DELETE FROM photos WHERE root = ? AND rel = ?", ((str(root), r) for r in removed))
        conn.execute("INSERT OR REPLACE INTO source_options VALUES (?, ?)", (str(root), int(use_cache)))
    except BaseException:
        conn.rollback()
        raise
    else:
        conn.commit()
    return {"root": str(root), "indexed": len(changed) - failed, "unchanged": len(current) - len(changed),
            "removed": len(removed), "unreadable": failed}


def distance(a, b):
    delta = (int.from_bytes(a[:32], "big") ^ int.from_bytes(b[:32], "big")).bit_count()
    luminance = sum(abs(x - y) for x, y in zip(a[32:], b[32:])) / (len(a) - 32)
    return delta, round(luminance, 2)


def photo_data(row):
    return {key: row[key] for key in ("id", "rel", "day", "date_source", "width", "height")} | {
        "path": str(Path(row["root"]) / row["rel"])
    }


def matches(conn, reference, limit):
    query = signature(reference)
    ranked = heapq.nsmallest(limit,
        ((distance(query, r["signature"]), r["id"], r) for r in conn.execute("SELECT * FROM photos")),
        key=lambda pair: (pair[0][0] + pair[0][1], pair[1]),
    )
    return [photo_data(row) | {"hash_distance": score[0], "grayscale_error": score[1]} for score, _, row in ranked]


def resolve_id(conn, photo_id):
    if not re.fullmatch(r"[0-9a-f]{4,20}", photo_id):
        raise ValueError(f"Invalid photo ID: {photo_id}")
    rows = conn.execute("SELECT * FROM photos WHERE id LIKE ?", (photo_id + "%",)).fetchmany(2)
    if len(rows) != 1:
        raise ValueError(f"Photo ID is missing or ambiguous: {photo_id}")
    return rows[0]


def tag_photos(conn, name, photo_ids):
    name = normalize(name.strip())
    if not name:
        raise ValueError("A tag must have a name.")
    with conn:
        ids = {resolve_id(conn, photo_id)["id"] for photo_id in photo_ids}
        conn.executemany("INSERT OR IGNORE INTO tags VALUES (?, ?)", ((photo_id, name) for photo_id in ids))
    return {"tag": name, "photos": len(ids)}


def tag_media(conn, name, identifiers):
    name = normalize(name.strip())
    placeholders = ",".join("?" for _ in identifiers)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        photos = {row[0] for row in conn.execute(f"SELECT id FROM photos WHERE id IN ({placeholders})", identifiers)}
        videos = {row[0] for row in conn.execute(f"SELECT id FROM videos WHERE id IN ({placeholders})", identifiers)}
        if photos | videos != set(identifiers):
            raise ValueError("목록에서 선택한 자료를 찾을 수 없습니다.")
        conn.executemany("INSERT OR IGNORE INTO tags VALUES (?,?)", ((identifier, name) for identifier in photos))
        conn.executemany("INSERT OR IGNORE INTO video_tags VALUES (?,?)", ((identifier, name) for identifier in videos))
    return {"tag": name, "photos": len(photos), "videos": len(videos)}


def browse(conn, after=None, before=None, query=None, omit=(), tag=None):
    def eligible(row):
        label = row["label"]
        return (not query or normalize(query) in label) and not any(normalize(s) in label for s in omit)

    rows = conn.execute(
        """SELECT * FROM photos
        WHERE day BETWEEN ? AND ?
          AND (? IS NULL OR id IN (SELECT photo_id FROM tags WHERE name = ?))
        ORDER BY day, rel, id""",
        (after or "0001-01-01", before or "9999-12-31", tag, normalize(tag) if tag else None),
    )
    return [row for row in rows if eligible(row)]


def sample(rows, count):
    # Keep the best-quality exact copy, then sample evenly over distinct photographed days.
    days = {}
    seen = set()
    priority = {"exif": 0, "path": 1, "mtime": 2}
    for row in sorted(rows, key=lambda r: (priority[r["date_source"]], -(r["width"] * r["height"]), r["id"])):
        digest = row["signature"][:32]
        if digest in seen:
            continue
        seen.add(digest)
        days.setdefault(row["day"], []).append(row)
    buckets = sorted(days.values(), key=lambda group: group[0]["day"])
    if len(buckets) > count:
        return [photo_data(buckets[round(i * (len(buckets) - 1) / max(1, count - 1))][0]) for i in range(count)]
    picked = [group[0] for group in buckets]
    extra = sorted((row for group in buckets for row in group[1:]), key=lambda r: (r["day"], r["rel"]))
    needed = min(count - len(picked), len(extra))
    picked += [extra[int((i + .5) * len(extra) / needed)] for i in range(needed)]
    return [photo_data(row) for row in sorted(picked, key=lambda r: (r["day"], r["rel"]))]
