from contextlib import closing
from pathlib import Path
import json
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from memory_reel import catalog, cli
from memory_reel.demo import make_demo, postcard


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        self.source, self.reference = make_demo(self.root / "fixture")
        self.db = self.root / "catalog.sqlite3"

    def test_resize_match_and_incremental_scan(self):
        with closing(catalog.open_catalog(self.db)) as db:
            self.assertEqual(catalog.index(db, self.source, 2)["indexed"], 10)
            originals = catalog.matches(db, self.reference, 2)
            self.assertTrue(originals[0]["rel"].endswith("20240810_04.jpg"))
            self.assertEqual(originals[0]["date_source"], "exif")
            self.assertLess(originals[0]["hash_distance"], 16)
            self.assertEqual(catalog.index(db, self.source, 2)["unchanged"], 10)
            Path(originals[0]["path"]).unlink()
            self.assertEqual(catalog.index(db, self.source, 2)["removed"], 1)
            self.assertNotEqual(catalog.matches(db, self.reference, 1)[0]["id"], originals[0]["id"])

    def test_tags_and_sampling_across_sources(self):
        another_source = self.root / "phone"
        another_source.mkdir()
        postcard(19).save(another_source / "2024-08-20.jpg")
        with closing(catalog.open_catalog(self.db)) as db:
            catalog.index(db, self.source, 2)
            catalog.index(db, another_source, 2)
            gallery = catalog.sample(catalog.browse(db), 3)
            self.assertEqual(len({shot["day"] for shot in gallery}), 3)
            self.assertEqual(gallery[-1]["day"], "2024-08-20")
            self.assertEqual(gallery[-1]["date_source"], "path")
            selected = [gallery[0]["id"], gallery[-1]["id"][:6]]
            catalog.tag_photos(db, " Friends ", selected)
            rows = catalog.browse(db, tag="FRIENDS")
            self.assertEqual([row["id"] for row in rows], [gallery[0]["id"], gallery[-1]["id"]])

    def test_synology_mode_uses_cached_image_and_can_restore_exif(self):
        original = self.source / "phone" / "20240808_01.jpg"
        with Image.open(original) as photo:
            resized = photo.copy()
        renamed = original.with_name("2024-08-06.jpg")
        original.rename(renamed)
        cache = renamed.parent / "@eaDir" / renamed.name
        cache.mkdir(parents=True)
        resized.thumbnail((120, 120))
        resized.save(cache / "SYNOPHOTO_THUMB_M.jpg")
        with closing(catalog.open_catalog(self.db)) as db:
            catalog.index(db, self.source, 2, use_cache=True)
            match = catalog.browse(db, query=renamed.name)[0]
            self.assertEqual((match["day"], match["date_source"], match["width"]), ("2024-08-06", "path", 120))
            catalog.index(db, self.source, 2)
            match = catalog.browse(db, query=renamed.name)[0]
            self.assertEqual((match["day"], match["date_source"], match["width"]), ("2024-08-08", "exif", 900))

    def test_empty_mount_does_not_clear_index(self):
        with closing(catalog.open_catalog(self.db)) as db:
            catalog.index(db, self.source, 2)
            for file in self.source.rglob("*.jpg"):
                file.unlink()
            with self.assertRaisesRegex(ValueError, "empty"):
                catalog.index(db, self.source, 2)
            self.assertEqual(len(catalog.browse(db)), 10)

    def test_drive_copy_handoff(self):
        with patch.object(cli.shutil, "which", return_value="/bin/rclone"), patch.object(cli.subprocess, "run") as copy:
            target = cli.import_drive("example:Family/Album", self.db)
        self.assertTrue(target.is_dir())
        args = copy.call_args.args[0]
        self.assertEqual(args[:4], ["/bin/rclone", "copy", "example:Family/Album", str(target)])
        self.assertIn("*.heic", args)
        self.assertTrue(copy.call_args.kwargs["check"])

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is required.")
    def test_public_demo_renders_and_decodes(self):
        args = cli.parser().parse_args(["demo", str(self.root / "demo")])
        result = cli.run(args)
        self.assertEqual(result["photos"], 7)
        self.assertTrue(result["anchor"]["rel"].endswith("20240810_04.jpg"))
        subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", result["output"], "-f", "null", "-"], check=True)
        plan = json.loads((self.root / "demo" / "demo.plan.json").read_text())
        self.assertEqual(len(plan["shots"]), 7)


if __name__ == "__main__":
    unittest.main()
