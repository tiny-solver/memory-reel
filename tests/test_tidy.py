from pathlib import Path
import json
import shutil
import tempfile
import unittest
from datetime import datetime

from PIL import Image, ImageDraw

from memory_reel import tidy
from memory_reel.demo import postcard


def photo(path, index, taken=None, size=None, rotate=0):
    path.parent.mkdir(parents=True, exist_ok=True)
    image = postcard(index)
    if size:
        image = image.resize(size)
    if rotate:
        image = image.rotate(rotate, expand=True)
    metadata = image.getexif()
    if taken:
        metadata[36867] = taken
    image.save(path, quality=92, exif=metadata)


class TidyTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        base = Path(scratch.name)
        self.root, self.box = base / "Photos", base / "quarantine"
        r = self.root
        photo(r / "Trip Jeju/IMG_1.jpg", 1, "2024:05:03 10:00:00")
        (r / "backup").mkdir()
        shutil.copy(r / "Trip Jeju/IMG_1.jpg", r / "backup/IMG_1 copy.jpg")
        photo(r / "phone/small.jpg", 1, "2024:05:03 10:00:00", size=(450, 315))
        photo(r / "Trip Jeju/IMG_2.jpg", 2, "2024:05:04 09:00:00")
        photo(r / "phone/IMG_2_sideways.jpg", 2, "2024:05:04 09:00:00", rotate=90)
        photo(r / "messenger/received.jpg", 3)
        (r / "messenger/received.jpg.json").write_text(json.dumps({"photoTakenTime": {"timestamp": "1700000000"}}))
        photo(r / "2023.12.25 Christmas/tree.jpg", 4)
        photo(r / "misc/clock.jpg", 5, "2000:01:01 00:00:00")
        photo(r / "Trip Jeju/same.jpg", 6, "2024:05:05 12:00:00")
        photo(r / "phone/same.jpg", 7, "2024:05:05 13:00:00")
        photo(r / "burst/B1.jpg", 8, "2024:05:06 08:00:00")
        frame = Image.open(r / "burst/B1.jpg")
        ImageDraw.Draw(frame).ellipse((380, 380, 520, 520), fill="#332a3b")
        metadata = frame.getexif()
        frame.save(r / "burst/B2.jpg", quality=92, exif=metadata)

    def run_plan(self):
        return tidy.plan(self.root, self.box, timezone_name="Asia/Seoul", workers=2, sheet=self.box.parent / "s.jpg")

    def test_plan_apply_undo(self):
        before = sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.is_file())
        result = self.run_plan()
        moves = {a["rel"]: a["to"] for a in result["actions"] if a["op"] == "move"}
        out = {a["rel"]: a for a in result["actions"] if a["op"] == "quarantine"}

        self.assertEqual(moves["Trip Jeju/IMG_1.jpg"], "2024/2024-05/IMG_1.jpg")
        self.assertEqual(set(out), {"backup/IMG_1 copy.jpg", "phone/small.jpg"})
        self.assertEqual(moves["burst/B2.jpg"], "2024/2024-05/B2.jpg")
        self.assertEqual(result["review"][0]["reason"], "rotated")
        self.assertEqual(moves["phone/IMG_2_sideways.jpg"], "2024/2024-05/IMG_2_sideways.jpg")
        self.assertEqual(moves["messenger/received.jpg"], "2023/2023-11/received.jpg")
        self.assertEqual(moves["2023.12.25 Christmas/tree.jpg"], "2023/2023-12/tree.jpg")
        self.assertEqual(moves["misc/clock.jpg"], "날짜확인/misc/clock.jpg")
        self.assertEqual({moves["Trip Jeju/same.jpg"], moves["phone/same.jpg"]},
                         {"2024/2024-05/same.jpg", "2024/2024-05/same_2.jpg"})
        self.assertTrue((self.box.parent / "s.jpg").exists())
        self.assertEqual(list(self.box.glob("*")), [])

        applied = tidy.apply(result)
        self.assertTrue((self.root / "2024/2024-05/IMG_1.jpg").exists())
        self.assertTrue((self.root / "2023/2023-11/received.jpg.json").exists())
        quarantined = self.box / f"정리-{result['created']}" / "Photos" / "phone/small.jpg"
        self.assertTrue(quarantined.exists())
        tags = json.loads(next(self.box.glob("*/folder-tags-*.json")).read_text())
        self.assertEqual(tags["2024/2024-05/IMG_1.jpg"], "Trip Jeju")

        self.assertEqual(tidy.undo([applied["manifest"]])["skipped"], 0)
        after = sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.is_file())
        self.assertEqual(after, before)

    def test_second_plan_changes_nothing(self):
        tidy.apply(self.run_plan())
        again = self.run_plan()
        self.assertEqual([a for a in again["actions"]], [])


if __name__ == "__main__":
    unittest.main()


class NameTimeTest(unittest.TestCase):
    def test_times_in_phone_and_messenger_file_names(self):
        from zoneinfo import ZoneInfo
        seoul = ZoneInfo("Asia/Seoul")
        self.assertEqual(tidy.name_time("img_20231006160422025.jpg", seoul), datetime(2023, 10, 6, 16, 4, 22))
        self.assertEqual(tidy.name_time("S__10133536_0_20240705152141620.jpg", seoul), datetime(2024, 7, 5, 15, 21, 41))
        self.assertEqual(tidy.name_time("kakaotalk_1572096870717.mp4", seoul), datetime(2019, 10, 26, 22, 34, 30, 717000))
        self.assertIsNone(tidy.name_time("1176.jpg", seoul))
        self.assertIsNone(tidy.name_time("IMG_0023.JPG", seoul))
