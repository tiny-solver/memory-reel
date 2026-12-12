"""Collect photos to remove, take them out of the index, and put them back.

Nothing here touches an original: the mover process (mover.py) moves, restores and deletes files.
State lives in its own database keyed by content ID, so rebuilding the archive index keeps it.
"""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import sqlite3
import threading

from . import archive
from .mover import WAIT_DAYS, Refused

SCHEMA = """
CREATE TABLE IF NOT EXISTS marks (asset_id TEXT PRIMARY KEY, marked TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS removed (
    asset_id TEXT PRIMARY KEY, state TEXT NOT NULL CHECK(state IN ('moving','trash','purged')),
    removed TEXT NOT NULL, rel TEXT NOT NULL, kind TEXT NOT NULL, size INTEGER NOT NULL,
    saved TEXT NOT NULL
);
"""
MAX_ITEMS = 200


def now():
    return datetime.now(timezone.utc)


class Trash:
    def __init__(self, lib, db, files, mover=None, catalogs=()):
        self.lib, self.db, self.files = lib, db, files
        self.mover = mover
        self.catalogs = catalogs
        self.lock = threading.Lock()

    def open(self):
        conn = sqlite3.connect(self.db, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA)
        return closing(conn)

    def writable(self):
        try:
            return bool(self.mover and self.mover.call({"op": "status"})["ready"])
        except (OSError, ValueError):
            return False

    def ids(self, data):
        ids = data.get("ids")
        if (not isinstance(ids, list) or not 1 <= len(ids) <= MAX_ITEMS
                or not all(isinstance(i, str) and archive.ASSET_ID.fullmatch(i) for i in ids)):
            raise ValueError(f"자료를 1개 이상 {MAX_ITEMS}개 이하로 골라 주세요.")
        return list(dict.fromkeys(ids))

    def marked(self):
        with self.open() as conn:
            return [r[0] for r in conn.execute("SELECT asset_id FROM marks")]

    def summary(self):
        marked = self.marked()
        with self.lib.open() as conn:
            count = lambda where, args=(): conn.execute(f"SELECT count(*) FROM assets a WHERE {where}", args).fetchone()[0]
            listed = json.dumps(marked)
            result = {"capture": count(archive.CAPTURE), "noface": count(archive.NOFACE),
                      "marked": count("a.id IN (SELECT value FROM json_each(?))", (listed,)),
                      "markedIds": marked, "writable": self.writable()}
        with self.open() as conn:
            rows = conn.execute("SELECT * FROM removed WHERE state<>'purged' ORDER BY removed DESC").fetchall()
        result["trash"] = [{"id": r["asset_id"], "kind": r["kind"], "name": archive.nfc(r["rel"].rsplit("/", 1)[-1]),
                            "rel": archive.nfc(r["rel"]), "size": r["size"], "removed": r["removed"],
                            "purgeFrom": (datetime.fromisoformat(r["removed"]) + timedelta(days=WAIT_DAYS)).isoformat()} for r in rows]
        return result

    def mark(self, data):
        ids = self.ids(data)
        with self.open() as conn, conn:
            if data.get("marked", True):
                for identifier in ids:
                    if self.lib.asset_row(identifier)["rel"].startswith(archive.SOURCE_MARK):
                        raise ValueError("NAS 사진 폴더 밖에서 읽어 온 사진은 여기서 지울 수 없어요. 원래 폴더에서 지워 주세요.")
                conn.executemany("INSERT OR IGNORE INTO marks VALUES (?, ?)", [(i, now().isoformat()) for i in ids])
            else:
                conn.executemany("DELETE FROM marks WHERE asset_id=?", [(i,) for i in ids])
        return {"ok": True}

    def each(self, data, action):
        ids = self.ids(data)
        if not self.writable():
            raise ValueError("사진을 옮기는 서비스가 켜져 있지 않습니다.")
        done, errors = [], []
        with self.lock:
            for identifier in ids:
                try:
                    action(identifier)
                    done.append(identifier)
                except (OSError, ValueError, sqlite3.Error) as error:
                    errors.append({"id": identifier, "error": str(error)})
        return {"done": done, "errors": errors}

    def remove(self, data):
        return self.each(data, self.remove_one)

    def restore(self, data):
        return self.each(data, self.restore_one)

    def purge(self, data):
        return self.each(data, self.purge_one)

    def remove_one(self, identifier):
        with self.open() as conn:
            if not conn.execute("SELECT 1 FROM marks WHERE asset_id=?", (identifier,)).fetchone():
                raise ValueError("지울 사진에 담은 것만 옮길 수 있습니다.")
            if conn.execute("SELECT 1 FROM removed WHERE asset_id=? AND state<>'purged'", (identifier,)).fetchone():
                raise ValueError("휴지통으로 옮기다 멈춘 자료입니다. 휴지통에서 먼저 되돌려 주세요.")
        row = self.lib.asset_row(identifier)
        saved = {"asset": dict(row)}
        with self.lib.open() as conn:
            for table in ("faces", "asset_tags"):
                saved[table] = [dict(r) for r in conn.execute(f"SELECT * FROM {table} WHERE asset_id=?", (identifier,))]
        with self.open() as conn, conn:
            conn.execute("INSERT OR REPLACE INTO removed VALUES (?,?,?,?,?,?,?)",
                         (identifier, "moving", now().isoformat(), row["rel"], row["kind"], row["size"], json.dumps(saved)))
        try:
            self.mover.call({"op": "move", "key": identifier, "rel": row["rel"], "size": row["size"]})
        except Refused:
            with self.open() as conn, conn:
                conn.execute("DELETE FROM removed WHERE asset_id=?", (identifier,))
            raise
        self.unindex(identifier, row["rel"])
        with self.open() as conn, conn:
            conn.execute("UPDATE removed SET state='trash' WHERE asset_id=?", (identifier,))
            conn.execute("DELETE FROM marks WHERE asset_id=?", (identifier,))

    def unindex(self, identifier, rel):
        with self.lib.open() as conn, conn:
            people = [r[0] for r in conn.execute(
                "SELECT id FROM persons WHERE cover IN (SELECT face FROM faces WHERE asset_id=?)", (identifier,))]
            conn.execute("DELETE FROM assets WHERE id=?", (identifier,))
            for person in people:
                conn.execute("""UPDATE persons SET cover=(SELECT face FROM faces WHERE person_id=?
                                ORDER BY score DESC LIMIT 1) WHERE id=?""", (person, person))
        for db, tables in self.catalogs:
            if not db.is_file():
                continue
            with closing(sqlite3.connect(db, timeout=10)) as conn, conn:
                conn.execute("PRAGMA foreign_keys=ON")
                have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                for table in tables:
                    if table in have:
                        conn.execute(f"DELETE FROM {table} WHERE root=? AND rel=?", (self.lib.root(), rel))

    def entry(self, identifier):
        with self.open() as conn:
            row = conn.execute("SELECT * FROM removed WHERE asset_id=? AND state<>'purged'", (identifier,)).fetchone()
        if row is None:
            raise ValueError("휴지통에 없는 자료입니다.")
        return row

    def restore_one(self, identifier):
        row = self.entry(identifier)
        self.mover.call({"op": "restore", "key": identifier})
        saved = json.loads(row["saved"])
        with self.lib.open() as conn, conn:
            if saved["asset"]["place_id"] is not None and not conn.execute(
                    "SELECT 1 FROM places WHERE id=?", (saved["asset"]["place_id"],)).fetchone():
                saved["asset"]["place_id"] = None
            known = {r[0] for r in conn.execute("SELECT id FROM persons")}
            for item in saved["faces"]:
                if item["person_id"] not in known:
                    item["person_id"] = None
            for table, rows in (("assets", [saved["asset"]]), ("faces", saved["faces"]), ("asset_tags", saved["asset_tags"])):
                for item in rows:
                    conn.execute(f"INSERT OR IGNORE INTO {table}({','.join(item)}) VALUES ({','.join('?' * len(item))})",
                                 tuple(item.values()))
        with self.open() as conn, conn:
            conn.execute("DELETE FROM removed WHERE asset_id=?", (identifier,))

    def purge_one(self, identifier):
        self.entry(identifier)
        self.mover.call({"op": "purge", "key": identifier})
        for folder in ("thumbs", "previews"):
            (self.files / folder / identifier[:2] / f"{identifier}.jpg").unlink(missing_ok=True)
        for cached in (self.files / "faces" / identifier[:2]).glob(f"{identifier}-*.jpg"):
            cached.unlink(missing_ok=True)
        with self.open() as conn, conn:  # the row stays so that a rebuilt index does not bring it back
            conn.execute("UPDATE removed SET state='purged', saved='{}' WHERE asset_id=?", (identifier,))


CATALOG_TABLES = ("photos", "videos")
PEOPLE_TABLES = ("person_photos",)
