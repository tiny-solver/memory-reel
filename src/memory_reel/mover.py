"""The only process that may change the photo folder: it moves one photo to the quarantine, puts it back,
or deletes one that has waited in the quarantine for a week.

It listens on a Unix socket, so nothing on the network reaches it. The studio keeps a read-only view of the
photos and asks this process. State lives in the quarantine, which the studio cannot write.
"""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import errno
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import socket
from socketserver import StreamRequestHandler, ThreadingMixIn, UnixStreamServer
import sqlite3
import sys
import threading

from .tidy import PHOTOS, SIDECARS, VIDEOS

WAIT_DAYS = 7
DAILY_LIMIT = 1000
LINE = 16 * 1024
KEY = re.compile(r"[a-f0-9]{20}")
SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    key TEXT PRIMARY KEY, state TEXT NOT NULL CHECK(state IN ('moving','trash','restored','purged')),
    moved TEXT NOT NULL, moves TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS moves_log (moved TEXT NOT NULL);
"""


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
    siblings = [p for p in path.parent.iterdir() if p != path]
    mains = [p for p in siblings if p.stem.casefold() == path.stem.casefold() and p.suffix.lower() not in SIDECARS]
    found = []
    for other in siblings:
        if other.suffix.lower() not in SIDECARS or other.is_symlink() or not other.is_file():
            continue
        name = other.name.casefold()
        if name.startswith(path.name.casefold() + ".") or (not mains and other.stem.casefold() == path.stem.casefold()):
            found.append(other)
    return found


class Unfinished(OSError):
    """Some files moved and could not be put back, so the item stays in the trash as unfinished."""


class Mover:
    def __init__(self, root, quarantine):
        self.root, self.quarantine = Path(root).resolve(strict=True), Path(quarantine).resolve(strict=True)
        if self.quarantine.is_relative_to(self.root) or self.root.is_relative_to(self.quarantine):
            raise ValueError("Put the quarantine folder outside the library.")
        self.lock = threading.Lock()
        with self.open():
            pass

    def open(self):
        conn = sqlite3.connect(self.quarantine / ".mover.sqlite3", timeout=10)
        conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA)
        return closing(conn)

    def call(self, data):
        ops = {"status": self.status, "move": self.move, "restore": self.restore, "purge": self.purge}
        op = data.get("op") if isinstance(data, dict) else None
        if op not in ops:
            raise ValueError("알 수 없는 요청입니다.")
        if op == "status":
            return self.status()
        key = data.get("key")
        if not isinstance(key, str) or not KEY.fullmatch(key):
            raise ValueError("자료 번호가 올바르지 않습니다.")
        with self.lock:
            return self.move(key, data.get("rel"), data.get("size")) if op == "move" else ops[op](key)

    def status(self):
        return {"ready": os.access(self.root, os.W_OK) and os.access(self.quarantine, os.W_OK), "waitDays": WAIT_DAYS}

    def original(self, rel, size):
        if not isinstance(rel, str) or type(size) is not int:
            raise ValueError("요청을 읽지 못했습니다.")
        parts = PurePosixPath(rel).parts
        if not parts or rel.startswith("/") or any(p == ".." or p.startswith((".", "@", "#")) for p in parts):
            raise ValueError("옮길 수 없는 경로입니다.")
        path = self.root.joinpath(*parts)
        if path.resolve(strict=True) != path or not path.is_file() or path.suffix.lower() not in PHOTOS | VIDEOS:
            raise ValueError("사진 폴더 안의 사진이나 동영상만 옮깁니다.")
        if path.stat().st_size != size:
            raise ValueError("색인한 뒤 원본이 바뀌어 옮기지 않았습니다.")
        return path

    def item(self, conn, key):
        return conn.execute("SELECT * FROM items WHERE key=?", (key,)).fetchone()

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

    def move(self, key, rel, size):
        with self.open() as conn:
            known = self.item(conn, key)
            if known and known["state"] in ("moving", "trash"):
                raise ValueError("이미 휴지통에 있는 자료입니다. 먼저 되돌려 주세요.")
            since = (now() - timedelta(days=1)).isoformat()
            if conn.execute("SELECT count(*) FROM moves_log WHERE moved>?", (since,)).fetchone()[0] >= DAILY_LIMIT:
                raise ValueError(f"하루에 {DAILY_LIMIT:,}개까지 옮길 수 있습니다. 내일 다시 해 주세요.")
        path = self.original(rel, size)
        box = self.quarantine / f"정리-{datetime.now():%Y-%m-%d}"
        base = box / "Photos"
        if (base / path.relative_to(self.root)).exists():
            base = box / f"Photos-{now():%H%M%S%f}"
        moves = [(str(p), str(base / p.relative_to(self.root))) for p in [path, *sidecars(path)]]
        box.mkdir(parents=True, exist_ok=True)
        moment = now().isoformat()
        with self.open() as conn, conn:
            conn.execute("INSERT OR REPLACE INTO items VALUES (?, 'moving', ?, ?)", (key, moment, json.dumps(moves)))
            conn.execute("INSERT INTO moves_log VALUES (?)", (moment,))
        # Written before the move, so undo also covers an interrupted one (manifest-undo).
        with (box / f"manifest-{now():%Y%m%dT%H%M%S%f}.jsonl").open("a", encoding="utf-8") as out:
            for source, target in moves:
                out.write(json.dumps({"from": source, "to": target, "reason": "owner-trash"}, ensure_ascii=False) + "\n")
            out.flush()
            os.fsync(out.fileno())
        try:
            self.shift(moves)
        except OSError as error:
            if any(Path(target).exists() for _, target in moves):
                raise Unfinished("옮기다 멈췄습니다. 휴지통에서 되돌려 주세요.") from error
            self.mark(key, "restored")
            raise
        self.mark(key, "trash")
        return {"files": len(moves)}

    def mark(self, key, state):
        with self.open() as conn, conn:
            conn.execute("UPDATE items SET state=? WHERE key=?", (state, key))

    def restore(self, key):
        with self.open() as conn:
            row = self.item(conn, key)
        if row is None or row["state"] == "restored":
            return {"files": 0}
        if row["state"] == "purged":
            raise ValueError("영구 삭제한 자료라 되돌릴 수 없습니다.")
        moves = json.loads(row["moves"])
        if not any(Path(p).exists() for p in moves[0]):
            raise FileNotFoundError("휴지통에서 원본 파일을 찾을 수 없습니다.")
        # A move that stopped half way left some files in the library.
        back = [(target, source) for source, target in moves if Path(target).exists() and not Path(source).exists()]
        if row["state"] == "trash" and len(back) < sum(Path(t).exists() for _, t in moves):
            raise FileExistsError("원래 자리에 같은 이름의 파일이 있어 되돌리지 않았습니다.")
        self.shift(back)
        self.mark(key, "restored")
        return {"files": len(back)}

    def purge(self, key):
        with self.open() as conn:
            row = self.item(conn, key)
        if row and row["state"] == "purged":
            return {"files": 0}
        if row is None or row["state"] != "trash":
            raise ValueError("휴지통에 없거나 옮기다 멈춘 자료입니다. 멈춘 자료는 먼저 되돌려 주세요.")
        if now() - datetime.fromisoformat(row["moved"]) < timedelta(days=WAIT_DAYS):
            raise ValueError(f"휴지통에 넣은 지 {WAIT_DAYS}일이 지나야 영구 삭제할 수 있습니다.")
        targets = [Path(target) for _, target in json.loads(row["moves"])]
        if any(not t.resolve().is_relative_to(self.quarantine) for t in targets):
            raise ValueError("휴지통 밖의 파일은 지우지 않습니다.")
        for target in targets:
            target.unlink(missing_ok=True)
        self.mark(key, "purged")
        return {"files": len(targets)}


class Refused(ValueError):
    """The mover answered and changed nothing."""


class Client:
    def __init__(self, path):
        self.path = str(path)

    def call(self, data):
        with closing(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)) as link:
            link.settimeout(5 if data.get("op") == "status" else 600)
            link.connect(self.path)
            link.sendall(json.dumps(data).encode() + b"\n")
            with link.makefile("rb") as stream:
                line = stream.readline(LINE)
        if not line.endswith(b"\n"):
            raise OSError("옮기기 서비스의 답을 받지 못했습니다. 휴지통을 확인해 주세요.")
        answer = json.loads(line)
        if "error" in answer:
            raise (Unfinished if answer.get("unfinished") else Refused)(answer["error"])
        return answer


class Handler(StreamRequestHandler):
    timeout = 30

    def handle(self):
        try:
            answer = self.server.mover.call(json.loads(self.rfile.readline(LINE)))
        except (OSError, ValueError, sqlite3.Error) as error:
            answer = {"error": str(error), "unfinished": isinstance(error, Unfinished)}
        try:
            self.wfile.write(json.dumps(answer, ensure_ascii=False).encode() + b"\n")
        except OSError:
            pass


class Server(ThreadingMixIn, UnixStreamServer):
    daemon_threads = True

    def __init__(self, path, mover):
        Path(path).unlink(missing_ok=True)
        self.mover = mover
        super().__init__(str(path), Handler)
        os.chmod(path, 0o600)


def main():
    if sys.argv[1:] == ["--check"]:
        sys.exit(not Client(os.environ["MEMORY_REEL_MOVER"]).call({"op": "status"})["ready"])
    os.umask(0o077)
    with Server(os.environ["MEMORY_REEL_MOVER"], Mover(os.environ["PHOTO_ROOT"], os.environ["QUARANTINE"])) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
