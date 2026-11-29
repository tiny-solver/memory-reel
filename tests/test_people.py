from contextlib import closing
from io import BytesIO
from pathlib import Path
import importlib.util
import tarfile
import tempfile
import unittest

from memory_reel import people
from memory_reel.demo import make_demo


class PeopleTest(unittest.TestCase):
    def test_distinct_assignments_across_reference_faces(self):
        assignments = people.assign_matches([(0.88, 1, 1), (0.77, 1, 2), (0.66, 2, 1)])
        self.assertEqual(
            {(item["reference_face"], item["image_face"]) for item in assignments},
            {(1, 2), (2, 1)},
        )

    def test_archive_paths_are_relative_and_keep_source_metadata(self):
        source = BytesIO()
        with tarfile.open(fileobj=source, mode="w", format=tarfile.PAX_FORMAT) as archive:
            for name in ["family/hello.jpg", "../elsewhere.jpg", "/tmp/elsewhere.jpg"]:
                member = tarfile.TarInfo(name)
                member.size = 4
                member.pax_headers = {"memory-reel.size": "900", "memory-reel.mtime-ns": "191919"}
                archive.addfile(member, BytesIO(b"test"))
        source.seek(0)
        entries = list(people.archive_files(Path("/photos"), source))
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].item.rel.as_posix(), "family/hello.jpg")
        self.assertEqual((entries[0].item.size, entries[0].item.mtime), (900, 191919))

    def test_picking_restores_original_capture_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, _ = make_demo(Path(tmp))
            first = source / "camera" / "20240810_04.jpg"
            last = source / "phone" / "20240812_09.jpg"
            shots = [
                {"id": "2222", "path": str(last), "day": "2026-01-01", "date_source": "mtime"},
                {"id": "1111", "path": str(first), "day": "2026-01-01", "date_source": "mtime"},
            ]
            plan = people.verify_selection(shots, ["2222", "1111"])
            self.assertEqual([shot["id"] for shot in plan], ["1111", "2222"])
            self.assertEqual([shot["day"] for shot in plan], ["2024-08-10", "2024-08-12"])

    @unittest.skipUnless(importlib.util.find_spec("cv2"), "Optional people dependencies are required.")
    def test_search_filters_and_requires_separate_people(self):
        import numpy as np

        vectors = np.eye(3, 128, dtype="<f4")
        with tempfile.TemporaryDirectory() as tmp, closing(people.open_index(Path(tmp) / "faces.sqlite")) as conn:
            for photo_id, subdir, assignments in [("both", "family", [0, 1]), ("solo", "family", [0]),
                                                   ("trip", "jeju trip", [0, 1])]:
                conn.execute("INSERT INTO person_photos VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                             (photo_id, "/photos", f"{subdir}/{photo_id}.jpg", 100, 0, "original",
                              "2024-06-02", "exif", "ok"))
                conn.executemany("INSERT INTO photo_faces VALUES (?,?,?,?)",
                                 [(photo_id, n, "", vectors[i].tobytes()) for n, i in enumerate(assignments, 1)])
            profiles = [(1, vectors[0]), (2, vectors[1])]
            results = people.search(conn, profiles, minimum=.363, limit=0, require=2, omit=["Jeju"])
            self.assertEqual([result["id"] for result in results], ["both"])
            self.assertEqual(len(results[0]["matches"]), 2)


if __name__ == "__main__":
    unittest.main()
