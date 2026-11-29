"""Index recordings and read their timestamps using FFprobe."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
from zoneinfo import ZoneInfo

from . import catalog

TYPES = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm"}
KST = ZoneInfo("Asia/Seoul")


def capture_day(tags):
    tags = {key.lower(): value for key, value in tags.items()}
    for key in ("com.apple.quicktime.creationdate", "creation_time", "date"):
        try:
            captured = datetime.fromisoformat(tags[key].replace("Z", "+00:00"))
        except (KeyError, ValueError):
            continue
        if captured.tzinfo:
            captured = captured.astimezone(KST)
        return captured.date().isoformat()
    return None


def inspect(item):
    try:
        output = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=index:stream_tags:format_tags", "-of", "json", str(item.path)],
            capture_output=True, check=True, text=True, timeout=20,
        )
        metadata = json.loads(output.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if not metadata.get("streams"):
        return None
    tag_sets = [metadata.get("format", {}).get("tags", {})]
    tag_sets.extend(stream.get("tags", {}) for stream in metadata["streams"])
    day = next((day for tags in tag_sets if (day := capture_day(tags))), None)
    if day:
        source = "video-metadata"
    elif day := catalog.dated_path(Path(item.rel.name)):
        source = "path"
    else:
        day = datetime.fromtimestamp(item.mtime / 1e9, timezone.utc).astimezone(KST).date().isoformat()
        source = "mtime"
    return item.id, str(item.root), item.rel.as_posix(), catalog.normalize(item.rel.as_posix()), item.size, item.mtime, day, source


def index(conn, folder, workers, *, library_root=None, ignore=None):
    folder = Path(folder).resolve(strict=True)
    root = Path(library_root).resolve(strict=True) if library_root else folder
    scope = folder.relative_to(root).as_posix()
    prefix = "" if scope == "." else scope + "/"
    current = {}
    for file in catalog.files(folder, ignore=ignore, extensions=TYPES):
        item = catalog.File(root, file.path.relative_to(root), file.size, file.mtime)
        current[item.rel.as_posix()] = item

    conn.execute("BEGIN IMMEDIATE")
    try:
        previous = {
            row["rel"]: (row["size"], row["mtime"])
            for row in conn.execute(
                "SELECT rel,size,mtime FROM videos WHERE root=? AND substr(rel,1,?)=?",
                (str(root), len(prefix), prefix),
            )
        }
        if previous and not current:
            raise ValueError(f"The video source is empty. Check whether it is mounted: {folder}")
        changed = [item for key, item in current.items() if previous.get(key) != (item.size, item.mtime)]
        removed = previous.keys() - current.keys()
        indexed = 0
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for item, row in zip(changed, pool.map(inspect, changed)):
                if row is None:
                    conn.execute("DELETE FROM videos WHERE id=?", (item.id,))
                    continue
                conn.execute(
                    """INSERT INTO videos VALUES (?,?,?,?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET root=excluded.root, rel=excluded.rel, label=excluded.label,
                    size=excluded.size, mtime=excluded.mtime, day=excluded.day, date_source=excluded.date_source""",
                    row,
                )
                indexed += 1
        conn.executemany("DELETE FROM videos WHERE root=? AND rel=?", ((str(root), path) for path in removed))
    except BaseException:
        conn.rollback()
        raise
    conn.commit()
    return {"indexed": indexed, "unchanged": len(current) - len(changed), "removed": len(removed),
            "unreadable": len(changed) - indexed}
