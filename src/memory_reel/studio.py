"""The local photo library and reel editor."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import lru_cache
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import threading
from urllib.parse import parse_qs, urlsplit

from . import catalog, people, research_faces
from .render import open_photo, render

WEB = Path(__file__).with_name("web")
PAGE_SIZE = 24
MAX_SHOTS = 200
PHOTO_ID = re.compile(r"[a-f0-9]{20}")
JOB_ID = re.compile(r"[a-f0-9]{24}")
DEMO_PHOTOS = (
    ("잔디밭에서 보낸 오후", "2025-09-21", "가족,소율,엄마,아빠"),
    ("창가의 소율", "2025-09-14", "가족,소율"),
    ("파도가 밀려오는 날", "2025-08-09", "가족,소율,엄마,아빠"),
    ("아빠와 숲 산책", "2025-07-13", "가족,소율,아빠"),
    ("딸기를 씻던 날", "2025-05-18", "가족,소율,엄마"),
    ("낙엽길을 따라", "2024-10-19", "가족,소율,엄마"),
    ("물놀이하는 오후", "2024-07-20", "가족,소율"),
    ("첫눈이 내린 숲", "2023-12-17", "가족,소율,엄마,아빠"),
    ("여섯 살 생일", "2023-04-08", "가족,소율"),
)
ASSETS = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
          "/app.js": ("app.js", "text/javascript")}


@lru_cache(maxsize=120)
def thumbnail(path, modified, width):
    picture = open_photo(path, width)
    buffer = BytesIO()
    picture.save(buffer, "JPEG", quality=87, optimize=True)
    return buffer.getvalue()


def public_photo(row, *, title=None, tags=()):
    identifier = row["id"]
    return {"id": identifier, "title": title or Path(row["rel"]).stem, "day": row["day"],
            "dateSource": row["date_source"], "tags": list(tags),
            "thumbnail": f"/api/photo/{identifier}"}


def original(row):
    root = Path(row["root"]).resolve()
    photo = (root / row["rel"]).resolve(strict=True)
    if not photo.is_relative_to(root) or not photo.is_file():
        raise ValueError("사진이 연결된 폴더 밖에 있습니다.")
    return photo


class Studio:
    def __init__(self, db, people_db, models, research_models=None):
        self.db = db.expanduser().resolve()
        self.research = research_models is not None
        self.people_db = (self.db.parent / "studio-buffalo-l.sqlite3" if self.research
                          else people_db.expanduser().resolve() if people_db else self.db)
        self.models = (research_models or models).expanduser().resolve()
        self.engine = research_faces.BuffaloEngine if self.research else people.Engine
        self.embedding_bytes = 512 * 4 if self.research else 128 * 4
        self.token = secrets.token_hex(24)
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.index_lock = threading.Lock()
        self.jobs_lock = threading.Lock()
        self.jobs = {}
        self.output = self.db.parent / "studio-reels"
        self.demo = {}
        self.references = {}
        self.references_lock = threading.Lock()
        for i, (title, day, tags) in enumerate(DEMO_PHOTOS, 1):
            rel = f"{i:02}.jpg"
            if not (WEB / "demo" / rel).is_file():
                continue
            identifier = f"{i:020x}"
            self.demo[identifier] = {"id": identifier, "root": str(WEB / "demo"), "rel": rel,
                                     "day": day, "date_source": "demo", "title": title,
                                     "tags": tags.split(",")}
        with closing(catalog.open_catalog(self.db)):
            pass

    def face_models_ready(self):
        try:
            people.dependencies()
            check = research_faces.model_paths if self.research else people.model_paths
            check(self.models)
            return True
        except (OSError, ValueError):
            return False

    def validate_face_index(self, conn):
        dimensions = conn.execute("SELECT DISTINCT length(embedding) FROM photo_faces LIMIT 2").fetchall()
        if any(row[0] != self.embedding_bytes for row in dimensions):
            raise ValueError("인물 인덱스가 선택한 얼굴 모델과 일치하지 않습니다.")
        return bool(dimensions)

    def can_search_faces(self):
        if not self.people_db.is_file() or not self.face_models_ready():
            return False
        try:
            with closing(sqlite3.connect(self.people_db, timeout=2)) as conn:
                return self.validate_face_index(conn)
        except (OSError, ValueError, sqlite3.Error):
            return False

    def workspace(self):
        with closing(catalog.open_catalog(self.db)) as conn:
            sources = [dict(row) for row in conn.execute("""
                SELECT source_options.root AS path, synology_cache AS cached, count(photos.id) AS count
                FROM source_options LEFT JOIN photos USING (root) GROUP BY source_options.root ORDER BY source_options.root
            """)]
            tags = [row[0] for row in conn.execute("SELECT DISTINCT name FROM tags ORDER BY name LIMIT 80")]
            years = [row[0] for row in conn.execute("SELECT DISTINCT substr(day,1,4) AS year FROM photos ORDER BY year DESC")]
        return {"token": self.token, "sources": sources, "tags": tags, "years": years,
                "demoTags": ["가족", "소율", "엄마", "아빠"],
                "demoYears": sorted({x["day"][:4] for x in self.demo.values()}, reverse=True),
                "demoCount": len(self.demo), "faceSearch": self.can_search_faces(),
                "faceEngine": ("SCRFD + ArcFace · 연구용" if self.research else "YuNet + SFace") if self.face_models_ready() else ""}

    def photos(self, query):
        get = lambda key, default="": query.get(key, [default])[0]
        text, tag, year, source = (get(key) for key in ("q", "tag", "year", "source"))
        text = catalog.normalize(text.strip())[:180]
        order = "ASC" if get("sort") == "oldest" else "DESC"
        offset = max(0, int(get("offset", "0")))
        if year and not re.fullmatch(r"\d{4}", year):
            raise ValueError("연도를 다시 선택해 주세요.")
        if get("space", "demo") == "demo":
            rows = [r for r in self.demo.values() if
                    (not year or r["day"].startswith(year)) and (not tag or tag in r["tags"])
                    and (not text or text in catalog.normalize(r["title"] + " " + " ".join(r["tags"])))]
            rows.sort(key=lambda r: (r["day"], r["id"]), reverse=order == "DESC")
            return {"total": len(rows), "items": [
                public_photo(r, title=r["title"], tags=r["tags"]) for r in rows[offset:offset + PAGE_SIZE]
            ]}
        clauses, params = [], []
        if year:
            clauses.append("day BETWEEN ? AND ?")
            params.extend((year + "-01-01", year + "-12-31"))
        if tag:
            clauses.append("EXISTS (SELECT 1 FROM tags WHERE photo_id=photos.id AND name=?)")
            params.append(catalog.normalize(tag))
        if source:
            clauses.append("root=?")
            params.append(source)
        if text:
            clauses.append("instr(label, ?) > 0")
            params.append(text)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with closing(catalog.open_catalog(self.db)) as conn:
            total = conn.execute(f"SELECT count(*) FROM photos{where}", params).fetchone()[0]
            rows = conn.execute(
                f"SELECT id,rel,day,date_source FROM photos{where} ORDER BY day {order},id {order} LIMIT ? OFFSET ?",
                (*params, PAGE_SIZE, offset),
            ).fetchall()
            badges = get_tags(conn, [row["id"] for row in rows])
        return {"total": total, "items": [public_photo(r, tags=badges.get(r["id"], ())) for r in rows]}

    def photo(self, identifier):
        if not PHOTO_ID.fullmatch(identifier):
            raise ValueError("사진 번호가 올바르지 않습니다.")
        if identifier in self.demo:
            return self.demo[identifier]
        with closing(catalog.open_catalog(self.db)) as conn:
            row = conn.execute("SELECT * FROM photos WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise FileNotFoundError("목록에서 이 사진을 찾을 수 없습니다.")
        return row

    def scan(self, data):
        paths = data.get("paths")
        if not isinstance(paths, list) or not paths or not all(isinstance(p, str) and p for p in paths):
            raise ValueError("연결할 폴더 경로를 입력해 주세요.")
        if not self.index_lock.acquire(blocking=False):
            raise ValueError("폴더를 읽는 중입니다. 완료된 뒤 다시 시도해 주세요.")
        try:
            roots = list(dict.fromkeys(Path(p).expanduser().resolve(strict=True) for p in paths))
            with closing(catalog.open_catalog(self.db)) as conn:
                results = []
                for root in roots:
                    use_cache = data.get("cached")
                    if use_cache is None:
                        setting = conn.execute("SELECT synology_cache FROM source_options WHERE root=?", (str(root),)).fetchone()
                        use_cache = bool(setting and setting[0])
                    results.append(catalog.index(conn, root, min(6, os.cpu_count() or 2),
                                                 ignore=self.db.parent / "drive-cache", use_cache=bool(use_cache)))
            face_error = None
            if data.get("faces"):
                try:
                    self.scan_faces(roots, existing_only=data["faces"] == "existing")
                except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
                    face_error = str(error)
            return {"sources": results, "faceError": face_error}
        finally:
            self.index_lock.release()

    def scan_faces(self, roots, *, existing_only):
        if not self.face_models_ready():
            raise ValueError("인물 검색 모델을 로컬에 설치한 뒤 다시 시도해 주세요.")
        with closing(people.open_index(self.people_db)) as conn:
            self.validate_face_index(conn)
            if existing_only:
                indexed = {row[0] for row in conn.execute("SELECT DISTINCT root FROM person_photos")}
                roots = [root for root in roots if str(root) in indexed]
            for root in roots:
                pictures = people.photo_files(root, cached=False)
                people.index(conn, root, pictures, self.models, 2, prune=True, engine_type=self.engine,
                             maximum=1280 if self.research else 512)

    def tag(self, data):
        ids = photo_ids(data)
        label = data.get("label")
        if not isinstance(label, str) or not label.strip() or len(label) > 40:
            raise ValueError("40자 이내의 태그 이름을 입력해 주세요.")
        if any(i in self.demo for i in ids):
            raise ValueError("내 보관함의 사진에 태그를 추가할 수 있습니다.")
        with closing(catalog.open_catalog(self.db)) as conn:
            return catalog.tag_photos(conn, label, ids)

    def faces(self, identifier):
        if identifier in self.demo or not self.can_search_faces():
            raise ValueError("내 보관함과 로컬 인물 인덱스를 연결해 주세요.")
        path = original(self.photo(identifier))
        features = people.reference(path, self.models, engine_type=self.engine,
                                    maximum=1280 if self.research else 960, allow_empty=True)
        if not features:
            raise ValueError("이 사진에서 얼굴을 찾지 못했습니다.")
        with self.references_lock:
            self.references[identifier] = features
            while len(self.references) > 12:
                del self.references[next(iter(self.references))]
        return {"faces": [{"number": i, "box": box} for i, (box, _) in enumerate(features, 1)]}

    def face_search(self, data):
        chosen = data.get("references")
        if not isinstance(chosen, list) or not 1 <= len(chosen) <= 3:
            raise ValueError("같은 사람의 기준 얼굴을 세 장까지 선택해 주세요.")
        references = []
        with self.references_lock:
            for choice in chosen:
                if not isinstance(choice, dict):
                    raise ValueError("기준 얼굴 정보를 확인해 주세요.")
                identifier, selected = choice.get("id"), choice.get("face")
                if not isinstance(identifier, str) or type(selected) is not int:
                    raise ValueError("기준 사진의 얼굴을 선택해 주세요.")
                reference = self.references.get(identifier)
                if not reference or not 1 <= selected <= len(reference):
                    raise ValueError("기준 사진을 다시 열고 얼굴을 선택해 주세요.")
                references.append((identifier, selected, reference))
        with closing(people.open_index(self.people_db)) as conn:
            self.validate_face_index(conn)
            profiles = []
            for identifier, selected, reference in references:
                path = original(self.photo(identifier))
                vectors = people.reference_profiles(conn, path, reference, [selected])
                profiles.extend((1, vector) for _, vector in vectors)
            candidates = people.search(conn, profiles, minimum=.272 if self.research else .363, limit=300)
        reference_ids = {identifier for identifier, _, _ in references}
        ids = [hit["id"] for hit in candidates if hit["id"] not in reference_ids]
        with closing(catalog.open_catalog(self.db)) as conn:
            placeholders = ",".join("?" for _ in ids)
            rows = {r["id"]: r for r in conn.execute(
                f"SELECT id,rel,day,date_source FROM photos WHERE id IN ({placeholders})", ids
            )} if ids else {}
            tags = get_tags(conn, list(rows))
        return {"total": len(rows), "items": [public_photo(rows[i], tags=tags.get(i, ())) for i in ids if i in rows]}

    def start_render(self, data):
        ids = photo_ids(data)
        settings = data.get("settings", {})
        if not isinstance(settings, dict):
            raise ValueError("영상 설정을 다시 확인해 주세요.")
        title = settings.get("title", "").strip() if isinstance(settings.get("title"), str) else ""
        if len(title) > 55:
            raise ValueError("앨범 제목을 55자 이내로 입력해 주세요.")
        width, seconds = settings.get("width", 960), settings.get("seconds", 2.5)
        if width not in (960, 1920, 3840) or type(seconds) not in (float, int) or not .75 <= seconds <= 15:
            raise ValueError("해상도와 사진당 재생 시간을 확인해 주세요.")
        audio = settings.get("audio") or None
        if audio:
            if not isinstance(audio, str):
                raise ValueError("음악 파일 경로를 확인해 주세요.")
            audio = Path(audio).expanduser().resolve(strict=True)
            if not audio.is_file() or audio.suffix.lower() not in {".aac", ".flac", ".m4a", ".mp3", ".ogg", ".wav"}:
                raise ValueError("MP3, M4A, WAV 등의 음악 파일을 선택해 주세요.")
        if not shutil.which("ffmpeg"):
            raise ValueError("영상 제작에 FFmpeg가 필요합니다. 설치 후 다시 시도해 주세요.")
        identifier = secrets.token_hex(12)
        with self.jobs_lock:
            if any(job["state"] in ("queued", "running") for job in self.jobs.values()):
                raise ValueError("만드는 중인 영상이 있습니다.")
            self.jobs[identifier] = {"state": "queued", "title": title or "우리의 앨범"}
        self.pool.submit(self.make_reel, identifier, ids, title or "우리의 앨범", width, seconds, audio)
        return {"id": identifier}

    def make_reel(self, identifier, ids, title, width, seconds, audio):
        with self.jobs_lock:
            self.jobs[identifier]["state"] = "running"
        try:
            shots = []
            for i in ids:
                row = self.photo(i)
                shots.append({"id": i, "day": row["day"], "date_source": row["date_source"],
                              "path": str(original(row))})
            shots = people.verify_selection(shots, ids)
            self.output.mkdir(mode=0o700, parents=True, exist_ok=True)
            path = self.output / f"{identifier}.mp4"
            result = render({"title": title, "shots": shots}, path, width=width, seconds=seconds, audio=audio)
            result.pop("output")
            result.update(state="done", url=f"/api/video/{identifier}")
        except (*people.IMAGE_ERRORS, RuntimeError, sqlite3.Error) as error:
            result = {"state": "error", "error": str(error)}
        with self.jobs_lock:
            self.jobs[identifier].update(result)

    def status(self, identifier):
        with self.jobs_lock:
            job = self.jobs.get(identifier)
            if not job:
                raise FileNotFoundError("이 영상 작업을 찾을 수 없습니다.")
            return job.copy()


def get_tags(conn, ids):
    badges = {}
    if ids:
        placeholders = ",".join("?" for _ in ids)
        for row in conn.execute(f"SELECT photo_id,name FROM tags WHERE photo_id IN ({placeholders}) ORDER BY name", ids):
            badges.setdefault(row["photo_id"], []).append(row["name"])
    return badges


def photo_ids(data):
    ids = data.get("ids")
    if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_SHOTS or not all(isinstance(i, str) and PHOTO_ID.fullmatch(i) for i in ids):
        raise ValueError("사진을 1장 이상 200장 이하로 선택해 주세요.")
    return list(dict.fromkeys(ids))


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port, studio):
        super().__init__(("127.0.0.1", port), Handler)
        self.studio = studio
        self.origins = {f"http://{host}:{self.server_port}" for host in ("127.0.0.1", "localhost")}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def send_data(self, data, kind, status=HTTPStatus.OK):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, payload, status=HTTPStatus.OK):
        self.send_data(json.dumps(payload, ensure_ascii=False).encode(), "application/json; charset=utf-8", status)

    def do_GET(self):
        self.handle_request(False)

    def do_POST(self):
        self.handle_request(True)

    def handle_request(self, write):
        studio = self.server.studio
        if f"http://{self.headers.get('Host')}" not in self.server.origins:
            self.send_json({"error": "이 컴퓨터에서만 열 수 있습니다."}, HTTPStatus.FORBIDDEN)
            return
        if write and (self.headers.get("Origin") not in self.server.origins
                      or not secrets.compare_digest(self.headers.get("X-Memory-Reel", ""), studio.token)):
            self.send_json({"error": "페이지를 새로고침해 주세요."}, HTTPStatus.FORBIDDEN)
            return
        target = urlsplit(self.path)
        path, query = target.path, parse_qs(target.query)
        try:
            if write:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 64 * 1024:
                    raise ValueError("요청 크기가 올바르지 않습니다.")
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict):
                    raise ValueError("요청을 읽지 못했습니다.")
                routes = {"/api/index": studio.scan, "/api/tag": studio.tag,
                          "/api/render": studio.start_render, "/api/person-search": studio.face_search}
                if path not in routes:
                    raise FileNotFoundError()
                self.send_json(routes[path](data))
            elif path in ASSETS:
                filename, kind = ASSETS[path]
                self.send_data((WEB / filename).read_bytes(), f"{kind}; charset=utf-8")
            elif path == "/api/workspace":
                self.send_json(studio.workspace())
            elif path == "/api/photos":
                self.send_json(studio.photos(query))
            elif path.startswith("/api/photo/"):
                image = original(studio.photo(path.rsplit("/", 1)[-1]))
                width = 1200 if query.get("full") == ["1"] else 520
                self.send_data(thumbnail(image, image.stat().st_mtime_ns, width), "image/jpeg")
            elif path.startswith("/api/faces/"):
                self.send_json(studio.faces(path.rsplit("/", 1)[-1]))
            elif path.startswith("/api/job/"):
                self.send_json(studio.status(path.rsplit("/", 1)[-1]))
            elif path.startswith("/api/video/"):
                identifier = path.rsplit("/", 1)[-1]
                if not JOB_ID.fullmatch(identifier):
                    raise FileNotFoundError("영상을 찾을 수 없습니다.")
                self.send_video(studio.output / (identifier + ".mp4"), "download" in query)
            else:
                raise FileNotFoundError()
        except (BrokenPipeError, ConnectionResetError):
            return
        except FileNotFoundError as error:
            self.send_json({"error": str(error) or "사진이나 파일을 찾을 수 없습니다."}, HTTPStatus.NOT_FOUND)
        except (*people.IMAGE_ERRORS, RuntimeError, sqlite3.Error) as error:
            self.send_json({"error": str(error)}, HTTPStatus.BAD_REQUEST)

    def send_video(self, path, download):
        size = path.stat().st_size
        start, end = 0, size - 1
        request = self.headers.get("Range")
        status = HTTPStatus.OK
        if request:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", request)
            if not match or not any(match.groups()):
                self.send_error(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                return
            first, last = match.groups()
            if first:
                start = int(first)
                end = min(end, int(last)) if last else end
            else:
                start = max(0, size - int(last))
            if start > end:
                self.send_error(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                return
            status = HTTPStatus.PARTIAL_CONTENT
        self.send_response(status)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        if status == HTTPStatus.PARTIAL_CONTENT:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if download:
            self.send_header("Content-Disposition", 'attachment; filename="memory-reel.mp4"')
        self.end_headers()
        with path.open("rb") as stream:
            stream.seek(start)
            remaining = end - start + 1
            while remaining and (chunk := stream.read(min(128 * 1024, remaining))):
                self.wfile.write(chunk)
                remaining -= len(chunk)


def serve(db, port, people_db, models, research_models):
    studio = Studio(db, people_db, models, research_models)
    with LocalServer(port, studio) as server:
        print(f"Memory Reel · http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            studio.pool.shutdown()
