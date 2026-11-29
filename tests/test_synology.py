from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO, StringIO
import json
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from PIL import Image

from memory_reel import cli, synology


class SynologyTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup((scratch := tempfile.TemporaryDirectory()).cleanup)
        self.directory = Path(scratch.name).resolve()
        self.mount = self.directory / "Photos"
        self.source = self.mount / "아이 사진"
        self.source.mkdir(parents=True)
        self.preview = BytesIO()
        Image.new("RGB", (36, 48), "#93bcdf").save(self.preview, "JPEG")
        self.requests = []

    def photo(self, name, capture):
        path = self.source / name
        exif = Image.Exif()
        exif[36867] = capture
        Image.new("RGB", (128, 96), "#624125").save(path, exif=exif)
        return path

    def start_server(self, responses):
        def handle(request):
            url = urlsplit(request.path)
            query = (request.rfile.read(int(request.headers["Content-Length"])).decode()
                     if request.command == "POST" else url.query)
            args = {key: values[0] for key, values in parse_qs(query).items()}
            self.requests.append(args)
            result = responses(args)
            if isinstance(result, bytes):
                content, content_type = result, "image/jpeg"
            else:
                content, content_type = json.dumps(result).encode(), "application/json"
            request.send_response(200)
            request.send_header("Content-Type", content_type)
            request.send_header("Content-Length", str(len(content)))
            request.end_headers()
            request.wfile.write(content)

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            do_GET = do_POST = handle

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def test_review_then_render_only_selected_originals_in_capture_order(self):
        first = self.photo("first.jpg", "2022:03:01 09:00:20")
        last = self.photo("last.jpg", "2022:03:01 09:00:30")
        (self.source / "unapproved.jpg").write_bytes(b"Do not open this original.")
        geotagged = self.photo("trip.jpg", "2022:02:01 12:00:00")
        already = self.photo("already.jpg", "2021:01:01 02:00:00")
        timestamp = int(datetime(2022, 4, 6, 13).timestamp())

        def item(n, file, address="", offset=0):
            return {"id": n, "filename": file, "folder_id": 12, "time": timestamp+offset,
                    "additional": {"address": {"city": address},
                                   "thumbnail": {"unit_id": int(n)+1000, "cache_key": f"{n}_42"}}}

        def responses(args):
            api, method = args["api"], args["method"]
            if api == "SYNO.API.Auth":
                result = {"sid": "test-sid", "synotoken": "test-token"} if method == "login" else {}
            elif args.get("_sid") != "test-sid" or args.get("SynoToken") != "test-token":
                return {"success": False, "error": {"code": 105}}
            elif api.endswith(".Browse.Person"):
                result = {"list": [{"id": 1, "name": "Child", "item_count": 5}]}
            elif api.endswith(".Browse.Item"):
                items = [item(21, last.name), item(22, first.name, offset=2), item(23, "unapproved.jpg", offset=3),
                         item(24, geotagged.name, "제주시"), item(25, already.name),
                         item(26, "../bad.jpg"), item(27, "missing.jpg")]
                result = {"list": items if args["person_id"] == "1" else items[:1]}
            elif api.endswith(".Browse.Folder"):
                result = {"folder": {"name": "/아이 사진"}}
            elif api.endswith(".Thumbnail"):
                self.assertEqual(json.loads(args["size"]), "sm")
                self.assertEqual(json.loads(args["type"]), "unit")
                return self.preview.getvalue()
            else:
                raise AssertionError(api)
            return {"success": True, "data": result}

        origin = self.start_server(responses)
        credentials = ["--server", origin, "--user", "example", "--password-stdin"]
        with patch("sys.stdin", StringIO("fixture-password\n")):
            albums = cli.run(cli.parser().parse_args(["synology", "albums", *credentials]))
        self.assertEqual(albums, [{"id": 1, "name": "Child", "photos": 5}])

        previous = self.directory / "known.plan.json"
        cli.save_plan(previous, {"version": 1, "title": "previous", "shots": [
            {"id": "arbitrary", "day": "2021-01-01", "date_source": "exif", "path": str(already)}
        ]})
        out = self.directory / "review"
        args = cli.parser().parse_args(["synology", "find", *credentials, "--album", "1", "--album", "2",
                                        "--root", str(self.mount), "--omit", "제주", "--exclude-plan",
                                        str(previous), "--out", str(out)])
        with patch("sys.stdin", StringIO("fixture-password\n")):
            result = cli.run(args)
        plan = Path(result["plan"])
        candidates = cli.load_plan(plan)
        self.assertEqual(len(candidates["shots"]), 3)
        self.assertEqual(result["unavailable_originals"], 2)
        self.assertEqual(candidates["shots"][0]["album_ids"], [1, 2])
        self.assertTrue(all(Path(sheet).is_file() for sheet in result["sheets"]))
        self.assertNotIn("test-token", plan.read_text())
        self.assertNotIn("fixture-password", plan.read_text())

        picked = self.directory / "approved.plan.json"
        video = self.directory / "child.mp4"
        arguments = ["synology", "render", str(plan), "--ids", "S001", "S002", "--out", str(video),
                     "--plan-out", str(picked)]
        with patch.object(cli, "render", return_value={"photos": 2}) as encoder:
            cli.run(cli.parser().parse_args(arguments))
            self.assertEqual(encoder.call_args.kwargs["width"], 3840)
        shots = cli.load_plan(picked)["shots"]
        self.assertEqual([shot["path"] for shot in shots], [str(first), str(last)])
        self.assertEqual([shot["capture_time"] for shot in shots], ["09:00:20", "09:00:30"])
        self.assertEqual(self.requests[-1]["method"], "logout")

        continued = self.directory / "continued.plan.json"
        args = arguments[:-1] + [str(continued), "--append-plan", str(previous)]
        with patch.object(cli, "render", return_value={"photos": 3}) as encoder:
            cli.run(cli.parser().parse_args(args))
        self.assertEqual(len(encoder.call_args.args[0]["shots"]), 3)
        self.assertEqual([shot["path"] for shot in cli.load_plan(continued)["shots"]],
                         [str(already), str(first), str(last)])

        with patch.object(cli, "render") as encoder:
            with self.assertRaisesRegex(ValueError, "Candidate code"):
                cli.run(cli.parser().parse_args(["synology", "render", str(plan), "--ids", "S999",
                                                 "--out", str(video)]))
            encoder.assert_not_called()

    def test_rejects_paths_outside_mount(self):
        elsewhere = self.directory / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "secret.jpg").touch()
        (self.mount / "link").symlink_to(elsewhere, target_is_directory=True)
        self.assertIsNone(synology.mounted_path(self.mount.resolve(), "/link", "secret.jpg"))
        self.assertIsNone(synology.mounted_path(self.mount.resolve(), "/../elsewhere", "secret.jpg"))
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            synology.Client("http://192.0.2.1:5000", "personal")


if __name__ == "__main__":
    unittest.main()
