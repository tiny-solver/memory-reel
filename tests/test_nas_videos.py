import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "archive_index" / "nas_videos.py"
spec = importlib.util.spec_from_file_location("nas_videos", SCRIPT)
nas_videos = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nas_videos)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg is needed")
class PosterTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name) / "photos"
        self.root.mkdir()
        self.out = Path(self.folder.name) / "out"
        self.clip = self.root / "clip.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=30:duration=4",
                        "-c:v", "mpeg4", "-g", "600", "-sc_threshold", "1000000000", str(self.clip)], check=True)

    def tearDown(self):
        self.folder.cleanup()

    def test_single_key_frame_clip_gets_a_poster(self):
        self.assertTrue(nas_videos.poster(self.clip, self.out / "poster.jpg", 4.0))

    def test_listed_clip_without_poster_is_read_again(self):
        self.out.mkdir()
        listing = self.out / "videos.jsonl"
        listing.write_text(json.dumps({"id": "x", "rel": "clip.mp4", "poster": False}) + "\n", encoding="utf-8")
        subprocess.run([sys.executable, str(SCRIPT), str(self.root), str(self.out)], check=True, capture_output=True)
        rows = [json.loads(line) for line in listing.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(row["rel"], row["poster"]) for row in rows], [("clip.mp4", True)])


if __name__ == "__main__":
    unittest.main()
