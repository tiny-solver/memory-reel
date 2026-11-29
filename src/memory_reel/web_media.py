"""Stream browser media with byte ranges, including Safari's initial probe."""

from http import HTTPStatus
import os
import re


def send_media(handler, path, content_type, *, download=None, head=False):
    with path.open("rb") as stream:
        size = os.fstat(stream.fileno()).st_size
        start, end = 0, size - 1
        status = HTTPStatus.OK
        if request := handler.headers.get("Range"):
            match = re.fullmatch(r"bytes=(\d{0,20})-(\d{0,20})", request)
            if match and any(match.groups()):
                first, last = match.groups()
                if first:
                    start = int(first)
                    end = min(end, int(last)) if last else end
                else:
                    start = max(0, size - int(last))
            if not match or not any(match.groups()) or start > end:
                handler.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                handler.send_header("Content-Range", f"bytes */{size}")
                handler.send_header("Content-Length", "0")
                handler.end_headers()
                return
            status = HTTPStatus.PARTIAL_CONTENT
        handler.send_response(status)
        handler.send_header("Content-Type", content_type)
        handler.send_header("Content-Length", str(end - start + 1))
        handler.send_header("Accept-Ranges", "bytes")
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("X-Content-Type-Options", "nosniff")
        if status == HTTPStatus.PARTIAL_CONTENT:
            handler.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if download:
            handler.send_header("Content-Disposition", f'attachment; filename="{download}"')
        handler.end_headers()
        if not head:
            stream.seek(start)
            remaining = end - start + 1
            while remaining and (chunk := stream.read(min(128 * 1024, remaining))):
                handler.wfile.write(chunk)
                remaining -= len(chunk)
