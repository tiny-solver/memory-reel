"""Read video dates and places and make poster frames (runs inside the Studio container on the NAS).

Usage: docker exec -i <studio container> python - ROOT OUT_DIR [SOURCE_KEY] < nas_videos.py
SOURCE_KEY 를 주면 기본 사진 폴더 밖의 경로로 보고 rel 앞에 "@<키>/" 를 붙인다.
Writes OUT_DIR/videos.jsonl (id, rel, size, mtime, taken, offset, lat, lon, duration, width, height)
and OUT_DIR/thumbs/ab/<id>.jpg. Files listed with a poster are skipped, so it can be stopped and run again;
files without one are read again.
"""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys

VIDEOS = {".mov", ".mp4", ".m4v", ".3gp", ".avi", ".mkv", ".mts"}
CHUNK = 64 * 1024
ISO6709 = re.compile(r"([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)")


def content_id(path, size):
    digest = sha256(b"%d:" % size)
    with open(path, "rb") as stream:
        digest.update(stream.read(CHUNK))
        if size > 2 * CHUNK:
            stream.seek(size - CHUNK)
            digest.update(stream.read(CHUNK))
    return digest.hexdigest()[:20]


def probe(path):
    result = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
                            capture_output=True, timeout=60)
    data = json.loads(result.stdout or b"{}")
    tags = {k.lower(): v for k, v in (data.get("format", {}).get("tags") or {}).items()}
    meta = {"duration": None, "width": None, "height": None, "taken": None, "offset": None, "lat": None, "lon": None}
    try:
        meta["duration"] = round(float(data["format"]["duration"]), 1)
    except (KeyError, TypeError, ValueError):
        pass
    for stream in data.get("streams", []):
        if stream.get("codec_type") == "video":
            width, height = stream.get("width"), stream.get("height")
            rotation = 0
            for side in stream.get("side_data_list", []) or []:
                rotation = int(side.get("rotation", 0) or 0) or rotation
            if abs(rotation) == 90 and width and height:
                width, height = height, width
            meta["width"], meta["height"] = width, height
            break
    local = tags.get("com.apple.quicktime.creationdate")
    if local and re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", local):
        meta["taken"] = local[:19]
        tail = local[19:]
        meta["offset"] = (tail[:3] + ":" + tail[3:5]) if re.fullmatch(r"[+-]\d{4}", tail) else (tail or None)
    elif tags.get("creation_time", "")[:4] not in ("", "1970", "1904", "0000"):
        meta["taken"], meta["offset"] = tags["creation_time"][:19], "Z"
    location = tags.get("com.apple.quicktime.location.iso6709") or tags.get("location") or tags.get("location-eng")
    if location and (match := ISO6709.match(location)):
        lat, lon = float(match[1]), float(match[2])
        if abs(lat) > 1e-6 or abs(lon) > 1e-6:
            meta["lat"], meta["lon"] = round(lat, 6), round(lon, 6)
    return meta


def poster(path, target, duration):
    target.parent.mkdir(parents=True, exist_ok=True)
    # Short clips often have a single key frame at 0s, so seeking to 1s finds nothing: fall back to the start.
    for start in (("1", "0") if (duration or 0) > 2 else ("0",)):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", start, "-skip_frame", "nokey", "-i", str(path),
                        "-map", "0:v:0", "-frames:v", "1", "-vf", "scale=480:480:force_original_aspect_ratio=decrease",
                        "-q:v", "4", str(target)], capture_output=True, timeout=120)
        if target.is_file():
            break
    return target.is_file()


def work(root, out, path, prefix=""):
    info = path.stat()
    identifier = content_id(path, info.st_size)
    meta = {"id": identifier, "kind": "video", "rel": prefix + str(path.relative_to(root)), "size": info.st_size,
            "mtime": int(info.st_mtime)}
    try:
        meta.update(probe(path))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        meta["error"] = str(error)[:200]
    thumb = out / "thumbs" / identifier[:2] / f"{identifier}.jpg"
    try:
        meta["poster"] = thumb.is_file() or poster(path, thumb, meta.get("duration"))
    except (OSError, subprocess.SubprocessError):
        meta["poster"] = False
    return meta


def main():
    root, out = Path(sys.argv[1]), Path(sys.argv[2])
    prefix = f"@{sys.argv[3]}/" if len(sys.argv) > 3 and sys.argv[3] else ""
    out.mkdir(parents=True, exist_ok=True)
    listing = out / "videos.jsonl"
    seen = set()
    if listing.is_file():
        kept = [line for line in listing.read_text(encoding="utf-8").splitlines()
                if line.strip() and json.loads(line).get("poster")]
        seen = {json.loads(line)["rel"] for line in kept}
        draft = listing.with_suffix(".tmp")
        draft.write_text("".join(line + "\n" for line in kept), encoding="utf-8")
        draft.replace(listing)
    paths = []
    for directory, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith(("@", ".", "#")))
        for name in sorted(names):
            path = Path(directory) / name
            if path.suffix.lower() in VIDEOS and not name.startswith(".") and prefix + str(path.relative_to(root)) not in seen:
                paths.append(path)
    print("videos to read:", len(paths), "already:", len(seen), flush=True)
    with listing.open("a", encoding="utf-8") as stream, ThreadPoolExecutor(2) as pool:
        for number, meta in enumerate(pool.map(lambda p: work(root, out, p, prefix), paths), 1):
            stream.write(json.dumps(meta, ensure_ascii=False) + "\n")
            if number % 200 == 0:
                stream.flush()
                print(number, "/", len(paths), flush=True)
    print("nas_videos done", flush=True)


if __name__ == "__main__":
    main()
