from contextlib import closing
from pathlib import Path
import tempfile
import unittest

from memory_reel import archive


def make(path):
    with closing(archive.connect(path, create=True)) as conn, conn:
        conn.execute("INSERT INTO meta VALUES ('root', '/photos')")
        conn.execute("INSERT INTO places VALUES (1, '대한민국', '서울', '종로구', '종로1가', 37.4, 127.0)")
        conn.execute("INSERT INTO places VALUES (2, '베트남', 'Da Nang', '다낭', '', 16.0, 108.2)")
        rows = [("a" * 20, "photo", "2024/2024-01/a.jpg", "2024-01-02T10:00:00", 1),
                ("b" * 20, "photo", "2024/2024-01/b.jpg", "2024-01-05T10:00:00", None),
                ("c" * 20, "video", "2025/2025-12/c.mov", "2025-12-03T09:00:00", 2),
                ("d" * 20, "photo", "2025/2025-12/d.jpg", "2025-12-04T09:00:00", 2)]
        for identifier, kind, rel, taken, place in rows:
            conn.execute("""INSERT INTO assets(id, kind, rel, size, mtime, taken, day, date_source, place_id, thumb)
                            VALUES (?,?,?,?,?,?,?,?,?,1)""", (identifier, kind, rel, 1, 1, taken, taken[:10], "exif", place))
        conn.execute("INSERT INTO persons(id, name, confirmed) VALUES (1, 'Person A', 0), (2, '인물 2', 0), (3, '인물 3', 0)")
        faces = [("a" * 20, 1), ("b" * 20, 1), ("b" * 20, 2), ("d" * 20, 3)]
        for number, (identifier, person) in enumerate(faces, 1):
            conn.execute("INSERT INTO faces VALUES (?,?,?,?,?,?)", (f"{identifier}-{number}", identifier, person, "[0,0,1,1]", .9, 80))
        conn.execute("INSERT INTO person_groups(id, name) VALUES (1, '그룹 A')")
        conn.execute("INSERT INTO group_members VALUES (1, 1), (1, 2)")
        conn.execute("INSERT INTO asset_tags VALUES (?, '여행/2025.12.바다', 'folder')", ("c" * 20,))
        conn.execute("INSERT INTO asset_tags VALUES (?, '여행/2025.12.바다/둘째날', 'folder')", ("d" * 20,))


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name) / "archive.sqlite3"
        make(self.path)
        self.lib = archive.Archive(self.path)

    def tearDown(self):
        self.folder.cleanup()

    def ids(self, **query):
        return [item["id"][0] for item in self.lib.timeline({k: [v] for k, v in query.items()})["items"]]

    def test_timeline_filters(self):
        self.assertEqual(self.ids(), ["d", "c", "b", "a"])
        self.assertEqual(self.ids(person="1"), ["b", "a"])
        self.assertEqual(self.ids(group="1"), ["b", "a"])
        self.assertEqual(self.ids(group="1", together="1"), ["b"])
        self.assertEqual(self.ids(tag="여행/2025.12.바다"), ["d", "c"])
        self.assertEqual(self.ids(country="베트남"), ["d", "c"])
        self.assertEqual(self.ids(place="none"), ["b"])
        self.assertEqual(self.ids(kind="video"), ["c"])

    def test_desk_pages_reach_the_end_without_gaps(self):
        for order, expected in (("newest", "dcba"), ("oldest", "abcd")):
            # Equal capture times across a page boundary must not be skipped or repeated.
            with closing(archive.connect(self.path)) as conn, conn:
                conn.execute("UPDATE assets SET taken='2024-01-05T10:00:00', day='2024-01-05' WHERE id LIKE 'c%'")
            seen, after = "", ""
            while after is not None:
                page = self.lib.desk_page({"media": ["all"], "sort": [order], "after": [after]}, 1)
                self.assertEqual(page["total"], 4)
                seen += "".join(i["id"][0] for i in page["items"])
                after = page["next"]
            self.assertEqual(seen, expected)

    def test_desk_filters_and_tags(self):
        desk = lambda **q: "".join(i["id"][0] for i in self.lib.desk_page({k: [v] for k, v in q.items()}, 9)["items"])
        self.assertEqual(desk(media="video"), "c")
        self.assertEqual(desk(media="all", q="person a"), "ba")
        self.assertEqual(desk(media="all", q="바다", year="2025"), "dc")
        self.assertEqual(desk(media="all", q="없는 말"), "")
        self.lib.tag_assets("가족", ["a" * 20, "d" * 20])
        self.assertEqual(desk(tag="가족"), "da")
        self.assertIn("가족", self.lib.desk_filters()[0])
        with self.assertRaises(ValueError):
            self.lib.desk_page({"after": ["x"]}, 9)
        with self.assertRaises(ValueError):
            self.lib.tag_assets("가족", ["f" * 20])

    def test_month_jump_and_labels(self):
        before = self.lib.month_cursor({"month": ["2024-01"]})["before"]
        self.assertEqual(self.ids(before=before), ["b", "a"])
        item = self.lib.timeline({})["items"][-1]
        self.assertEqual(item["place"], "종로1가 · 종로구 · 서울")

    def test_merge_rename_and_group(self):
        self.lib.merge({"into": 1, "ids": [3]})
        self.assertEqual(self.ids(person="1"), ["d", "b", "a"])
        self.lib.edit_person({"id": 1, "name": "Person B", "birth": "2000-01-31"})
        person = next(p for p in self.lib.people()["people"] if p["id"] == 1)
        self.assertEqual((person["name"], person["confirmed"], person["birth"]), ("Person B", 1, "2000-01-31"))
        made = self.lib.edit_group({"name": "그룹 B", "members": [1]})
        self.assertIn({"id": made["id"], "name": "그룹 B", "members": [1]}, self.lib.people()["groups"])
        with self.assertRaises(ValueError):
            self.lib.edit_person({"id": 1, "birth": "작년"})


if __name__ == "__main__":
    unittest.main()


class SourcesTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "archive.sqlite3"
        make(self.path)
        with closing(archive.connect(self.path)) as conn, conn:
            conn.execute("""INSERT INTO meta VALUES ('sources', '{"kids": {"name": "키즈노트", "path": "/kids"}}')""")
            conn.execute("""INSERT INTO assets(id, kind, rel, size, mtime, taken, day, date_source, thumb)
                            VALUES (?, 'photo', '@kids/2021-03/e.jpg', 1, 1, '2021-03-02T10:00:00', '2021-03-02', 'exif', 1)""",
                         ("e" * 20,))
        self.lib = archive.Archive(self.path)

    def test_extra_path_resolves_and_counts_apart(self):
        self.assertEqual(self.lib.locate("@kids/2021-03/e.jpg"), (Path("/kids"), "2021-03/e.jpg"))
        self.assertEqual(self.lib.locate("2024/2024-01/a.jpg"), (Path("/photos"), "2024/2024-01/a.jpg"))
        with self.assertRaises(FileNotFoundError):
            self.lib.locate("@gone/x.jpg")
        counts = {s["name"]: s["count"] for s in self.lib.source_counts()}
        self.assertEqual(counts, {"NAS 사진": 4, "키즈노트": 1})

    def test_desk_filters_by_path(self):
        only = lambda path: [i["id"][0] for i in self.lib.desk_page({"source": [path], "media": ["all"]}, 10)["items"]]
        self.assertEqual(only("/kids"), ["e"])
        self.assertEqual(sorted(only("/photos")), ["a", "b", "c", "d"])


class TripsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "archive.sqlite3"
        make(self.path)
        with closing(archive.connect(self.path)) as conn, conn:
            rows = [(f"h{n:019d}", f"2024/home/{n}.jpg", f"2024-03-{1 + n % 20:02d}T10:00:00", 1) for n in range(40)]
            rows += [(f"t{n:019d}", f"2025/trip/{n}.jpg", f"2025-04-{26 + n % 3:02d}T10:00:00", 2) for n in range(18)]
            rows += [(f"u{n:019d}", f"2025/trip/u{n}.jpg", "2025-04-27T12:00:00", None) for n in range(4)]
            for identifier, rel, taken, place in rows:
                conn.execute("""INSERT INTO assets(id, kind, rel, size, mtime, taken, day, date_source, place_id, thumb)
                                VALUES (?, 'photo', ?, 1, 1, ?, ?, 'exif', ?, 1)""", (identifier, rel, taken, taken[:10], place))
        self.lib = archive.Archive(self.path)

    def test_days_away_from_home_become_one_trip(self):
        trips = self.lib.trips()
        self.assertEqual(trips["home"], "서울 종로구")
        self.assertEqual(len(trips["trips"]), 1)
        trip = trips["trips"][0]
        self.assertEqual((trip["first"], trip["last"], trip["days"]), ("2025-04-26", "2025-04-28", 3))
        self.assertEqual(trip["count"], 18 + 4 + 0)
        self.assertEqual(trip["title"], "2025년 4월 · 베트남 · 다낭")

    def test_date_range_and_people_filters(self):
        found = self.lib.timeline({"from": ["2025-04-26"], "to": ["2025-04-28"]})["items"]
        self.assertEqual(sum(len(day["items"]) if "items" in day else 1 for day in found) > 0, True)
        clause, params = self.lib.filter_clause({"people": ["1,2"]})
        self.assertIn("person_id IN (?,?)", clause)
        with self.assertRaises(ValueError):
            self.lib.filter_clause({"from": ["2025-4-1"]})


class HintsTest(unittest.TestCase):
    def test_confirmed_hints_move_faces_and_leave_the_list(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "archive.sqlite3"
        make(path)
        with closing(archive.connect(path)) as conn, conn:
            conn.execute("""INSERT INTO assets(id, kind, rel, size, mtime, taken, day, date_source, thumb)
                            VALUES (?, 'photo', '@k/1.jpg', 1, 1, '2024-05-01T10:00:00', '2024-05-01', 'exif', 1)""", ("f" * 20,))
            me = conn.execute("INSERT INTO persons(name) VALUES ('최윤슬')").lastrowid
            other = conn.execute("INSERT INTO persons(name) VALUES ('인물 9')").lastrowid
            for n in (1, 2):
                conn.execute("INSERT INTO faces(face, asset_id, person_id, box, score, size) VALUES (?, ?, ?, '[]', 0.9, 80)", ("f" * 20 + f"-{n}", "f" * 20, other))
                conn.execute("INSERT INTO face_hints VALUES (?, ?, ?)", ("f" * 20 + f"-{n}", me, 0.8 - n / 10))
        lib = archive.Archive(path)
        found = lib.hints({"person": [str(me)]})
        self.assertEqual((found["total"], found["faces"][0]["face"]), (2, "f" * 20 + "-1"))
        lib.answer_hints({"person": me, "yes": ["f" * 20 + "-1"], "no": ["f" * 20 + "-2"]})
        self.assertEqual(lib.hints({"person": [str(me)]})["total"], 0)
        self.assertEqual(lib.timeline({"person": [str(me)]})["total"], 1)
        self.assertEqual(next(p for p in lib.people()["people"] if p["id"] == me)["hints"], 0)
