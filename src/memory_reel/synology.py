"""Read Synology Photos people albums and keep review previews on this computer."""

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import getpass
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
import ssl
import sys
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener
import warnings

from PIL import Image, ImageOps

from . import catalog
from .render import contact_sheet

PAGE_SIZE = 100
SHEET_SIZE = 25
SESSION = "SynologyPhotos"


class SynologyError(RuntimeError):
    def __init__(self, api, method, code):
        self.code = code
        super().__init__(f"Synology {api} {method} failed (DSM code {code}).")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Client:
    """Use a short-lived DSM session without persisting credentials or cookies."""

    def __init__(self, origin, space, ca_file=None):
        url = urlsplit(origin)
        if (url.scheme not in {"http", "https"} or not url.hostname or url.username is not None
                or url.password is not None or url.path not in {"", "/"} or url.query or url.fragment):
            raise ValueError("Use the DSM origin, such as https://nas.example:5001.")
        if url.scheme == "http" and url.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Use HTTPS for DSM or HTTP through a local SSH tunnel.")
        self.origin = origin.rstrip("/")
        self.namespace = "SYNO.FotoTeam" if space == "shared" else "SYNO.Foto"
        self.transport = build_opener(NoRedirect(), ProxyHandler({}), HTTPSHandler(context=ssl.create_default_context(cafile=ca_file)))
        self.sid = self.token = None

    def request(self, api, method, version, *, params=None, image=False):
        request = {"api": api, "method": method, "version": version}
        request.update({k: json.dumps(v, ensure_ascii=False) if api.startswith("SYNO.Foto") else v
                        for k, v in (params or {}).items()})
        if self.sid:
            request["_sid"] = self.sid
        if self.token:
            request["SynoToken"] = self.token
        body = urlencode(request).encode()
        headers = {"User-Agent": "MemoryReel"}
        endpoint = self.origin + "/webapi/entry.cgi"
        target = Request(endpoint + "?" + body.decode(), headers=headers) if image else Request(endpoint, body, headers)
        try:
            with self.transport.open(target, timeout=30) as response:
                content = response.read()
                kind = response.headers.get_content_type()
        except HTTPError as error:
            raise RuntimeError(f"DSM returned HTTP {error.code} for {api} {method}.") from None
        if image and kind.startswith("image/"):
            return content
        try:
            payload = json.loads(content)
        except (ValueError, UnicodeDecodeError):
            raise RuntimeError("DSM did not return an API response. Check the Synology Photos server URL.") from None
        if not isinstance(payload, dict):
            raise RuntimeError("DSM returned an invalid API response.")
        if not payload.get("success"):
            error = payload.get("error", {})
            code = error.get("code", "unknown") if isinstance(error, dict) else "unknown"
            raise SynologyError(api, method, code if isinstance(code, int) else "unknown")
        data = payload.get("data", {})
        if image or not isinstance(data, dict):
            raise RuntimeError(f"DSM returned unexpected data for {api} {method}.")
        return data

    def login(self, username, password, otp=None, *, otp_prompt=None):
        params = {"account": username, "passwd": password, "session": SESSION,
                  "format": "sid", "enable_syno_token": "yes"}
        if otp:
            params["otp_code"] = otp
        try:
            data = self.request("SYNO.API.Auth", "login", 6, params=params)
        except SynologyError as error:
            if error.code not in {403, 406} or otp or otp_prompt is None:
                raise
            params["otp_code"] = otp_prompt()
            data = self.request("SYNO.API.Auth", "login", 6, params=params)
        self.sid = data.get("sid")
        self.token = data.get("synotoken")
        if not isinstance(self.sid, str) or not self.sid:
            raise RuntimeError("DSM did not return a session ID.")

    def logout(self):
        try:
            self.request("SYNO.API.Auth", "logout", 6, params={"session": SESSION})
        finally:
            self.sid = self.token = None

    def pages(self, resource, version, **params):
        api = f"{self.namespace}.Browse.{resource}"
        offset = 0
        seen = set()
        while True:
            data = self.request(api, "list", version, params={**params, "offset": offset, "limit": PAGE_SIZE})
            rows = data.get("list")
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise RuntimeError(f"Synology {resource} returned an invalid list.")
            if not rows:
                break
            new = [row for row in rows if row.get("id") not in seen]
            if not new or any(type(row.get("id")) is not int for row in new):
                raise RuntimeError(f"Synology {resource} returned invalid or repeated page IDs.")
            seen.update(row["id"] for row in new)
            yield from new
            offset += len(rows)
            if len(rows) < PAGE_SIZE:
                break

    def albums(self):
        return [{"id": row["id"], "name": row.get("name", ""), "photos": row.get("item_count")}
                for row in self.pages("Person", 1, show_more=True, show_hidden=False)]

    def items(self, album):
        return self.pages("Item", 7, person_id=album, sort_by="takentime", sort_direction="asc",
                          additional=["thumbnail", "address"])

    def folder(self, identifier):
        data = self.request(f"{self.namespace}.Browse.Folder", "get", 2, params={"id": identifier})
        return (data.get("folder") or {}).get("name")

    def preview(self, photo):
        thumb = (photo.get("additional") or {}).get("thumbnail") or {}
        unit = thumb.get("unit_id")
        params = {"id": unit if unit is not None else photo["id"], "size": "sm",
                  "type": "unit" if unit is not None else "item"}
        if isinstance(thumb.get("cache_key"), str):
            params["cache_key"] = thumb["cache_key"]
        return self.request(f"{self.namespace}.Thumbnail", "get", 2, params=params, image=True)


def prompt_secret(prompt):
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass(prompt)
        except (EOFError, getpass.GetPassWarning) as error:
            raise ValueError("DSM sign-in needs a terminal or --password-stdin.") from error


@contextmanager
def connected(args):
    client = Client(args.server, args.space, args.ca_file)
    password = sys.stdin.readline().rstrip("\r\n") if args.password_stdin else prompt_secret("DSM password: ")
    if not password:
        raise ValueError("Enter a DSM password.")
    otp = None
    if args.otp_stdin:
        otp = sys.stdin.readline().strip()
        if not otp:
            raise ValueError("Provide the DSM verification code on the next line of stdin.")
    client.login(args.user, password, otp, otp_prompt=lambda: prompt_secret("DSM verification code: "))
    del password, otp
    try:
        yield client
    finally:
        try:
            client.logout()
        except (OSError, RuntimeError):
            print("memory-reel: DSM logout did not complete.", file=sys.stderr)


def mounted_path(root, folder, filename):
    """Treat DSM paths as relative to the selected photo space mount."""
    if not isinstance(filename, str) or not isinstance(folder, str) or not filename or not folder:
        return None
    relative = PurePosixPath(folder.lstrip("/"))
    if (".." in relative.parts or filename in {".", ".."} or "/" in filename or "\\" in filename
            or "\x00" in folder or "\x00" in filename):
        return None
    original = root.joinpath(*relative.parts, filename)
    if original.suffix.lower() not in catalog.EXTENSIONS:
        return None
    try:
        original = original.resolve(strict=True)
        return original if original.is_relative_to(root) and original.is_file() else None
    except (OSError, RuntimeError, ValueError):
        return None


def album_date(photo, original):
    # DSM time is provisional. It may refer to import time when EXIF is missing.
    value = photo.get("time")
    if type(value) in {int, float}:
        try:
            instant = datetime.fromtimestamp(value, timezone.utc).astimezone().replace(tzinfo=None)
            return instant.date().isoformat(), "synology", instant.isoformat(timespec="seconds")
        except (OverflowError, OSError, ValueError):
            pass
    day = catalog.dated_path(Path(original.name))
    return day or "", "path" if day else "unknown", ""


def write_preview(job, client, scratch):
    shot, photo = job
    original = Path(shot["path"])
    cached = original.parent / "@eaDir" / original.name
    image = None
    for name in ("SYNOPHOTO_THUMB_SM.jpg", "SYNOPHOTO_THUMB_M.jpg"):
        candidate = cached / name
        try:
            thumbnail = candidate.resolve(strict=True)
            if thumbnail.is_relative_to(cached):
                with Image.open(thumbnail) as preview:
                    image = ImageOps.exif_transpose(preview).convert("RGB")
                break
        except (OSError, ValueError, RuntimeError, Image.DecompressionBombError):
            continue
    if image is None:
        try:
            with Image.open(BytesIO(client.preview(photo))) as preview:
                image = ImageOps.exif_transpose(preview).convert("RGB")
        except SynologyError as error:
            if error.code in {105, 106, 107, 119}:
                raise
            return None
        except URLError:
            raise
        except (OSError, ValueError, Image.DecompressionBombError):
            return None
    image.thumbnail((480, 480), Image.Resampling.LANCZOS)
    preview_file = scratch / "previews" / (shot["review_code"] + ".jpg")
    image.save(preview_file, quality=91)
    return preview_file


def make_review(client, *, albums, root, output, exclude=(), after=None, before=None,
                omit=(), limit=0, per_year=None, workers=6):
    root = root.expanduser().resolve(strict=True)
    output = output.expanduser().resolve()
    if not root.is_dir():
        raise ValueError("Mount your Synology Photos folder and pass it as --root.")
    if output.exists():
        raise FileExistsError(f"Review folder already exists: {output}")
    if after and before and after > before:
        raise ValueError("The date filters do not overlap.")
    if not 1 <= workers <= 12 or limit < 0:
        raise ValueError("Use 1 to 12 preview workers and a non-negative limit.")

    excluded = {shot["id"] for shot in exclude}
    excluded_paths = {catalog.normalize(str(Path(shot["path"]).resolve())) for shot in exclude}
    terms = tuple(catalog.normalize(term.strip()) for term in omit if term.strip())
    folders, by_id, by_path = {}, {}, set()
    unavailable = 0
    for album in dict.fromkeys(albums):
        for photo in client.items(album):
            if photo["id"] in by_id:
                by_id[photo["id"]][0]["album_ids"].append(album)
                continue
            name, folder_id = photo.get("filename"), photo.get("folder_id")
            if not isinstance(name, str) or Path(name).suffix.lower() not in catalog.EXTENSIONS:
                continue
            if type(folder_id) is not int:
                unavailable += 1
                continue
            if folder_id not in folders:
                folders[folder_id] = client.folder(folder_id)
            original = mounted_path(root, folders[folder_id], name)
            if original is None:
                unavailable += 1
                continue
            address = json.dumps((photo.get("additional") or {}).get("address", ""), ensure_ascii=False)
            path_key = catalog.normalize(str(original))
            if path_key in by_path or path_key in excluded_paths or any(
                term in path_key or term in catalog.normalize(address) for term in terms
            ):
                continue
            identifier = catalog.File(root, original.relative_to(root), 0, 0).id
            if identifier in excluded:
                continue
            day, source, time = album_date(photo, original)
            if day and ((after and day < after) or (before and day > before)):
                continue
            by_id[photo["id"]] = ({"id": identifier, "path": str(original), "day": day, "date_source": source,
                                  "synology_time": time, "album_ids": [album]}, photo)
            by_path.add(path_key)

    ordered = sorted(by_id.values(), key=lambda job: (not job[0]["day"], job[0]["day"],
                                                     job[0]["synology_time"], job[0]["path"]))
    if per_year:
        days_by_year = defaultdict(dict)
        for job in ordered:
            day = job[0]["day"]
            days_by_year[day[:4]].setdefault(day, job)
        ordered = []
        for days in days_by_year.values():
            photos = list(days.values())
            count = min(per_year, len(photos))
            ordered.extend(photos[(2*i+1)*len(photos)//(2*count)] for i in range(count))
    if limit:
        ordered = ordered[:limit]
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".synology-review-", dir=output.parent) as tmp:
        scratch = Path(tmp) / "review"
        (scratch / "previews").mkdir(parents=True, mode=0o700)
        for number, (shot, _) in enumerate(ordered, 1):
            shot["review_code"] = f"S{number:03d}"
        with ThreadPoolExecutor(max_workers=workers) as pool:
            previews = list(pool.map(lambda job: write_preview(job, client, scratch), ordered))
        shown = []
        for (shot, _), preview in zip(ordered, previews):
            if preview is not None:
                shot["preview"] = preview.relative_to(scratch).as_posix()
                shown.append(shot)
        sheets = []
        for start in range(0, len(shown), SHEET_SIZE):
            name = f"candidates-{start // SHEET_SIZE + 1:02d}.jpg"
            contact_sheet(
                [{**shot, "path": str(scratch / shot["preview"])} for shot in shown[start:start + SHEET_SIZE]],
                scratch / name,
            )
            sheets.append(str(output / name))
        plan = {"version": 1, "title": "Synology Photos", "source": "synology-photos",
                "root": str(root), "shots": shown}
        (scratch / "candidates.plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n",
                                                        encoding="utf-8")
        if output.exists():
            raise FileExistsError(f"Review folder already exists: {output}")
        scratch.chmod(0o700)
        scratch.rename(output)
    return {"plan": str(output / "candidates.plan.json"), "sheets": sheets, "photos": len(shown),
            "unavailable_originals": unavailable, "unavailable_previews": len(ordered) - len(shown)}
