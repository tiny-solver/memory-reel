"""Drop index entries whose original file is gone (runs inside the Studio container on the NAS).

Usage: docker exec -i <studio container> python - /data/archive.sqlite3 [--apply] < drop_missing.py

The GPU work folder keeps every file it ever read. Files moved out of the photo folders since then
(duplicate cleanup, trash) come back on a rebuild. This removes them, with their faces and tags,
and persons left with no faces. Without --apply it only counts.
"""

from contextlib import closing
from pathlib import Path
import sqlite3
import sys

from memory_reel import archive


def main():
    path, apply = Path(sys.argv[1]), "--apply" in sys.argv[2:]
    lib = archive.Archive(path)
    gone = []
    with lib.open() as conn:
        for identifier, rel in conn.execute("SELECT id, rel FROM assets"):
            try:
                root, inner = lib.locate(rel)
            except FileNotFoundError:
                gone.append(identifier)
                continue
            if not (root / inner).is_file():
                gone.append(identifier)
    print("missing", len(gone), "apply" if apply else "(dry run)", flush=True)
    if not apply or not gone:
        return
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executemany("DELETE FROM assets WHERE id=?", [(i,) for i in gone])
        conn.execute("DELETE FROM persons WHERE id NOT IN (SELECT DISTINCT person_id FROM faces WHERE person_id IS NOT NULL)")
    print("dropped", len(gone), flush=True)


if __name__ == "__main__":
    main()
