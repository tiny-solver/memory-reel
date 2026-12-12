"""The local photo library and reel editor."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date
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
import subprocess
import threading
from urllib.parse import parse_qs, urlsplit

from . import archive, catalog, mover, people, research_faces, trash, videos, work
from .render import open_photo, render
from .web_media import send_media

WEB = Path(__file__).with_name("web")
PAGE_SIZE = 24
ARCHIVE_PAGE_SIZE = 48
MAX_SHOTS = 200
PHOTO_ID = re.compile(r"[a-f0-9]{20}")
JOB_ID = re.compile(r"[a-f0-9]{24}")
ASSETS = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
          "/app.js": ("app.js", "text/javascript"), "/library": ("library.html", "text/html"),
          "/library.css": ("library.css", "text/css"), "/library.js": ("library.js", "text/javascript")}
IMAGE_CACHE = "private, max-age=604800"


@lru_cache(maxsize=120)
def thumbnail(path, modified, width):
    picture = open_photo(path, width)
    buffer = BytesIO()
    picture.save(buffer, "JPEG", quality=87, optimize=True)
    return buffer.getvalue()


@lru_cache(maxsize=120)
def video_poster(path, modified):
    cache = path.parent / "@eaDir" / path.name / "SYNOPHOTO_THUMB_M.jpg"
    if cache.is_file() and cache.stat().st_mtime_ns >= modified:
        return thumbnail(cache, cache.stat().st_mtime_ns, 520)
    try:
        result = subprocess.run(
            ["ffmpeg", "-v", "error", "-threads", "1", "-i", str(path), "-map", "0:v:0",
             "-frames:v", "1", "-filter_threads", "1", "-vf", "scale=520:-2",
             "-f", "image2pipe", "-c:v", "mjpeg", "-threads", "1", "pipe:1"],
            capture_output=True, check=True, timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        raise FileNotFoundError("동영상 미리보기를 읽을 수 없습니다.") from None
    if not result.stdout:
        raise FileNotFoundError("동영상 미리보기를 읽을 수 없습니다.")
    return result.stdout


def public_video(row, *, tags=()):
    identifier = row["id"]
    return {"id": identifier, "kind": "video", "title": Path(row["rel"]).stem,
            "day": row["day"], "dateSource": row["date_source"], "tags": list(tags),
            "thumbnail": f"/api/recording/{identifier}/poster",
            "stream": f"/api/recording/{identifier}"}


def timeline_people(file):
    try:
        entries = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(entries, list):
        return []
    people = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name, birth = entry.get("name"), entry.get("birth")
        if not isinstance(name, str) or not name.strip() or not isinstance(birth, str):
            continue
        try:
            date.fromisoformat(birth + "-01-01" if re.fullmatch(r"[0-9]{4}", birth) else birth)
        except ValueError:
            continue
        people.append({"name": name.strip()[:60], "birth": birth})
    return people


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
        photo_dir = WEB / "demo"
        for picture in json.loads((photo_dir / "manifest.json").read_text(encoding="utf-8")):
            identifier, rel = picture["id"], picture["file"]
            if (photo_dir / rel).is_file():
                self.demo[identifier] = {"id": identifier, "root": str(photo_dir), "rel": rel,
                                         "day": picture["day"], "date_source": "demo",
                                         "title": picture["title"], "tags": picture["tags"]}
        with closing(catalog.open_catalog(self.db)):
            pass
        self.archive = archive.Archive(self.db.parent / "archive.sqlite3")
        self.archive_files = self.db.parent / "archive"
        link = os.environ.get("MEMORY_REEL_MOVER")
        self.trash = trash.Trash(self.archive, self.db.parent / "trash.sqlite3", self.archive_files,
                                 mover.Client(link) if link else None,
                                 ((self.db, trash.CATALOG_TABLES), (self.people_db, trash.PEOPLE_TABLES)))
        self.archive.marked = self.trash.marked
        self.work = work.Work(self.db.parent / "work")

    def library_file(self, folder, name, pattern):
        if not pattern.fullmatch(name):
            raise ValueError("자료 번호가 올바르지 않습니다.")
        path = self.archive_files / folder / name[:2] / f"{name}.jpg"
        return path.read_bytes() if path.is_file() else None

    def library_original(self, identifier):
        row = self.archive.asset_row(identifier)
        root, rel = self.archive.locate(row["rel"])
        root = root.resolve()
        path = (root / rel).resolve(strict=True)
        if not path.is_relative_to(root) or not path.is_file():
            raise FileNotFoundError("원본 파일을 찾을 수 없습니다.")
        return row, path

    def library_thumb(self, identifier, width):
        folder = "previews" if width > 600 else "thumbs"
        if data := self.library_file(folder, identifier, archive.ASSET_ID):
            return data
        if folder == "previews" and (data := self.library_file("thumbs", identifier, archive.ASSET_ID)):
            row = self.archive.asset_row(identifier)
            if row["kind"] == "video":
                return data
        row, path = self.library_original(identifier)
        if row["kind"] == "video":
            return video_poster(path, path.stat().st_mtime_ns)
        return thumbnail(path, path.stat().st_mtime_ns, width)

    def library_summary(self):
        if not self.archive.ready():
            return {"ready": False, "token": self.token}
        return {"ready": True, "token": self.token, **self.archive.summary()}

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
                SELECT root AS path, synology_cache AS cached,
                    (SELECT count(*) FROM photos WHERE photos.root=source_options.root) +
                    (SELECT count(*) FROM videos WHERE videos.root=source_options.root) AS count
                FROM source_options ORDER BY root
            """)]
            tags = [row[0] for row in conn.execute("""
                SELECT name FROM tags UNION SELECT name FROM video_tags ORDER BY name LIMIT 80
            """)]
            years = [row[0] for row in conn.execute("""
                SELECT DISTINCT substr(day,1,4) AS year FROM photos
                UNION SELECT DISTINCT substr(day,1,4) FROM videos ORDER BY year DESC
            """)]
        ready = self.archive.ready()
        if ready:
            summary = self.archive.summary()
            sources = self.archive.source_counts()
            tags, years = self.archive.desk_filters()
        return {"token": self.token, "archive": ready, "sources": sources, "tags": tags, "years": years,
                "demoTags": ["가족", "소율", "엄마", "아빠"],
                "demoYears": sorted({x["day"][:4] for x in self.demo.values()}, reverse=True),
                "demoCount": len(self.demo), "faceSearch": not ready and self.can_search_faces(),
                "timelinePeople": timeline_people(self.db.parent / "timeline-people.json"),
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
        kind = get("media", "photo")
        if kind not in {"all", "photo", "video"}:
            raise ValueError("자료 종류를 다시 선택해 주세요.")
        if self.archive.ready():
            return self.archive.desk_page(query, ARCHIVE_PAGE_SIZE)
        columns = "id,root,rel,label,day,date_source"
        selections = []
        if kind != "video":
            selections.append(f"SELECT {columns}, 'photo' AS kind FROM photos")
        if kind != "photo":
            selections.append(f"SELECT {columns}, 'video' AS kind FROM videos")
        media = " UNION ALL ".join(selections)
        clauses, params = [], []
        if year:
            clauses.append("day BETWEEN ? AND ?")
            params.extend((year + "-01-01", year + "-12-31"))
        if tag:
            clauses.append("id IN (SELECT photo_id FROM tags WHERE name=? UNION SELECT video_id FROM video_tags WHERE name=?)")
            params.extend([catalog.normalize(tag)] * 2)
        if source:
            clauses.append("root=?")
            params.append(source)
        with closing(catalog.open_catalog(self.db)) as conn:
            if text:
                exact_tag = conn.execute("""
                    SELECT 1 FROM tags WHERE name=?
                    UNION ALL SELECT 1 FROM video_tags WHERE name=? LIMIT 1
                """, (text, text)).fetchone()
                if exact_tag:
                    clauses.append("id IN (SELECT photo_id FROM tags WHERE name=? UNION SELECT video_id FROM video_tags WHERE name=?)")
                    params.extend((text, text))
                else:
                    clauses.append("""(
                        instr(label, ?) > 0
                        OR id IN (SELECT photo_id FROM tags WHERE instr(name, ?) > 0
                                  UNION SELECT video_id FROM video_tags WHERE instr(name, ?) > 0)
                    )""")
                    params.extend([text] * 3)
            where = " WHERE " + " AND ".join(clauses) if clauses else ""
            total = conn.execute(f"SELECT count(*) FROM ({media}) AS media{where}", params).fetchone()[0]
            rows = conn.execute(
                f"SELECT id,rel,day,date_source,kind FROM ({media}) AS media{where} ORDER BY day {order},id {order} LIMIT ? OFFSET ?",
                (*params, PAGE_SIZE, offset),
            ).fetchall()
            badges = get_tags(conn, [row["id"] for row in rows])
        return {"total": total, "items": [
            (public_video if row["kind"] == "video" else public_photo)(row, tags=badges.get(row["id"], ()))
            for row in rows
        ]}

    def photo(self, identifier):
        if not PHOTO_ID.fullmatch(identifier):
            raise ValueError("사진 번호가 올바르지 않습니다.")
        if identifier in self.demo:
            return self.demo[identifier]
        if self.archive.ready():
            row = self.archive.asset_row(identifier)
            if row["kind"] != "photo":
                raise FileNotFoundError("사진이 아닙니다.")
            root, rel = self.archive.locate(row["rel"])
            return {**dict(row), "root": str(root), "rel": rel}
        with closing(catalog.open_catalog(self.db)) as conn:
            row = conn.execute("SELECT * FROM photos WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise FileNotFoundError("목록에서 이 사진을 찾을 수 없습니다.")
        return row

    def recording(self, identifier):
        if not PHOTO_ID.fullmatch(identifier):
            raise ValueError("동영상 번호가 올바르지 않습니다.")
        if self.archive.ready():
            row, path = self.library_original(identifier)
            if row["kind"] != "video":
                raise FileNotFoundError("동영상이 아닙니다.")
            return path
        with closing(catalog.open_catalog(self.db)) as conn:
            row = conn.execute("SELECT root,rel FROM videos WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise FileNotFoundError("목록에서 이 동영상을 찾을 수 없습니다.")
        return original(row)

    def recording_poster(self, identifier):
        if self.archive.ready():
            return self.library_thumb(identifier, 520)
        video = self.recording(identifier)
        cover = self.db.parent / "recording-posters" / f"{identifier}.jpg"
        if cover.is_file() and not cover.is_symlink():
            return thumbnail(cover, cover.stat().st_mtime_ns, 520)
        return video_poster(video, video.stat().st_mtime_ns)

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
                    ignore = self.db.parent / "drive-cache"
                    result = catalog.index(conn, root, min(6, os.cpu_count() or 2), ignore=ignore,
                                           use_cache=bool(use_cache))
                    if data.get("videos"):
                        result["videos"] = videos.index(conn, root, 4, ignore=ignore)
                    results.append(result)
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
            raise ValueError("내 보관함의 자료에 태그를 추가할 수 있습니다.")
        if self.archive.ready():
            return self.archive.tag_assets(label, ids)
        with closing(catalog.open_catalog(self.db)) as conn:
            return catalog.tag_media(conn, label, ids)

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
        for row in conn.execute(
            f"SELECT photo_id AS id,name FROM tags WHERE photo_id IN ({placeholders}) "
            f"UNION ALL SELECT video_id,name FROM video_tags WHERE video_id IN ({placeholders}) ORDER BY name",
            (*ids, *ids),
        ):
            badges.setdefault(row["id"], []).append(row["name"])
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

    def send_data(self, data, kind, status=HTTPStatus.OK, cache="no-store"):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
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
                          "/api/render": studio.start_render, "/api/person-search": studio.face_search,
                          "/api/library/person": studio.archive.edit_person, "/api/library/merge": studio.archive.merge,
                          "/api/library/group": studio.archive.edit_group, "/api/library/face": studio.archive.move_face, "/api/library/hints": studio.archive.answer_hints,
                          "/api/library/trash/mark": studio.trash.mark, "/api/library/trash/remove": studio.trash.remove,
                          "/api/library/trash/restore": studio.trash.restore, "/api/library/trash/purge": studio.trash.purge}
                if path not in routes:
                    raise FileNotFoundError()
                self.send_json(routes[path](data))
            elif path in ASSETS:
                filename, kind = ASSETS[path]
                self.send_data((WEB / filename).read_bytes(), f"{kind}; charset=utf-8")
            elif path == "/sample.mp4":
                self.send_video(WEB / "demo" / "sample.mp4", False)
            elif path.startswith("/api/library/"):
                self.library_get(studio, path.removeprefix("/api/library/"), query)
            elif path == "/api/workspace":
                self.send_json(studio.workspace())
            elif path == "/api/photos":
                self.send_json(studio.photos(query))
            elif path.startswith("/api/photo/"):
                identifier = path.rsplit("/", 1)[-1]
                row = studio.photo(identifier)
                width = 1200 if query.get("full") == ["1"] else 520
                if identifier not in studio.demo and studio.archive.ready():
                    self.send_data(studio.library_thumb(identifier, width), "image/jpeg", cache=IMAGE_CACHE)
                    return
                image = original(row)
                self.send_data(thumbnail(image, image.stat().st_mtime_ns, width), "image/jpeg")
            elif link := re.fullmatch(r"/api/recording/([a-f0-9]{20})(/poster)?", path):
                if link[2]:
                    self.send_data(studio.recording_poster(link[1]), "image/jpeg")
                else:
                    video = studio.recording(link[1])
                    content_type = videos.TYPES.get(video.suffix.lower())
                    if content_type is None:
                        raise FileNotFoundError("지원하는 동영상 파일을 찾을 수 없습니다.")
                    send_media(self, video, content_type)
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

    def library_get(self, studio, path, query):
        lib = studio.archive
        if path == "templates":
            self.send_json(json.loads((Path(__file__).with_name("templates.json")).read_text(encoding="utf-8")))
            return
        pages = {"summary": studio.library_summary, "people": lib.people, "places": lib.places, "albums": lib.albums, "trips": lib.trips, "family": lib.family_candidates, "hints": lambda: lib.hints(query), "trash": studio.trash.summary, "work": studio.work.list,
                 "timeline": lambda: lib.timeline(query), "month": lambda: lib.month_cursor(query)}
        if path in pages:
            if path != "summary" and not lib.ready():
                raise FileNotFoundError("아직 새 색인이 없습니다.")
            self.send_json(pages[path]())
        elif link := re.fullmatch(r"(thumb|preview)/([a-f0-9]{20})", path):
            self.send_data(studio.library_thumb(link[2], 1600 if link[1] == "preview" else 480), "image/jpeg",
                           cache=IMAGE_CACHE)
        elif link := re.fullmatch(r"face/([a-f0-9]{20}-\d{1,3})", path):
            data = studio.library_file("faces", link[1], archive.FACE_ID)
            if data is None:
                raise FileNotFoundError("얼굴 사진을 찾을 수 없습니다.")
            self.send_data(data, "image/jpeg", cache=IMAGE_CACHE)
        elif link := re.fullmatch(r"work/([a-z0-9-]{1,60})", path):
            self.send_json(studio.work.get(link[1]))
        elif link := re.fullmatch(r"asset/([a-f0-9]{20})", path):
            self.send_json(lib.asset(link[1]))
        elif link := re.fullmatch(r"video/([a-f0-9]{20})", path):
            row, video = studio.library_original(link[1])
            content_type = videos.TYPES.get(video.suffix.lower())
            if row["kind"] != "video" or content_type is None:
                raise FileNotFoundError("재생할 수 있는 동영상이 아닙니다.")
            send_media(self, video, content_type)
        elif link := re.fullmatch(r"original/([a-f0-9]{20})", path):
            row, picture = studio.library_original(link[1])
            if row["kind"] != "photo":
                raise FileNotFoundError("사진이 아닙니다.")
            self.send_data(thumbnail(picture, picture.stat().st_mtime_ns, 3000), "image/jpeg")
        else:
            raise FileNotFoundError()

    def send_video(self, path, download):
        send_media(self, path, "video/mp4", download="memory-reel.mp4" if download else None)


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
