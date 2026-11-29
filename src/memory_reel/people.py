"""Opt-in, local face similarity search for photo collections."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
from itertools import islice
from pathlib import Path, PurePosixPath, PureWindowsPath
import sqlite3
import sys
import tarfile
from tempfile import NamedTemporaryFile
import threading
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw, ImageOps

from . import catalog

MODEL_REVISION = "48b10fa505aeb51fbd127fc60a5c660040e823b7"
MODELS = (
    ("face_detection_yunet", "face_detection_yunet_2023mar.onnx", "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
    ("face_recognition_sface", "face_recognition_sface_2021dec.onnx", "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"),
)
SCHEMA = """
CREATE TABLE IF NOT EXISTS person_photos (
    id TEXT PRIMARY KEY,
    root TEXT NOT NULL,
    rel TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime INTEGER NOT NULL,
    input_kind TEXT NOT NULL,
    day TEXT NOT NULL,
    day_source TEXT NOT NULL,
    status TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS person_photos_root ON person_photos(root);
CREATE TABLE IF NOT EXISTS photo_faces (
    photo_id TEXT NOT NULL REFERENCES person_photos(id) ON DELETE CASCADE,
    face INTEGER NOT NULL,
    rect TEXT NOT NULL,
    embedding BLOB NOT NULL,
    PRIMARY KEY(photo_id, face)
);
"""
IMAGE_ERRORS = (OSError, ValueError, SyntaxError, Image.DecompressionBombError)


@dataclass(frozen=True)
class SourceImage:
    item: catalog.File
    kind: str
    data: bytes | None = None
    preview: Path | None = None


def dependencies():
    try:
        import cv2
        import numpy as np
    except ImportError as error:
        raise ValueError("Install the optional people dependencies with pip install '.[people]'.") from error
    return cv2, np


def model_paths(folder):
    paths = [folder / name for _, name, _ in MODELS]
    if not all(path.is_file() for path in paths):
        raise ValueError("Run 'memory-reel people setup' to download the local models.")
    return paths


def digest_file(path):
    digest = sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def setup(folder):
    dependencies()
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    for family, name, expected in MODELS:
        path = folder / name
        if path.is_file() and digest_file(path) == expected:
            continue
        url = f"https://media.githubusercontent.com/media/opencv/opencv_zoo/{MODEL_REVISION}/models/{family}/{name}"
        request = Request(url, headers={"User-Agent": "memory-reel/people-models"})
        temp = None
        try:
            with urlopen(request, timeout=30) as source, NamedTemporaryFile(dir=folder, delete=False) as output:
                temp = Path(output.name)
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    output.write(chunk)
            if digest_file(temp) != expected:
                raise ValueError(f"Model checksum mismatch: {name}")
            temp.replace(path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
    return {"model_dir": str(folder), "models": [name for _, name, _ in MODELS]}


class Engine:
    def __init__(self, folder):
        self.cv, self.np = dependencies()
        detector, recognizer = model_paths(folder)
        self.detector = self.cv.FaceDetectorYN.create(str(detector), "", (320, 320), .73, .3, 1000)
        self.recognizer = self.cv.FaceRecognizerSF.create(str(recognizer), "")

    def features(self, image, maximum=512):
        cv, np = self.cv, self.np
        width, height = image.size
        factor = min(maximum, max(320, max(width, height))) / max(width, height)
        size = max(1, round(width * factor)), max(1, round(height * factor))
        if size != image.size:
            image = image.resize(size, Image.Resampling.BILINEAR)
        pixels = cv.cvtColor(np.asarray(image.convert("RGB")), cv.COLOR_RGB2BGR)
        self.detector.setInputSize(size)
        _, found = self.detector.detect(pixels)
        if found is None:
            return []
        faces = []
        for item in sorted(found, key=lambda row: (float(row[0]), float(row[1]))):
            box = tuple(float(item[i]) / size[i % 2] for i in range(4))
            if min(item[2:4]) < 12:
                continue
            aligned = self.recognizer.alignCrop(pixels, item)
            vector = self.recognizer.feature(aligned).reshape(-1)
            norm = np.linalg.norm(vector)
            if not norm or not np.isfinite(norm):
                continue
            faces.append((box, (vector / norm).astype("<f4")))
        return faces


def decode(source):
    if source.data is None:
        return Image.open(source.preview or source.item.path)
    return Image.open(BytesIO(source.data))


def analyze(engine, source, maximum=512):
    item = source.item
    day, day_source, status, features = None, "exif", "ok", []
    try:
        with decode(source) as original:
            day = catalog.camera_day(original)
            original.draft("RGB", (maximum, maximum))
            image = ImageOps.exif_transpose(original)
            features = engine.features(image, maximum=maximum)
    except IMAGE_ERRORS:
        status = "unreadable"
    except engine.cv.error:
        status = "unreadable"
    if day is None:
        day, day_source = catalog.dated_path(item.rel), "path"
    if day is None:
        day = datetime.fromtimestamp(item.mtime / 1e9, timezone.utc).date().isoformat()
        day_source = "mtime"
    return (item.id, str(item.root), item.rel.as_posix(), item.size, item.mtime, source.kind,
            day, day_source, status), features


def photo_files(root, cached):
    for item in catalog.files(root):
        if cached:
            preview = item.path.parent / "@eaDir" / item.path.name / "SYNOPHOTO_THUMB_M.jpg"
            try:
                if preview.stat().st_mtime_ns >= item.mtime:
                    yield SourceImage(item, "preview", preview=preview)
                    continue
            except OSError:
                pass
        yield SourceImage(item, "original")


def archive_files(root, stream):
    """Read an ordered stream of thumbnails without extracting it or trusting paths."""
    with tarfile.open(fileobj=stream, mode="r|*") as archive:
        for member in archive:
            name = PurePosixPath(member.name)
            if (not member.isfile() or name.is_absolute() or "\\" in member.name
                    or ".." in name.parts or not name.parts or PureWindowsPath(member.name).drive
                    or name.suffix.lower() not in catalog.EXTENSIONS or member.size > 24 * 1024 * 1024):
                continue
            rel = Path(*name.parts)
            size = int(member.pax_headers.get("memory-reel.size", member.size))
            mtime = int(member.pax_headers.get("memory-reel.mtime-ns", round(member.mtime * 1e9)))
            source = archive.extractfile(member)
            if source is not None:
                yield SourceImage(catalog.File(root, rel, size, mtime), "archive-preview", source.read())


def open_index(path):
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    existed = path.exists()
    conn = sqlite3.connect(path, timeout=30)
    if not existed:
        path.chmod(0o600)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    return conn


def index(conn, root, images, folder, workers, progress=False, prune=False, *, engine_type=Engine, maximum=512):
    cv, _ = dependencies()
    if engine_type is Engine:
        model_paths(folder)
    cv.setNumThreads(1)
    local = threading.local()

    def process(source):
        if not hasattr(local, "engine"):
            local.engine = engine_type(folder)
        return analyze(local.engine, source, maximum)

    stats = {"photos": 0, "indexed": 0, "unchanged": 0, "unreadable": 0, "with_faces": 0, "faces": 0}
    seen = set()
    conn.execute("BEGIN IMMEDIATE")
    try:
        previous = {
            row["id"]: (row["size"], row["mtime"], row["input_kind"], row["status"])
            for row in conn.execute(
                "SELECT id, size, mtime, input_kind, status FROM person_photos WHERE root=?", (str(root),)
            )
        }
        with ThreadPoolExecutor(max_workers=workers) as pool:
            while batch := list(islice(images, workers * 12)):
                new = []
                for source in batch:
                    item = source.item
                    photo_id = item.id
                    if photo_id in seen:
                        continue
                    seen.add(photo_id)
                    stats["photos"] += 1
                    if previous.get(photo_id) == (item.size, item.mtime, source.kind, "ok"):
                        stats["unchanged"] += 1
                    else:
                        new.append(source)
                for photo, features in pool.map(process, new):
                    conn.execute("DELETE FROM person_photos WHERE id=?", (photo[0],))
                    conn.execute("INSERT INTO person_photos VALUES (?,?,?,?,?,?,?,?,?)", photo)
                    conn.executemany(
                        "INSERT INTO photo_faces VALUES (?,?,?,?)",
                        ((photo[0], i, ",".join(f"{x:.6f}" for x in rect), vector.tobytes())
                         for i, (rect, vector) in enumerate(features, 1))
                    )
                    stats["indexed"] += int(photo[-1] == "ok")
                    stats["unreadable"] += int(photo[-1] != "ok")
                if progress and (stats["photos"] % 1000 < len(batch) or stats["photos"] == len(batch)):
                    print(f'people: {stats["photos"]:,} photos processed', file=sys.stderr, flush=True)
        if prune and seen:
            conn.executemany("DELETE FROM person_photos WHERE id=?", ((photo_id,) for photo_id in previous.keys() - seen))
        stats["with_faces"], stats["faces"] = conn.execute(
            "SELECT count(DISTINCT photo_id), count(*) FROM photo_faces JOIN person_photos ON id=photo_id WHERE root=?",
            (str(root),)
        ).fetchone()
    except BaseException:
        conn.rollback()
        raise
    else:
        conn.commit()
    return stats


def reference(path, folder, output=None, *, engine_type=Engine, maximum=960, allow_empty=False):
    with Image.open(path) as original:
        image = ImageOps.exif_transpose(original).convert("RGB")
    features = engine_type(folder).features(image, maximum=maximum)
    if not features and not allow_empty:
        raise ValueError("No face detected. Try a clearer reference with a larger face.")
    if output:
        from .render import font
        image.thumbnail((1200, 1200), Image.Resampling.LANCZOS)
        draw = ImageDraw.Draw(image)
        for i, (box, _) in enumerate(features, 1):
            x, y, w, h = (round(value * image.size[n % 2]) for n, value in enumerate(box))
            draw.rectangle((x, y, x+w, y+h), outline="#ffe884", width=3)
            label_y = max(0, y-27)
            draw.rectangle((x, label_y, x+32, label_y+26), fill="#282123")
            draw.text((x+7, label_y), str(i), font=font(21), fill="#ffffff")
        output.parent.mkdir(parents=True, exist_ok=True)
        image.save(output)
    return features


def reference_profiles(conn, path, detected, selected):
    """Use a second reference at index resolution when that original is already indexed."""
    _, np = dependencies()
    path = path.resolve(strict=True)
    item = catalog.File(path.parent, Path(path.name), 0, 0)
    stored = conn.execute("SELECT rect, embedding FROM photo_faces WHERE photo_id=?", (item.id,)).fetchall()
    profiles = []
    for identifier in selected:
        rectangle, vector = detected[identifier - 1]
        profiles.append((identifier, vector))
        if not stored:
            continue
        x, y, w, h = rectangle
        def location_error(row):
            a, b, c, d = map(float, row["rect"].split(","))
            return abs(a + c/2 - x - w/2) + abs(b + d/2 - y - h/2)
        closest = min(stored, key=location_error)
        if location_error(closest) < .045:
            profiles.append((identifier, np.frombuffer(closest["embedding"], dtype="<f4")))
    return profiles


def assign_matches(candidates):
    # A detected face can satisfy at most one reference, even when two relatives look alike.
    by_reference = defaultdict(list)
    for score, reference_id, face_id in sorted(candidates, reverse=True):
        by_reference[reference_id].append((score, face_id))
    assignments = {}

    def assign(reference_id, visited):
        for score, face_id in by_reference[reference_id]:
            if face_id in visited:
                continue
            visited.add(face_id)
            old = assignments.get(face_id)
            if old is None or assign(old[0], visited):
                assignments[face_id] = (reference_id, score)
                return True
        return False

    for reference_id in sorted(by_reference, key=lambda key: (len(by_reference[key]), key)):
        assign(reference_id, set())
    ordered = sorted(assignments.items(), key=lambda pair: (-pair[1][1], pair[0]))
    return [{"reference_face": ref, "image_face": face, "cosine": round(score, 4)}
            for face, (ref, score) in ordered]


def verify_selection(shots, ids):
    """Read only confirmed originals and restore their capture order."""
    selected = []
    for identifier in ids:
        hits = [shot for shot in shots if shot["id"].startswith(identifier)]
        if len(hits) != 1:
            raise ValueError(f"Photo ID is missing or ambiguous: {identifier}")
        shot = hits[0].copy()
        path = Path(shot["path"])
        with Image.open(path) as image:
            captured = catalog.camera_time(image)
        if captured and "display_day" not in shot:
            shot["day"], shot["date_source"] = captured.date().isoformat(), "exif"
            shot["capture_time"] = captured.strftime("%H:%M:%S")
            time = captured.isoformat()
        else:
            time = shot.get("synology_time") or f'{shot["day"]}T00:00:00'
        selected.append((not shot["day"], time, shot["path"], shot))
    return [shot for _, _, _, shot in sorted(selected, key=lambda entry: entry[:3])]


def search(conn, profiles, *, minimum, limit, omit=(), require=1):
    """Return photos that match selected reference faces using a cosine shortlist."""
    _, np = dependencies()
    probes = np.stack([vector for _, vector in profiles])
    terms = tuple(catalog.normalize(value) for value in omit)
    matched = {}
    query = conn.execute("""
        SELECT id, root, rel, day, day_source, face, embedding
        FROM photo_faces JOIN person_photos ON photo_id=id
    """)
    while block := query.fetchmany(2048):
        vectors = np.stack([np.frombuffer(row["embedding"], dtype="<f4") for row in block])
        similarities = vectors @ probes.T
        for i, j in zip(*np.nonzero(similarities >= minimum)):
            row = block[i]
            location = Path(row["root"]) / row["rel"]
            if any(term in catalog.normalize(str(location)) for term in terms):
                continue
            entry = matched.setdefault(row["id"], (row, []))
            entry[1].append((float(similarities[i, j]), profiles[j][0], row["face"]))
    hits = []
    for row, candidates in matched.values():
        matches = assign_matches(candidates)
        if len(matches) >= require:
            hits.append({"id": row["id"], "path": str(Path(row["root"]) / row["rel"]), "day": row["day"],
                         "date_source": row["day_source"], "score": matches[0]["cosine"], "matches": matches})
    hits.sort(key=lambda hit: (-len(hit["matches"]), -hit["score"], hit["path"]))
    return hits[:limit] if limit else hits
