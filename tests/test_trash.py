from contextlib import closing
import errno
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest import mock

from memory_reel import archive, mover, trash
from test_archive import make

A = "a" * 20


class Direct:
    """The mover without the socket, answering errors the way the client does."""

    def __init__(self, inner):
        self.inner = inner

    def call(self, data):
        try:
            return self.inner.call(data)
        except mover.Unfinished:
            raise
        except (OSError, ValueError) as error:
            raise mover.Refused(str(error)) from error


class TrashTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        base = Path(self.folder.name).resolve()
        self.root, self.bin, self.files = base / "Photos", base / "bin", base / "archive"
        self.bin.mkdir()
        db = base / "archive.sqlite3"
        make(db)
        with closing(archive.connect(db)) as conn, conn:
            conn.execute("UPDATE meta SET value=? WHERE key='root'", (str(self.root),))
            conn.execute("UPDATE persons SET cover=? WHERE id=1", (A + "-1",))
            for (rel,) in conn.execute("SELECT rel FROM assets").fetchall():
                (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
                (self.root / rel).write_bytes(b"x")
        self.photo = self.root / "2024/2024-01/a.jpg"
        (self.photo.parent / "a.jpg.json").write_text("{}")
        (self.photo.parent / "a.mov").write_bytes(b"another camera")
        self.old = base / "catalog.sqlite3"
        with closing(sqlite3.connect(self.old)) as conn, conn:
            conn.execute("CREATE TABLE photos(root TEXT, rel TEXT)")
            conn.execute("INSERT INTO photos VALUES (?, '2024/2024-01/a.jpg')", (str(self.root),))
        self.mover = mover.Mover(self.root, self.bin)
        self.lib = archive.Archive(db)
        self.trash = trash.Trash(self.lib, base / "trash.sqlite3", self.files, Direct(self.mover),
                                 ((self.old, trash.CATALOG_TABLES),))
        self.lib.marked = self.trash.marked

    def tearDown(self):
        self.folder.cleanup()

    def binned(self):
        return sorted(p.name for p in self.bin.rglob("*") if p.is_file() and not p.name.startswith(("manifest", ".mover")))

    def age(self, days):
        with self.mover.open() as conn, conn:
            conn.execute("UPDATE items SET moved=?", ((mover.now() - mover.timedelta(days=days)).isoformat(),))

    def remove(self):
        self.trash.mark({"ids": [A]})
        self.assertEqual(self.trash.remove({"ids": [A]}), {"done": [A], "errors": []})

    def test_marked_view(self):
        self.trash.mark({"ids": [A]})
        self.assertEqual([i["id"] for i in self.lib.timeline({"trash": ["marked"]})["items"]], [A])
        self.trash.mark({"ids": [A], "marked": False})
        self.assertEqual(self.lib.timeline({"trash": ["marked"]})["items"], [])

    def test_remove_then_restore(self):
        before = self.lib.asset(A)
        self.remove()
        self.assertFalse(self.photo.exists())
        self.assertEqual(self.binned(), ["a.jpg", "a.jpg.json"])
        self.assertTrue((self.photo.parent / "a.mov").exists())  # same name, not this photo's
        with self.assertRaises(FileNotFoundError):
            self.lib.asset_row(A)
        self.assertEqual(self.lib.people()["people"][0]["cover"], "b" * 20 + "-2")
        with closing(sqlite3.connect(self.old)) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM photos").fetchone()[0], 0)
        self.assertEqual(self.trash.restore({"ids": [A]})["errors"], [])
        self.assertTrue(self.photo.exists())
        self.assertEqual(self.lib.asset(A), before)

    def test_purge_is_permanent_and_remembered(self):
        (self.files / "thumbs/aa").mkdir(parents=True)
        (self.files / f"thumbs/aa/{A}.jpg").write_bytes(b"t")
        self.remove()
        self.assertIn("7일", self.trash.purge({"ids": [A]})["errors"][0]["error"])
        self.assertEqual(self.binned(), ["a.jpg", "a.jpg.json"])
        self.age(8)
        self.assertEqual(self.trash.purge({"ids": [A]})["done"], [A])
        self.assertEqual(self.binned(), [])
        self.assertFalse((self.files / f"thumbs/aa/{A}.jpg").exists())
        self.assertEqual(self.trash.summary()["trash"], [])
        with self.trash.open() as conn:
            self.assertEqual(conn.execute("SELECT state FROM removed").fetchone()[0], "purged")

    def test_refuses_unmarked_changed_and_unremoved(self):
        self.assertEqual(len(self.trash.remove({"ids": [A]})["errors"]), 1)
        self.assertEqual(len(self.trash.purge({"ids": [A]})["errors"]), 1)
        self.trash.mark({"ids": [A]})
        self.photo.write_bytes(b"changed")
        self.assertEqual(len(self.trash.remove({"ids": [A]})["errors"]), 1)
        self.assertTrue(self.photo.exists())

    def test_read_only_library(self):
        self.trash.mover = None
        self.trash.mark({"ids": [A]})
        with self.assertRaises(ValueError):
            self.trash.remove({"ids": [A]})
        self.assertTrue(self.photo.exists())

    def test_separate_mounts_copy_then_unlink(self):
        real = os.rename

        def rename(source, target):
            if not str(source).endswith(".partial"):
                raise OSError(errno.EXDEV, "cross-device")
            real(source, target)
        with mock.patch("memory_reel.mover.os.rename", rename):
            self.remove()
        self.assertEqual(self.binned(), ["a.jpg", "a.jpg.json"])
        self.assertFalse(self.photo.exists())

    def test_failed_move_changes_nothing(self):
        real, calls = mover.move, []

        def move(source, target):
            calls.append(source)
            if len(calls) == 2:
                raise OSError("disk full")
            real(source, target)
        self.trash.mark({"ids": [A]})
        with mock.patch("memory_reel.mover.move", move):
            self.assertEqual(len(self.trash.remove({"ids": [A]})["errors"]), 1)
        self.assertTrue(self.photo.exists())
        self.assertEqual(self.lib.asset_row(A)["id"], A)
        self.assertEqual(self.trash.summary()["trash"], [])

    def test_half_finished_move_can_be_restored(self):
        real, calls = mover.move, []

        def move(source, target):
            calls.append(source)
            if len(calls) > 1:
                raise OSError("disk error")
            real(source, target)
        self.trash.mark({"ids": [A]})
        with mock.patch("memory_reel.mover.move", move):
            self.assertEqual(len(self.trash.remove({"ids": [A]})["errors"]), 1)
        self.assertEqual(len(self.trash.summary()["trash"]), 1)
        self.assertEqual(self.trash.restore({"ids": [A]})["errors"], [])
        self.assertEqual(self.binned(), [])
        self.assertTrue(self.photo.exists())

    def test_manifest_lists_every_file(self):
        self.remove()
        lines = [json.loads(l) for m in self.bin.rglob("manifest-*.jsonl") for l in m.read_text().splitlines()]
        self.assertEqual({Path(l["from"]).name for l in lines}, {"a.jpg", "a.jpg.json"})

    def test_mover_refuses_anything_but_library_media(self):
        (self.root / "note.txt").write_bytes(b"x")
        (self.root / "link.jpg").symlink_to(self.photo)
        (self.root.parent / "out.jpg").write_bytes(b"x")
        (self.root / "@eaDir").mkdir()
        (self.root / "@eaDir/a.jpg").write_bytes(b"x")
        for rel in ("note.txt", "link.jpg", "../out.jpg", str(self.photo), "@eaDir/a.jpg", "", None, "2024"):
            with self.assertRaises((ValueError, OSError), msg=rel):
                self.mover.call({"op": "move", "key": A, "rel": rel, "size": 1})
        for bad in ({"op": "delete", "key": A}, {"op": "purge", "key": "../x"}, []):
            with self.assertRaises(ValueError):
                self.mover.call(bad)
        self.assertEqual(self.binned(), [])

    def test_daily_limit(self):
        with mock.patch("memory_reel.mover.DAILY_LIMIT", 0):
            self.trash.mark({"ids": [A]})
            self.assertEqual(len(self.trash.remove({"ids": [A]})["errors"]), 1)
        self.assertTrue(self.photo.exists())

    def test_restore_keeps_a_new_file_with_the_same_name(self):
        self.remove()
        self.photo.write_bytes(b"new")
        self.assertEqual(len(self.trash.restore({"ids": [A]})["errors"]), 1)
        self.assertEqual(self.photo.read_bytes(), b"new")
        self.assertEqual(self.binned(), ["a.jpg", "a.jpg.json"])

    def test_lost_answer_can_be_restored(self):
        real = self.mover.call

        def lost(data):
            real(data)
            if data["op"] == "move":
                raise OSError("no answer")
            return real({"op": "status"})
        self.trash.mark({"ids": [A]})
        with mock.patch.object(self.trash.mover, "call", lost):
            self.assertEqual(len(self.trash.remove({"ids": [A]})["errors"]), 1)
        self.assertEqual(len(self.trash.summary()["trash"]), 1)
        self.assertEqual(self.trash.restore({"ids": [A]})["errors"], [])
        self.assertTrue(self.photo.exists())

    def test_over_the_socket(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as short:
            path = Path(short) / "s"
            with mover.Server(path, self.mover) as server:
                threading.Thread(target=server.serve_forever, daemon=True).start()
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.trash.mover = mover.Client(path)
                self.trash.mark({"ids": [A]})
                self.photo.write_bytes(b"changed")
                self.assertIn("바뀌어", self.trash.remove({"ids": [A]})["errors"][0]["error"])
                self.assertEqual(self.trash.summary()["trash"], [])
                self.photo.write_bytes(b"x")
                self.assertEqual(self.trash.remove({"ids": [A]})["done"], [A])
                self.assertEqual(self.trash.restore({"ids": [A]})["done"], [A])
                server.shutdown()
        self.assertTrue(self.photo.exists())
