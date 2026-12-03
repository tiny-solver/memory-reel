from pathlib import Path
import tempfile
import unittest

from memory_reel.work import Work

JOB = {"title": "여행 고르기", "request": "이 폴더를 주제로 묶어 줘", "status": "done",
       "steps": [{"name": "보기", "state": "done", "note": "3장"}],
       "groups": [{"title": "바다", "note": "", "items": [{"id": "a" * 20, "why": "선명함"}]}], "video": "b" * 24}


class WorkTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.work = Work(Path(self.temp.name) / "work")

    def tearDown(self):
        self.temp.cleanup()

    def test_put_then_show(self):
        self.assertEqual(self.work.list(), {"jobs": []})
        self.work.put("trip", JOB)
        self.assertEqual(self.work.get("trip")["groups"], JOB["groups"])
        self.assertEqual([(j["name"], j["photos"], j["cover"]) for j in self.work.list()["jobs"]], [("trip", 1, "a" * 20)])
        self.work.put("trip", {**JOB, "title": "다시"})
        self.assertEqual(self.work.list()["jobs"][0]["title"], "다시")

    def test_refuses_bad_jobs(self):
        for name, job in (("../x", JOB), ("x", {}), ("x", {**JOB, "video": "../../etc"}),
                          ("x", {**JOB, "groups": [{"title": "a", "items": [{"id": "../a"}]}]}),
                          ("x", {**JOB, "steps": [{"name": "a", "state": "?"}]}), ("x", {**JOB, "status": "?"})):
            with self.assertRaises(ValueError):
                self.work.put(name, job)
        with self.assertRaises(ValueError):
            self.work.get("../catalog")
        with self.assertRaises(FileNotFoundError):
            self.work.get("none")
