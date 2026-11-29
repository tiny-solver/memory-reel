"""A read-only LAN picture frame for selected media."""

from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from ipaddress import ip_address, ip_network
import json
from pathlib import Path
import re
import secrets
import sqlite3
from urllib.parse import urlsplit

from .catalog import EXTENSIONS
from .render import open_photo
from .frame_notes import SceneNotes, default_path, scene_key
from .web_media import send_media

WEB = Path(__file__).with_name("web")
VIDEOS = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm"}
MUSIC = {".mp3": "audio/mpeg", ".m4a": "audio/mp4"}
ASSETS = {"/": ("frame.html", "text/html"), "/frame.js": ("frame.js", "text/javascript"),
          "/frame.css": ("frame.css", "text/css")}
PRIVATE_NETWORKS = tuple(map(ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
COOKIE = "memory_reel_frame"


def media_paths(folder):
    if folder is None:
        return [(WEB / "demo" / name).resolve(strict=True) for name in ("08.jpg", "sample.mp4", "06.jpg", "01.jpg")]
    root = folder.expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Choose a folder of pictures and videos.")
    extensions = EXTENSIONS | VIDEOS.keys()
    paths = [p for p in root.iterdir() if not p.name.startswith(".") and p.suffix.lower() in extensions
             and not p.is_symlink() and p.is_file()]
    if not paths:
        raise ValueError("This folder has no supported pictures or videos.")
    return sorted(paths, key=lambda path: (path.name.casefold(), path.name))


class FrameServer(ThreadingHTTPServer):
    def __init__(self, host, port, playlist, seconds, music=None, notes=None):
        self.music = music
        self.playlist = tuple(playlist)
        self.notes = notes
        self.scene_keys = tuple(map(scene_key, self.playlist)) if notes else ()
        self.seconds = seconds
        self.code = secrets.token_urlsafe(18)
        self.session = secrets.token_urlsafe(32)
        super().__init__((host, port), FrameHandler)
        self.host = f"{host}:{self.server_port}"
        self.origin = f"http://{self.host}"


class FrameHandler(BaseHTTPRequestHandler):
    def allowed_host(self):
        return self.headers.get("Host") == self.server.host

    def reply(self, status, data=b"", content_type="text/plain; charset=utf-8", *, cookie=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if cookie:
            self.send_header("Set-Cookie", f"{COOKIE}={cookie}; HttpOnly; SameSite=Strict; Path=/")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def authorized(self):
        try:
            cookies = SimpleCookie(self.headers.get("Cookie", ""))
            return COOKIE in cookies and secrets.compare_digest(cookies[COOKIE].value.encode(), self.server.session.encode())
        except CookieError:
            return False

    def do_POST(self):
        if not self.allowed_host() or self.headers.get("Origin") != self.server.origin:
            return self.reply(HTTPStatus.FORBIDDEN)
        if self.path == "/pair":
            return self.pair()
        if match := re.fullmatch(r"/notes/(\d{1,12})", self.path):
            if not self.authorized():
                return self.reply(HTTPStatus.UNAUTHORIZED)
            return self.save_note(int(match[1]))
        return self.reply(HTTPStatus.NOT_FOUND)

    def pair(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 1 <= length <= 256:
                return self.reply(HTTPStatus.BAD_REQUEST)
            code = self.rfile.read(length).strip()
        except ValueError:
            return self.reply(HTTPStatus.BAD_REQUEST)
        if not secrets.compare_digest(code, self.server.code.encode()):
            return self.reply(HTTPStatus.UNAUTHORIZED)
        return self.reply(HTTPStatus.NO_CONTENT, cookie=self.server.session)

    def reply_json(self, status, data):
        return self.reply(status, json.dumps(data).encode(), "application/json")

    def save_note(self, index):
        try:
            key = self.server.scene_keys[index]
            length = int(self.headers.get("Content-Length", "0"))
            if not 1 <= length <= 16_384:
                return self.reply(HTTPStatus.BAD_REQUEST)
            proposed = json.loads(self.rfile.read(length))
            saved, note = self.server.notes.save(key, proposed)
        except IndexError:
            return self.reply(HTTPStatus.NOT_FOUND)
        except ValueError:
            return self.reply(HTTPStatus.BAD_REQUEST)
        except sqlite3.Error:
            return self.reply(HTTPStatus.SERVICE_UNAVAILABLE)
        return self.reply_json(HTTPStatus.OK if saved else HTTPStatus.CONFLICT, note)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self.allowed_host():
            return self.reply(HTTPStatus.FORBIDDEN)
        route = urlsplit(self.path).path
        try:
            if route in ASSETS:
                path, content_type = ASSETS[route]
                return self.reply(HTTPStatus.OK, (WEB / path).read_bytes(), content_type + "; charset=utf-8")
            if route in {"/playlist", "/music"} or re.fullmatch(r"/media/\d{1,12}", route):
                if not self.authorized():
                    return self.reply(HTTPStatus.UNAUTHORIZED)
                if route == "/playlist":
                    items = [{"video": p.suffix.lower() in VIDEOS, "url": f"/media/{i}"}
                             for i, p in enumerate(self.server.playlist)]
                    playlist = {"seconds": self.server.seconds, "items": items}
                    if self.server.music:
                        playlist["music"] = "/music"
                    if self.server.notes:
                        playlist["notes"] = True
                        notes = self.server.notes.all()
                        for item, key in zip(items, self.server.scene_keys):
                            if note := notes.get(key):
                                item["note"] = note
                    return self.reply_json(HTTPStatus.OK, playlist)
                if route == "/music":
                    if not self.server.music:
                        return self.reply(HTTPStatus.NOT_FOUND)
                    return self.send_file(self.server.music, MUSIC[self.server.music.suffix.lower()])
                return self.media(int(route.rsplit("/", 1)[1]))
            return self.reply(HTTPStatus.NOT_FOUND)
        except (BrokenPipeError, ConnectionResetError):
            return
        except (FileNotFoundError, IndexError):
            return self.reply(HTTPStatus.NOT_FOUND)
        except (OSError, ValueError):
            return self.reply(HTTPStatus.UNPROCESSABLE_ENTITY)
        except sqlite3.Error:
            return self.reply(HTTPStatus.SERVICE_UNAVAILABLE)

    def media(self, index):
        path = self.server.playlist[index]
        if content_type := VIDEOS.get(path.suffix.lower()):
            return self.send_file(path, content_type)
        if path.resolve(strict=True) != path or not path.is_file():
            return self.reply(HTTPStatus.NOT_FOUND)
        with BytesIO() as data:
            open_photo(path, 1920).save(data, "JPEG", quality=90, optimize=True)
            return self.reply(HTTPStatus.OK, data.getvalue(), "image/jpeg")

    def send_file(self, path, content_type):
        if path.resolve(strict=True) != path or not path.is_file():
            return self.reply(HTTPStatus.NOT_FOUND)
        return send_media(self, path, content_type, head=self.command == "HEAD")


def serve(folder, host, port, seconds, music=None, notes=None):
    address = ip_address(host)
    if address.version != 4 or not (address.is_loopback or any(address in net for net in PRIVATE_NETWORKS)):
        raise ValueError("Use the private Wi-Fi IPv4 address of your computer, or 127.0.0.1.")
    if not 0 <= port <= 65535:
        raise ValueError("Use a port between 0 and 65535.")
    if music is not None:
        music = music.expanduser().resolve(strict=True)
        if not music.is_file() or music.suffix.lower() not in MUSIC:
            raise ValueError("Choose an MP3 or M4A file for the background music.")
    playlist = media_paths(folder)
    store = SceneNotes(notes or default_path(folder))
    with FrameServer(host, port, playlist, seconds, music, store) as server:
        link = f"{server.origin}/#{server.code}"
        print(f"Memory Reel Frame · {link}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
