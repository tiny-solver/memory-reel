import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from memory_reel.frame import FrameServer, WEB, media_paths
from memory_reel.frame_notes import SceneNotes, scene_key


class FrameTest(unittest.TestCase):
    def test_frame_only_serves_selected_media_after_pairing(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copyfile(WEB / "demo" / "08.jpg", root / "01.jpg")
            shutil.copyfile(WEB / "demo" / "sample.mp4", root / "02.mp4")
            (root / "03.jpg").symlink_to(WEB / "demo" / "06.jpg")
            playlist = media_paths(root)
            self.assertEqual([item.name for item in playlist], ["01.jpg", "02.mp4"])
            music = (root / "frame-audio.m4a").resolve()
            music.write_bytes(b"0123456789")
            notes = SceneNotes(root / "scene-notes.sqlite3")
            with FrameServer("127.0.0.1", 0, playlist, 5, music, notes) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                self.addCleanup(thread.join)
                try:
                    self.check_http(server)
                    self.assertEqual(SceneNotes(notes.path).all()[scene_key(playlist[0])]["place"], "Park")
                finally:
                    server.shutdown()

    def check_http(self, server):
        def request(path, data=None, headers=None):
            return urlopen(Request(server.origin + path, data=data, headers=headers or {}), timeout=3)

        def assert_error(status, path, data=None, headers=None):
            with self.assertRaises(HTTPError) as raised:
                request(path, data, headers)
            with raised.exception as response:
                self.assertEqual(response.code, status)

        for path in ("/playlist", "/media/0", "/music"):
            assert_error(401, path)
        assert_error(403, "/pair", server.code.encode(), {"Origin": "http://example.invalid"})
        assert_error(401, "/pair", b"wrong-code", {"Origin": server.origin})
        payload = json.dumps({"place": "Park", "story": "Our picnic", "version": 0}).encode()
        assert_error(401, "/notes/0", payload, {"Origin": server.origin})
        with request("/pair", server.code.encode(), {"Origin": server.origin}) as response:
            self.assertEqual(response.status, 204)
            cookie = response.headers["Set-Cookie"].split(";", 1)[0]
        with request("/playlist", headers={"Cookie": cookie}) as response:
            self.assertEqual(json.load(response), {"seconds": 5, "music": "/music", "notes": True, "items": [
                {"video": False, "url": "/media/0"}, {"video": True, "url": "/media/1"},
            ]})
        with request("/media/0", headers={"Cookie": cookie}) as response:
            self.assertEqual(response.headers["Content-Type"], "image/jpeg")
            self.assertEqual(response.read(2), b"\xff\xd8")
        with request("/media/1", headers={"Cookie": cookie, "Range": "bytes=0-1"}) as response:
            self.assertEqual(response.status, 206)
            self.assertEqual(response.headers["Content-Type"], "video/mp4")
            self.assertTrue(response.headers["Content-Range"].startswith("bytes 0-1/"))
            self.assertEqual(len(response.read()), 2)
        with request("/music", headers={"Cookie": cookie, "Range": "bytes=2-4"}) as response:
            self.assertEqual(response.status, 206)
            self.assertEqual(response.headers["Content-Type"], "audio/mp4")
            self.assertEqual(response.read(), b"234")
        assert_error(404, "/media/2", headers={"Cookie": cookie})
        note_headers = {"Origin": server.origin, "Cookie": cookie, "Content-Type": "application/json"}
        assert_error(403, "/notes/0", payload, {**note_headers, "Origin": "http://example.invalid"})
        with request("/notes/0", payload, note_headers) as response:
            self.assertEqual(json.load(response), {"place": "Park", "story": "Our picnic", "version": 1})
        with request("/notes/0", payload, note_headers) as response:
            self.assertEqual(json.load(response)["version"], 1)
        conflict = json.dumps({"place": "Museum", "story": "", "version": 0}).encode()
        assert_error(409, "/notes/0", conflict, note_headers)
        with request("/playlist", headers={"Cookie": cookie}) as response:
            items = json.load(response)["items"]
            self.assertEqual(items[0]["note"]["story"], "Our picnic")
            self.assertNotIn("note", items[1])
