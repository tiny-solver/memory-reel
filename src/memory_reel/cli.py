"""The agent-facing interface. Successful commands print JSON."""

import argparse
from contextlib import closing
from datetime import date
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys

from . import catalog
from .demo import make_demo
from .render import contact_sheet, render


def positive(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("Expected a positive number.")
    return number


def iso_day(value):
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as error:
        raise argparse.ArgumentTypeError("Use YYYY-MM-DD.") from error


def parser():
    default = Path(os.getenv("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    root = argparse.ArgumentParser(prog="memory-reel", description="Find photos and make a local video time capsule.")
    root.add_argument("--db", type=Path, default=default / "memory-reel" / "catalog.sqlite3")
    commands = root.add_subparsers(dest="command", required=True)

    index = commands.add_parser("index", help="Index mounted NAS shares and local folders.")
    index.add_argument("folders", nargs="+", type=Path)
    index.add_argument("--workers", type=positive, default=min(8, os.cpu_count() or 4))

    index.add_argument("--synology-cache", action="store_true",
                       help="Use existing Synology previews for photos with dates in their paths.")

    drive = commands.add_parser("import-drive", help="Read an existing rclone remote into a local photo cache.")
    drive.add_argument("remote", help="An rclone source, for example gdrive:Family/Photos")
    drive.add_argument("--workers", type=positive, default=min(8, os.cpu_count() or 4))

    search = commands.add_parser("find", help="Find a resized or recompressed copy of a reference photo.")
    search.add_argument("reference", type=Path)
    search.add_argument("--limit", type=positive, default=10)

    tag = commands.add_parser("tag", help="Label confirmed photo IDs for future reels.")
    tag.add_argument("name")
    tag.add_argument("ids", nargs="+")

    plan = commands.add_parser("sample", help="Create a storyboard from dates, paths, a reference, or photo IDs.")
    plan.add_argument("--reference", type=Path)
    plan.add_argument("--window-days", type=int, default=1)
    plan.add_argument("--query", help="Substring of a folder or filename.")
    plan.add_argument("--omit", action="append", default=[], help="Exclude a path substring. Repeat to add more.")
    plan.add_argument("--after", type=iso_day)
    plan.add_argument("--before", type=iso_day)
    plan.add_argument("--tag", help="Only use photos with this local tag.")
    plan.add_argument("--count", type=positive, default=18)
    plan.add_argument("--ids", nargs="+", help="Use specific IDs from the index, in the order given.")
    plan.add_argument("--cover", help="Use this photo ID for the title card.")
    plan.add_argument("--title", default="Memory Reel")
    plan.add_argument("--out", type=Path, required=True)

    sheet = commands.add_parser("sheet", help="Preview a storyboard as a contact sheet.")
    sheet.add_argument("plan", type=Path)
    sheet.add_argument("--out", type=Path, required=True)

    video = commands.add_parser("render", help="Make a 16:9 MP4 from a storyboard.")
    video.add_argument("plan", type=Path)
    video.add_argument("--out", type=Path, required=True)
    video.add_argument("--width", type=positive, default=1280)
    video.add_argument("--seconds", type=float, default=2.6)
    video.add_argument("--audio", type=Path, help="Optional local soundtrack.")
    video.add_argument("--font", type=Path, help="Optional .ttf, .ttc, or .otf font.")
    video.add_argument("--force", action="store_true")

    demo = commands.add_parser("demo", help="Generate original sample pictures and run the complete workflow.")
    demo.add_argument("folder", type=Path)
    return root


def save_plan(path, plan):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(plan, stream, indent=2, ensure_ascii=False)
        stream.write("\n")


def import_drive(remote, db):
    if not re.fullmatch(r"[A-Za-z0-9_][\w .-]*:.*", remote):
        raise ValueError("Use an existing named rclone remote such as gdrive:Family/Photos.")
    rclone = shutil.which("rclone")
    if not rclone:
        raise ValueError("Install rclone and configure a read-only Drive remote.")
    target = db.expanduser().resolve().parent / "drive-cache" / sha256(remote.encode()).hexdigest()[:16]
    target.mkdir(parents=True, exist_ok=True)
    args = [rclone, "copy", remote, str(target), "--ignore-case", "--drive-skip-shortcuts"]
    for extension in sorted(catalog.EXTENSIONS):
        args.extend(["--include", f"*{extension}"])
    subprocess.run(args, stdout=sys.stderr, check=True)
    return target


def storyboard(args, conn):
    if args.window_days < 0 or args.window_days > 3650:
        raise ValueError("Window must be between 0 and 3650 days.")
    if args.count > 200:
        raise ValueError("A storyboard supports up to 200 pictures.")
    anchor = None
    if args.ids:
        if len(args.ids) > 200:
            raise ValueError("A storyboard supports up to 200 pictures.")
        if args.reference or args.after or args.before or args.query or args.omit or args.tag:
            raise ValueError("Use --ids alone to define the exact selection order.")
        rows = [catalog.resolve_id(conn, photo_id) for photo_id in args.ids]
        shots = list({row["id"]: catalog.photo_data(row) for row in rows}.values())
    else:
        after, before = args.after, args.before
        if args.reference:
            hits = catalog.matches(conn, args.reference, 1)
            if not hits or hits[0]["hash_distance"] > 55 or hits[0]["grayscale_error"] > 31:
                raise ValueError("No confident reference match. Try find, then choose a date or photo IDs.")
            anchor = hits[0]
            center = date.fromisoformat(anchor["day"]).toordinal()
            first = date.fromordinal(max(date.min.toordinal(), center - args.window_days)).isoformat()
            last = date.fromordinal(min(date.max.toordinal(), center + args.window_days)).isoformat()
            after, before = max(after or first, first), min(before or last, last)
        if after and before and after > before:
            raise ValueError("The date filters do not overlap.")
        shots = catalog.sample(catalog.browse(conn, after, before, args.query, args.omit, args.tag), args.count)
    if not shots:
        raise ValueError("No photos match. Index a folder or adjust the filters.")
    cover = catalog.photo_data(catalog.resolve_id(conn, args.cover)) if args.cover else anchor
    plan = {"version": 1, "title": args.title, "anchor": anchor, "cover": cover, "shots": shots}
    save_plan(args.out, plan)
    return {"plan": str(args.out), **plan}


def load_plan(path):
    plan = json.loads(path.read_text(encoding="utf-8"))
    required = {"id", "day", "date_source", "path"}
    if not isinstance(plan, dict) or plan.get("version") != 1 or not isinstance(plan.get("title"), str):
        raise ValueError("Expected a version 1 storyboard.")
    shots = plan.get("shots")
    cover = plan.get("cover")
    if not isinstance(shots, list) or not all(
        isinstance(shot, dict) and required <= shot.keys() and all(isinstance(shot[k], str) for k in required)
        for shot in (shots if cover is None else [cover, *shots])
    ):
        raise ValueError("Invalid storyboard shots.")
    return plan


def run(args):
    if args.command == "demo":
        folder = args.folder.resolve()
        source, reference = make_demo(folder)
        args.db = folder / "catalog.sqlite3"
        with closing(catalog.open_catalog(args.db)) as conn:
            indexed = catalog.index(conn, source, 4)
            demo_args = parser().parse_args([
                "sample", "--reference", str(reference), "--window-days", "2", "--count", "7",
                "--title", "A Weekend by the Sea", "--out", str(folder / "demo.plan.json"),
            ])
            plan = storyboard(demo_args, conn)
        contact_sheet(plan["shots"], folder / "contact-sheet.jpg")
        return {"index": indexed, "anchor": plan["anchor"],
                **render(plan, folder / "memory-reel-demo.mp4", width=960, seconds=1.9)}

    if args.command == "sheet":
        plan = load_plan(args.plan)
        contact_sheet(plan["shots"], args.out)
        return {"output": str(args.out), "photos": len(plan["shots"])}
    if args.command == "render":
        return render(load_plan(args.plan), args.out, width=args.width, seconds=args.seconds,
                      audio=args.audio, font_path=args.font, force=args.force)

    with closing(catalog.open_catalog(args.db)) as conn:
        if args.command == "index":
            drive_cache = args.db.expanduser().resolve().parent / "drive-cache"
            return [catalog.index(conn, folder, args.workers, ignore=drive_cache, use_cache=args.synology_cache)
                    for folder in args.folders]
        if args.command == "import-drive":
            return catalog.index(conn, import_drive(args.remote, args.db), args.workers)
        if args.command == "find":
            return catalog.matches(conn, args.reference, args.limit)
        if args.command == "tag":
            return catalog.tag_photos(conn, args.name, args.ids)
        return storyboard(args, conn)


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        result = run(args)
    except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.CalledProcessError) as error:
        print(f"memory-reel: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
