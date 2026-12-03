"""Collect photos to remove, take them out of the library, and put them back or delete them for good.

Nothing here deletes on its own: `remove` moves originals to the quarantine (docs/photo-rules.md#never-delete)
and `purge`, which the owner starts for chosen items, is the only place that deletes a file.
State lives in its own database keyed by content ID, so rebuilding the archive index keeps it.
"""

from contextlib import closing
from datetime import datetime, timezone
import errno
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sqlite3
import threading

from . import archive

SCHEMA = """
CREATE TABLE IF NOT EXISTS marks (asset_id TEXT PRIMARY KEY, marked TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS removed (
    asset_id TEXT PRIMARY KEY, state TEXT NOT NULL CHECK(state IN ('moving','trash','purged')),
    removed TEXT NOT NULL, rel TEXT NOT NULL, kind TEXT NOT NULL, size INTEGER NOT NULL,
    moves TEXT NOT NULL, saved TEXT NOT NULL
);
"""
MAX_ITEMS = 200
SIDECARS = (".json", ".aae", ".xmp")


def now():
    return datetime.now(timezone.utc)


def digest(path):
    value = sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(4 << 20), b""):
            value.update(block)
    return value.digest()


def move(source, target):
    """Rename, or copy, check and unlink when the two folders are separate mounts."""
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError(f"같은 이름의 파일이 이미 있습니다: {target.name}")
    try:
        os.rename(source, target)
        return
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise
    partial = target.with_name(target.name + ".partial")
    try:
        shutil.copy2(source, partial)
        with partial.open("rb+") as handle:
            os.fsync(handle.fileno())
        if digest(source) != digest(partial):
            raise OSError("복사한 파일이 원본과 다릅니다.")
        os.rename(partial, target)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    try:
        source.unlink()
    except OSError:
        target.unlink(missing_ok=True)  # the original stays, so drop the copy
        raise


def sidecars(path):
    """Files that belong to this one photo or video (sidecars-follow). A same-name photo or video is never taken:
    camera numbers such as IMG_0411 repeat across devices."""
    mains = [p for p in path.parent.iterdir() if p != path and p.stem.casefold() == path.stem.casefold()
             and p.suffix.lower() not in SIDECARS]
    found = []
    for other in path.parent.iterdir():
        if other.suffix.lower() not in SIDECARS or not other.is_file() or other.is_symlink():
            continue
        name = other.name.casefold()
        if name.startswith(path.name.casefold() + ".") or (not mains and other.stem.casefold() == path.stem.casefold()):
            found.append(other)
    return found


class Trash:
    def __init__(self, lib, db, files, quarantine=None, catalogs=()):
        self.lib, self.db, self.files = lib, db, files
        self.quarantine = Path(quarantine) if quarantine else None
        self.catalogs = catalogs
        self.lock = threading.Lock()

    def open(self):
        conn = sqlite3.connect(self.db, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA)
        return closing(conn)

    def root(self):
        return Path(self.lib.root() or "/").resolve()

    def writable(self):
        return bool(self.quarantine and self.quarantine.is_dir() and os.access(self.quarantine, os.W_OK)
                    and os.access(self.root(), os.W_OK))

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
                            "rel": archive.nfc(r["rel"]), "size": r["size"], "removed": r["removed"]} for r in rows]
        return result

    def mark(self, data):
        ids = self.ids(data)
        with self.open() as conn, conn:
            if data.get("marked", True):
                for identifier in ids:
                    self.lib.asset_row(identifier)
                conn.executemany("INSERT OR IGNORE INTO marks VALUES (?, ?)", [(i, now().isoformat()) for i in ids])
            else:
                conn.executemany("DELETE FROM marks WHERE asset_id=?", [(i,) for i in ids])
        return {"ok": True}

    def each(self, data, action):
        ids = self.ids(data)
        if not self.writable():
            raise ValueError("사진 폴더가 읽기 전용이라 원본을 옮길 수 없습니다.")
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

    def log(self, box, moves, reason):
        with (box / f"manifest-{now():%Y%m%dT%H%M%S%f}.jsonl").open("a", encoding="utf-8") as out:
            for source, target in moves:
                out.write(json.dumps({"from": source, "to": target, "reason": reason}, ensure_ascii=False) + "\n")
            out.flush()
            os.fsync(out.fileno())

    def shift(self, moves):
        """Move every pair, or none of them."""
        done = []
        try:
            for source, target in moves:
                move(Path(source), Path(target))
                done.append((source, target))
        except OSError:
            for source, target in reversed(done):
                move(Path(target), Path(source))
            raise

    def remove_one(self, identifier):
        with self.open() as conn:
            if not conn.execute("SELECT 1 FROM marks WHERE asset_id=?", (identifier,)).fetchone():
                raise ValueError("지울 사진에 담은 것만 옮길 수 있습니다.")
        row = self.lib.asset_row(identifier)
        root = self.root()
        path = (root / row["rel"]).resolve(strict=True)
        if not path.is_relative_to(root) or not path.is_file():
            raise FileNotFoundError("원본 파일을 찾을 수 없습니다.")
        if path.stat().st_size != row["size"]:
            raise ValueError("색인한 뒤 원본이 바뀌어 옮기지 않았습니다.")
        box = self.quarantine / f"정리-{datetime.now():%Y-%m-%d}"
        base = box / "Photos"
        if (base / row["rel"]).exists():
            base = box / f"Photos-{now():%H%M%S%f}"
        moves = [(str(p), str(base / p.relative_to(root))) for p in [path, *sidecars(path)]]
        saved = {"asset": dict(row)}
        with self.lib.open() as conn:
            for table in ("faces", "asset_tags"):
                saved[table] = [dict(r) for r in conn.execute(f"SELECT * FROM {table} WHERE asset_id=?", (identifier,))]
        box.mkdir(parents=True, exist_ok=True)
        with self.open() as conn, conn:
            conn.execute("INSERT OR REPLACE INTO removed VALUES (?,?,?,?,?,?,?,?)",
                         (identifier, "moving", now().isoformat(), row["rel"], row["kind"], row["size"],
                          json.dumps(moves), json.dumps(saved)))
        self.log(box, moves, "owner-trash")  # written first, so undo also covers an interrupted move
        try:
            self.shift(moves)
        except OSError:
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
                        conn.execute(f"DELETE FROM {table} WHERE root=? AND rel=?", (str(self.root()), rel))

    def entry(self, identifier):
        with self.open() as conn:
            row = conn.execute("SELECT * FROM removed WHERE asset_id=? AND state<>'purged'", (identifier,)).fetchone()
        if row is None:
            raise ValueError("휴지통에 없는 자료입니다.")
        return row, json.loads(row["moves"])

    def restore_one(self, identifier):
        row, moves = self.entry(identifier)
        # A move interrupted by a crash may have left some files in the library.
        back = [(target, source) for source, target in moves if Path(target).exists()]
        if not Path(moves[0][0]).exists() and not Path(moves[0][1]).exists():
            raise FileNotFoundError("휴지통에서 원본 파일을 찾을 수 없습니다.")
        self.shift(back)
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
        row, moves = self.entry(identifier)
        if row["state"] != "trash":
            raise ValueError("휴지통으로 옮기다 멈춘 자료입니다. 먼저 '되돌리기'를 눌러 사진 폴더로 돌려놓으세요.")
        home = self.quarantine.resolve()
        targets = [Path(target) for _, target in moves]
        if any(not t.resolve().is_relative_to(home) for t in targets):
            raise ValueError("휴지통 밖의 파일은 지우지 않습니다.")
        for target in targets:
            target.unlink(missing_ok=True)
        for folder in ("thumbs", "previews"):
            (self.files / folder / identifier[:2] / f"{identifier}.jpg").unlink(missing_ok=True)
        for cached in (self.files / "faces" / identifier[:2]).glob(f"{identifier}-*.jpg"):
            cached.unlink(missing_ok=True)
        with self.open() as conn, conn:  # the row stays so that a rebuilt index does not bring it back
            conn.execute("UPDATE removed SET state='purged', moves='[]', saved='{}' WHERE asset_id=?", (identifier,))


CATALOG_TABLES = ("photos", "videos")
PEOPLE_TABLES = ("person_photos",)
