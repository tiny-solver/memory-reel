"""Stream a photo folder as a tar for the GPU indexer (runs on the NAS, Python 3.8 stdlib only).

Usage: ssh nas 'python3 - ROOT [DONE_IDS_FILE] [SOURCE_KEY]' < nas_stream.py | python gpu_index.py OUT
SOURCE_KEY 를 주면 기본 사진 폴더 밖의 경로로 보고 rel 앞에 "@<키>/" 를 붙인다.

Entries:
  img/<id>   original image bytes (pax: mr.rel, mr.size, mr.mtime)
  big/<id>   empty; image too large to send
  seen/<id>  empty; image already indexed (listed in DONE_IDS_FILE)
  vid/<id>   empty; a video (pax as above)
  json/<n>   a Google Takeout sidecar (pax: mr.rel)
The id is content_id(): sha256 of size + first and last 64 KiB, so it survives moves and renames.
"""

from hashlib import sha256
import io
import os
import sys
import tarfile

IMAGES = {".jpg", ".jpeg", ".heic", ".heif", ".png", ".webp", ".tif", ".tiff", ".gif"}
VIDEOS = {".mov", ".mp4", ".m4v", ".3gp", ".avi", ".mkv", ".mts"}
CHUNK = 64 * 1024
LIMIT = 80 * 1024 * 1024


def content_id(path, size):
    digest = sha256(b"%d:" % size)
    with open(path, "rb") as stream:
        digest.update(stream.read(CHUNK))
        if size > 2 * CHUNK:
            stream.seek(size - CHUNK)
            digest.update(stream.read(CHUNK))
    return digest.hexdigest()[:20]


def files(root):
    for directory, dirs, names in os.walk(root):
        dirs[:] = sorted(name for name in dirs if not name.startswith(("@", ".", "#")))
        for name in sorted(names):
            if not name.startswith(".") and not os.path.islink(os.path.join(directory, name)):
                yield os.path.join(directory, name)


def main():
    root = sys.argv[1]
    prefix = "@%s/" % sys.argv[3] if len(sys.argv) > 3 and sys.argv[3] else ""
    done = set()
    if len(sys.argv) > 2 and os.path.isfile(sys.argv[2]):
        with open(sys.argv[2]) as stream:
            done = {line.strip() for line in stream if line.strip()}
    counts = {"img": 0, "big": 0, "vid": 0, "json": 0, "seen": 0, "skip": 0, "error": 0}
    out = tarfile.open(mode="w|", fileobj=sys.stdout.buffer, format=tarfile.PAX_FORMAT)
    for path in files(root):
        rel = prefix + os.path.relpath(path, root)
        ext = os.path.splitext(path)[1].lower()
        try:
            info = os.stat(path)
            if ext == ".json":
                if info.st_size > 512 * 1024:
                    continue
                with open(path, "rb") as stream:
                    data = stream.read()
                entry = tarfile.TarInfo("json/%d" % counts["json"])
                entry.pax_headers = {"mr.rel": rel}
                entry.size = len(data)
                out.addfile(entry, io.BytesIO(data))
                counts["json"] += 1
                continue
            if ext not in IMAGES and ext not in VIDEOS:
                continue
            identifier = content_id(path, info.st_size)
            kind = "vid" if ext in VIDEOS else "big" if info.st_size > LIMIT else "img"
            if kind == "img" and identifier in done:
                kind = "seen"
                counts["skip"] += 1
            entry = tarfile.TarInfo("%s/%s" % (kind, identifier))
            entry.pax_headers = {"mr.rel": rel, "mr.size": str(info.st_size), "mr.mtime": str(int(info.st_mtime))}
            entry.mtime = int(info.st_mtime)
            if kind == "img":
                entry.size = info.st_size
                with open(path, "rb") as stream:
                    out.addfile(entry, stream)
            else:
                entry.size = 0
                out.addfile(entry, io.BytesIO(b""))
            counts[kind] += 1
        except OSError:
            counts["error"] += 1
    out.close()
    sys.stdout.buffer.flush()
    print("nas_stream", counts, file=sys.stderr, flush=True)


if __name__ == "__main__":
    main()
