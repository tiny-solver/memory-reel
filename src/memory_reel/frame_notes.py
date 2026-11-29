"""Store the places and stories entered for a local frame playlist."""

from contextlib import closing
from hashlib import sha256
import os
from pathlib import Path
import sqlite3

EMPTY_NOTE = {"place": "", "story": "", "version": 0}


def default_path(folder):
    album = str(folder.expanduser().resolve()) if folder else "sample album"
    data = Path(os.getenv("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return data / "memory-reel" / "frame-notes" / (sha256(album.encode()).hexdigest() + ".sqlite3")


def scene_key(path):
    meta = path.stat()
    identity = f"{path}\0{meta.st_size}\0{meta.st_mtime_ns}"
    return sha256(identity.encode()).hexdigest()


def read_note(row):
    return dict(zip(("place", "story", "version"), row)) if row else EMPTY_NOTE.copy()


class SceneNotes:
    def __init__(self, path):
        self.path = path.expanduser()
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.touch(mode=0o600, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS scene_notes (
                scene TEXT PRIMARY KEY, place TEXT NOT NULL, story TEXT NOT NULL, version INTEGER NOT NULL
            )""")

    def all(self):
        with closing(sqlite3.connect(self.path)) as db:
            return {key: read_note(row) for key, *row in db.execute(
                "SELECT scene, place, story, version FROM scene_notes")}

    def save(self, key, payload):
        if not isinstance(payload, dict) or type(payload.get("version")) is not int or payload["version"] < 0:
            raise ValueError("Invalid note version.")
        place, story = payload.get("place"), payload.get("story")
        if not isinstance(place, str) or len(place) > 120 or not isinstance(story, str) or len(story) > 1200:
            raise ValueError("Invalid place or story.")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = read_note(db.execute("SELECT place, story, version FROM scene_notes WHERE scene = ?", (key,)).fetchone())
            place, story = place.strip(), story.strip()
            if old["place"] == place and old["story"] == story:
                return True, old
            if old["version"] != payload["version"]:
                return False, old
            new = {"place": place, "story": story, "version": old["version"] + 1}
            db.execute("INSERT OR REPLACE INTO scene_notes VALUES (?, ?, ?, ?)", (key, *new.values()))
            return True, new
