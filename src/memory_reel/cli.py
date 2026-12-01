"""The agent-facing interface. Successful commands print JSON."""

import argparse
from contextlib import closing, nullcontext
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
import tarfile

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

    people = commands.add_parser("people", help="Search a local photo collection for selected reference faces.")
    people.add_argument("--models", type=Path, default=default / "memory-reel" / "models")
    person_actions = people.add_subparsers(dest="person_command", required=True)
    person_actions.add_parser("setup", help="Get and verify the pinned OpenCV models.")
    reference = person_actions.add_parser("reference", help="Number each detected face in a reference photo.")
    reference.add_argument("photo", type=Path)
    reference.add_argument("--out", type=Path)
    person_index = person_actions.add_parser("index", help="Build or refresh the local face index.")
    person_index.add_argument("folders", nargs="+", type=Path)
    person_index.add_argument("--workers", type=positive, default=min(6, os.cpu_count() or 2))
    person_index.add_argument("--synology-cache", action="store_true")
    person_index.add_argument("--archive", help="Read one source as a relative-path tar stream. Use - for stdin.")
    person_index.add_argument("--progress", action="store_true")
    person_find = person_actions.add_parser("find", help="Find photos containing one or more selected faces.")
    person_find.add_argument("photo", type=Path)
    person_find.add_argument("--face", type=positive, action="append", default=[])
    person_find.add_argument("--minimum", type=float, default=0.363)
    person_find.add_argument("--require", type=positive, default=1)
    person_find.add_argument("--limit", type=int, default=100, help="Use zero to return all matching photos.")
    person_find.add_argument("--omit", action="append", default=[])
    person_find.add_argument("--out", type=Path, help="Save results as a storyboard for the sheet command.")
    pick = person_actions.add_parser("pick", help="Turn confirmed face matches into a capture-ordered storyboard.")
    pick.add_argument("matches", type=Path)
    pick.add_argument("--ids", nargs="+", required=True)
    pick.add_argument("--title", default="Memory Reel")
    pick.add_argument("--out", type=Path, required=True)

    synology = commands.add_parser("synology", help="Find photos in Synology Photos people albums.")
    synology_actions = synology.add_subparsers(dest="synology_command", required=True)
    albums = synology_actions.add_parser("albums", help="List available people album IDs.")
    candidates = synology_actions.add_parser("find", help="Make local preview sheets from selected albums.")
    for command in (albums, candidates):
        command.add_argument("--server", required=True, help="DSM origin, including its port if needed.")
        command.add_argument("--user", required=True, help="The existing DSM account name.")
        command.add_argument("--space", choices=("personal", "shared"), default="personal")
        command.add_argument("--ca-file", type=Path, help="Trust this PEM CA certificate for DSM HTTPS.")
        command.add_argument("--password-stdin", action="store_true", help="Read the DSM password from stdin.")
        command.add_argument("--otp-stdin", action="store_true", help="Read the verification code after the password.")
    candidates.add_argument("--album", action="append", type=positive, required=True, help="People album ID. Repeat for more.")
    candidates.add_argument("--root", type=Path, required=True, help="Mounted Photos folder for this DSM space.")
    candidates.add_argument("--out", type=Path, required=True, help="New folder for the candidate plan and preview sheets.")
    candidates.add_argument("--after", type=iso_day)
    candidates.add_argument("--before", type=iso_day)
    candidates.add_argument("--omit", action="append", default=[], help="Exclude text in a path or Synology location.")
    candidates.add_argument("--exclude-plan", type=Path, action="append", default=[],
                            help="Exclude original photos present in a previous plan. Repeat for more.")
    candidates.add_argument("--limit", type=int, default=0, help="Maximum candidates, or zero for all.")
    candidates.add_argument("--per-year", type=positive, help="Spread up to this many candidates across dates in each year.")
    candidates.add_argument("--workers", type=positive, default=6)
    reviewed = synology_actions.add_parser("render", help="Make a 4K reel from explicitly approved candidate IDs.")
    reviewed.add_argument("review", type=Path, help="The candidates.plan.json from synology find.")
    reviewed.add_argument("--ids", nargs="+", required=True, help="Approved review codes such as S001 S002.")
    reviewed.add_argument("--out", type=Path, required=True)
    reviewed.add_argument("--append-plan", type=Path, help="Include the photos already approved in this storyboard.")
    reviewed.add_argument("--plan-out", type=Path, help="Save the confirmed storyboard for a later edit.")
    reviewed.add_argument("--title", help="Title for the opening card.")
    reviewed.add_argument("--seconds", type=float, default=3)
    reviewed.add_argument("--audio", type=Path, help="Optional local soundtrack.")
    reviewed.add_argument("--font", type=Path)
    reviewed.add_argument("--force", action="store_true")

    tidy_cmd = commands.add_parser("tidy", help="Move duplicates aside and file originals into date folders.")
    tidy_actions = tidy_cmd.add_subparsers(dest="tidy_command", required=True)
    tidy_plan = tidy_actions.add_parser("plan", help="Read a library and write what would move. Moves nothing.")
    tidy_plan.add_argument("root", type=Path)
    tidy_plan.add_argument("--quarantine", type=Path, required=True,
                           help="A folder outside the library, on the same disk, for moved-aside files.")
    tidy_plan.add_argument("--out", type=Path, required=True, help="Where to write the plan JSON.")
    tidy_plan.add_argument("--sheet", type=Path, help="Write a preview sheet of duplicate and review groups.")
    tidy_plan.add_argument("--timezone", help="IANA time zone for video and Takeout times. Defaults to this computer's.")
    tidy_plan.add_argument("--workers", type=positive, default=min(8, os.cpu_count() or 4))
    tidy_apply = tidy_actions.add_parser("apply", help="Move files as a reviewed plan says and write a manifest.")
    tidy_apply.add_argument("plan", type=Path)
    tidy_undo = tidy_actions.add_parser("undo", help="Put files back from one or more manifests.")
    tidy_undo.add_argument("manifests", nargs="+", type=Path)

    studio = commands.add_parser("studio", help="Open a local photo library and reel editor.")
    studio.add_argument("--port", type=int, default=8765, help="Loopback-only HTTP port.")
    studio.add_argument("--people-db", type=Path, help="Reuse a local YuNet + SFace face index.")
    studio.add_argument("--models", type=Path, default=default / "memory-reel" / "models")
    studio.add_argument("--research-models", type=Path,
                        help="Existing buffalo_l weights directory, for non-commercial research.")

    frame = commands.add_parser("frame", help="Play a folder of photos and videos on the same Wi-Fi.")
    frame.add_argument("--folder", type=Path, help="Only serve media directly inside this folder. Defaults to sample media.")
    frame.add_argument("--listen", default="127.0.0.1", help="Private Wi-Fi IPv4 address, or loopback by default.")
    frame.add_argument("--port", type=int, default=8770)
    frame.add_argument("--photo-seconds", type=positive, default=6)
    frame.add_argument("--music", type=Path, help="Optional MP3 or M4A to play during photos.")
    frame.add_argument("--notes", type=Path, help="Optional SQLite path for scene notes.")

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


def run_people(args):
    from . import people

    models = args.models.expanduser()
    action = args.person_command
    if action == "setup":
        return people.setup(models)
    if action == "reference":
        features = people.reference(args.photo, models, args.out)
        return [{"face": i, "box": box} for i, (box, _) in enumerate(features, 1)]
    if action == "pick":
        matches = load_plan(args.matches)
        ids = list(dict.fromkeys(args.ids))
        if len(ids) > 200 or not all(re.fullmatch(r"[0-9a-f]{4,20}", value) for value in ids):
            raise ValueError("Provide up to 200 valid photo IDs.")
        plan = {"version": 1, "title": args.title, "shots": people.verify_selection(matches["shots"], ids)}
        save_plan(args.out, plan)
        return {"plan": str(args.out), **plan}
    if action == "index":
        if not 1 <= args.workers <= 16:
            raise ValueError("People indexing supports between 1 and 16 workers.")
        if args.archive and (len(args.folders) != 1 or args.synology_cache):
            raise ValueError("Archive mode requires one source folder and its own previews.")
        with closing(people.open_index(args.db)) as conn:
            output = []
            for folder in args.folders:
                root = folder.expanduser().resolve(strict=True)
                if not root.is_dir():
                    raise ValueError(f"Expected a directory: {root}")
                if args.archive:
                    stream = nullcontext(sys.stdin.buffer) if args.archive == "-" else open(args.archive, "rb")
                    with stream as archive:
                        images = people.archive_files(root, archive)
                        stats = people.index(conn, root, images, models, args.workers, args.progress)
                else:
                    images = people.photo_files(root, args.synology_cache)
                    stats = people.index(conn, root, images, models, args.workers, args.progress, prune=True)
                output.append({"root": str(root), **stats})
            return output
    if not 0 <= args.minimum <= 1 or args.limit < 0:
        raise ValueError("Minimum must be from 0 to 1 and limit must be non-negative.")
    features = people.reference(args.photo, models)
    selected = list(dict.fromkeys(args.face)) or ([1] if len(features) == 1 else [])
    if not selected or max(selected) > len(features) or args.require > len(selected):
        raise ValueError("Choose valid --face numbers using 'memory-reel people reference'.")
    with closing(people.open_index(args.db)) as conn:
        profiles = people.reference_profiles(conn, args.photo, features, selected)
        results = people.search(conn, profiles, minimum=args.minimum, limit=args.limit,
                               omit=args.omit, require=args.require)
    if args.out:
        save_plan(args.out, {"version": 1, "title": "People matches",
                             "reference_faces": selected, "shots": results})
    return results


def run_synology(args):
    from . import synology

    action = args.synology_command
    if action == "render":
        from .people import verify_selection

        review = load_plan(args.review)
        root = review.get("root")
        if review.get("source") != "synology-photos" or not isinstance(root, str):
            raise ValueError("Choose the candidate plan produced by synology find.")
        root = Path(root).resolve(strict=True)
        shots = review["shots"]
        selected = {}
        for identifier in dict.fromkeys(value.upper() for value in args.ids):
            matches = [shot for shot in shots if shot.get("review_code") == identifier]
            if len(matches) != 1:
                raise ValueError(f"Candidate code is missing or ambiguous: {identifier}")
            shot = matches[0]
            original = Path(shot["path"]).resolve(strict=True)
            if not original.is_file() or not original.is_relative_to(root):
                raise ValueError(f"Candidate is outside the mounted photo folder: {identifier}")
            selected[shot["id"]] = shot
        base = load_plan(args.append_plan) if args.append_plan else {}
        all_shots = {shot["id"]: shot for shot in base.get("shots", [])}
        all_shots.update(selected)
        if len(all_shots) > 200:
            raise ValueError("A storyboard supports up to 200 pictures.")
        plan = {"version": 1, "title": args.title or base.get("title", "Memory Reel"), "cover": base.get("cover"),
                "shots": verify_selection(list(all_shots.values()), list(all_shots))}
        if args.plan_out and (args.plan_out.exists() or args.plan_out.resolve() == args.out.resolve()):
            raise FileExistsError("Choose a new confirmed plan path distinct from the video.")
        result = render(plan, args.out, width=3840, seconds=args.seconds, audio=args.audio,
                        font_path=args.font, force=args.force)
        if args.plan_out:
            save_plan(args.plan_out, plan)
            result["plan"] = str(args.plan_out)
        return result
    if args.otp_stdin and not args.password_stdin:
        raise ValueError("--otp-stdin requires --password-stdin.")
    with synology.connected(args) as client:
        if action == "albums":
            return client.albums()
        exclude = [shot for path in args.exclude_plan for shot in load_plan(path)["shots"]]
        return synology.make_review(client, albums=args.album, root=args.root, output=args.out, exclude=exclude,
                                    after=args.after, before=args.before, omit=args.omit,
                                    limit=args.limit, per_year=args.per_year, workers=args.workers)


def run_tidy(args):
    from . import tidy

    if args.tidy_command == "plan":
        if re.fullmatch(r"\d{4}(-\d{2})?", args.root.resolve().name):
            raise ValueError("Give the library's top folder, not a year or month folder inside it.")
        result = tidy.plan(args.root, args.quarantine, timezone_name=args.timezone, workers=args.workers,
                           sheet=args.sheet)
        return tidy.save(result, args.out)
    if args.tidy_command == "apply":
        return tidy.apply(tidy.load(args.plan))
    return tidy.undo(args.manifests)


def run(args):
    if args.command == "tidy":
        return run_tidy(args)
    if args.command == "synology":
        return run_synology(args)
    if args.command == "people":
        return run_people(args)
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
        if args.command == "frame":
            from .frame import serve as serve_frame

            serve_frame(args.folder, args.listen, args.port, args.photo_seconds, args.music, args.notes)
            return 0
        if args.command == "studio":
            from .studio import serve

            if not 0 <= args.port <= 65535:
                raise ValueError("Use a port between 0 and 65535.")
            if args.people_db and args.research_models:
                raise ValueError("The research model uses a separate face index.")
            serve(args.db, args.port, args.people_db, args.models, args.research_models)
            return 0
        result = run(args)
    except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.CalledProcessError, tarfile.TarError) as error:
        print(f"memory-reel: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
