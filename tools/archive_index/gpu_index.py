"""Read the NAS tar stream, make previews, read EXIF and find faces on the GPU.

Usage: ... | python gpu_index.py OUT_DIR
Needs: pillow pillow-heif numpy insightface onnxruntime-gpu (buffalo_l: SCRFD + ArcFace).

Writes to OUT_DIR (appends, so a stream can be resumed with DONE ids):
  media.jsonl     one line per file: id, kind, rel, size, mtime, width, height, taken, offset, lat, lon, camera
  sidecars.jsonl  Google Takeout json sidecars: rel, taken, lat, lon
  faces.jsonl     one line per face: face, id, box (0-1 of the preview), score, size, emb (float16 base64)
  thumbs/ab/<id>.jpg (480px) · previews/ab/<id>.jpg (1600px) · faces/ab/<face>.jpg (128px)
  done.txt        ids already processed
"""

import base64
from concurrent.futures import ProcessPoolExecutor
from collections import deque
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import sys
import tarfile

import numpy as np
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

register_heif_opener()
Image.MAX_IMAGE_PIXELS = 400_000_000
PREVIEW, THUMB, FACE = 1600, 480, 128
EXIF_IFD, GPS_IFD = 0x8769, 0x8825


def ratio(value):
    try:
        return float(value)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def gps(exif):
    try:
        info = exif.get_ifd(GPS_IFD)
    except Exception:
        return None, None
    def degrees(values, ref):
        if not values or len(values) != 3:
            return None
        parts = [ratio(v) for v in values]
        if None in parts:
            return None
        number = parts[0] + parts[1] / 60 + parts[2] / 3600
        return -number if ref in ("S", "W") else number
    lat, lon = degrees(info.get(2), info.get(1)), degrees(info.get(4), info.get(3))
    if lat is None or lon is None or (abs(lat) < 1e-6 and abs(lon) < 1e-6) or abs(lat) > 90 or abs(lon) > 180:
        return None, None
    return round(lat, 6), round(lon, 6)


def taken(exif):
    try:
        sub = exif.get_ifd(EXIF_IFD)
    except Exception:
        sub = {}
    for key in (36867, 36868):
        value = sub.get(key)
        if isinstance(value, str) and value[:4].isdigit() and value[:4] not in ("0000", "1970"):
            try:
                moment = datetime.strptime(value.strip()[:19], "%Y:%m:%d %H:%M:%S")
            except ValueError:
                continue
            offset = sub.get(36881) or sub.get(36880) or sub.get(36882)
            return moment.isoformat(), offset if isinstance(offset, str) else None
    value = exif.get(306)
    if isinstance(value, str) and value[:4].isdigit() and value[:4] not in ("0000", "1970"):
        try:
            return datetime.strptime(value.strip()[:19], "%Y:%m:%d %H:%M:%S").isoformat(), None
        except ValueError:
            pass
    return None, None


def shard(out, folder, name):
    path = out / folder / name[:2] / f"{name}.jpg"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def decode(out, identifier, data):
    """Runs in a worker process. Returns metadata and the preview pixels for face detection."""
    out = Path(out)
    meta = {"id": identifier}
    try:
        with Image.open(io.BytesIO(data)) as source:
            exif = source.getexif()
            meta["taken"], meta["offset"] = taken(exif)
            meta["lat"], meta["lon"] = gps(exif)
            camera = " ".join(str(exif.get(k, "")).strip() for k in (271, 272)).strip()
            meta["camera"] = camera[:60] or None
            if source.format == "JPEG":
                source.draft("RGB", (PREVIEW, PREVIEW))
            picture = ImageOps.exif_transpose(source).convert("RGB")
        meta["width"], meta["height"] = picture.size
        picture.thumbnail((PREVIEW, PREVIEW), Image.Resampling.LANCZOS)
        picture.save(shard(out, "previews", identifier), "JPEG", quality=84, optimize=True)
        small = picture.copy()
        small.thumbnail((THUMB, THUMB), Image.Resampling.LANCZOS)
        small.save(shard(out, "thumbs", identifier), "JPEG", quality=82, optimize=True)
        return meta, np.asarray(picture)
    except Exception as error:  # broken or unsupported files are recorded, not fatal
        meta["error"] = f"{type(error).__name__}: {error}"[:200]
        return meta, None


def face_crop(out, name, pixels, box):
    height, width = pixels.shape[:2]
    x1, y1, x2, y2 = box
    side = max(x2 - x1, y2 - y1) * 1.5
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    left, top = int(max(0, cx - side / 2)), int(max(0, cy - side / 2))
    right, bottom = int(min(width, cx + side / 2)), int(min(height, cy + side / 2))
    crop = Image.fromarray(pixels[top:bottom, left:right])
    crop.thumbnail((FACE, FACE), Image.Resampling.LANCZOS)
    crop.save(shard(out, "faces", name), "JPEG", quality=80)


def main():
    out = Path(sys.argv[1]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    import onnxruntime
    onnxruntime.preload_dlls()
    from insightface.app import FaceAnalysis
    analyzer = FaceAnalysis(name="buffalo_l", allowed_modules=["detection", "recognition"],
                            providers=["CUDAExecutionProvider", "CPUExecutionProvider"])
    analyzer.prepare(ctx_id=0, det_size=(1024, 1024), det_thresh=0.5)

    media = (out / "media.jsonl").open("a", encoding="utf-8")
    sidecars = (out / "sidecars.jsonl").open("a", encoding="utf-8")
    faces = (out / "faces.jsonl").open("a", encoding="utf-8")
    done = (out / "done.txt").open("a")
    counts = {"img": 0, "faces": 0, "error": 0, "other": 0}
    pending = deque()
    headers = {}

    def finish(item):
        key, future = item
        meta, pixels = future.result()
        meta.update(headers.pop(key))
        if pixels is not None:
            found = analyzer.get(pixels[:, :, ::-1])
            height, width = pixels.shape[:2]
            number = 0
            for face in found:
                x1, y1, x2, y2 = (float(v) for v in face.bbox)
                size = min(x2 - x1, y2 - y1)
                if size < 20:
                    continue
                number += 1
                name = f"{meta['id']}-{number}"
                face_crop(out, name, pixels, (x1, y1, x2, y2))
                embedding = face.normed_embedding.astype(np.float16).tobytes()
                faces.write(json.dumps({
                    "face": name, "id": meta["id"], "score": round(float(face.det_score), 3), "size": round(size),
                    "box": [round(max(0, x1) / width, 4), round(max(0, y1) / height, 4),
                            round(min(width, x2) / width, 4), round(min(height, y2) / height, 4)],
                    "emb": base64.b64encode(embedding).decode(),
                }) + "\n")
            meta["faces"] = number
            counts["faces"] += number
            counts["img"] += 1
        else:
            counts["error"] += 1
        media.write(json.dumps(meta, ensure_ascii=False) + "\n")
        done.write(meta["id"] + "\n")
        total = counts["img"] + counts["error"]
        if total % 500 == 0:
            for stream in (media, faces, done, sidecars):
                stream.flush()
            print(datetime.now(timezone.utc).strftime("%H:%M:%S"), counts, flush=True)

    with ProcessPoolExecutor(max_workers=max(2, (os.cpu_count() or 4) - 4)) as pool, \
            tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as archive:
        for member in archive:
            kind, _, identifier = member.name.partition("/")
            pax = member.pax_headers
            info = {"kind": "photo" if kind in ("img", "big", "seen") else "video", "rel": pax.get("mr.rel"),
                    "size": int(pax.get("mr.size", 0) or 0), "mtime": int(pax.get("mr.mtime", 0) or 0)}
            if kind == "json":
                data = archive.extractfile(member).read()
                try:
                    parsed = json.loads(data)
                except ValueError:
                    continue
                if not isinstance(parsed, dict):
                    continue
                geo = parsed.get("geoDataExif") or parsed.get("geoData") or {}
                if not geo.get("latitude") and parsed.get("geoData"):
                    geo = parsed["geoData"]
                moment = (parsed.get("photoTakenTime") or {}).get("timestamp")
                sidecars.write(json.dumps({
                    "rel": pax.get("mr.rel"), "title": parsed.get("title"),
                    "taken": int(moment) if str(moment or "").isdigit() else None,
                    "lat": geo.get("latitude") or None, "lon": geo.get("longitude") or None,
                }, ensure_ascii=False) + "\n")
            elif kind == "img":
                key = f"{identifier}:{member.offset}"
                headers[key] = info
                pending.append((key, pool.submit(decode, str(out), identifier, archive.extractfile(member).read())))
                while len(pending) > 48:
                    finish(pending.popleft())
            elif kind in ("big", "vid", "seen"):
                media.write(json.dumps({"id": identifier, **info, "stub": kind}, ensure_ascii=False) + "\n")
                counts["other"] += 1
        while pending:
            finish(pending.popleft())
    for stream in (media, faces, done, sidecars):
        stream.close()
    print("gpu_index done", counts, flush=True)


if __name__ == "__main__":
    main()
