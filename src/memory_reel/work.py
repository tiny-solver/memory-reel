"""What an AI agent did with the photos, for a person to look at.

The agent writes one JSON file per job with `python -m memory_reel.work`. The studio only shows it,
so there is nothing to click through by hand: the person tells the agent what to change.
"""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys

from . import archive

NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,59}")
VIDEO = re.compile(r"[a-f0-9]{24}")
STATES = ("todo", "doing", "done", "failed")
STATUS = ("doing", "done", "failed")


def need(ok, message):
    if not ok:
        raise ValueError(message)


def text(value, limit=2000):
    return isinstance(value, str) and len(value) <= limit


def check(job):
    """A job: title · request (the person's words) · status · steps · groups of photos with reasons · video."""
    need(isinstance(job, dict) and text(job.get("title"), 120) and job["title"].strip(), "title 이 필요합니다.")
    need(text(job.get("request", "")), "request 는 글이어야 합니다.")
    need(job.get("status", "doing") in STATUS, f"status 는 {STATUS} 가운데 하나입니다.")
    need(isinstance(job.get("log", []), list) and all(text(x) for x in job.get("log", [])), "log 는 글 목록입니다.")
    need(job.get("video") is None or (isinstance(job["video"], str) and VIDEO.fullmatch(job["video"])), "video 는 영상 번호입니다.")
    steps, groups = job.get("steps", []), job.get("groups", [])
    need(isinstance(steps, list) and isinstance(groups, list), "steps 와 groups 는 목록입니다.")
    for step in steps:
        need(isinstance(step, dict) and text(step.get("name"), 120) and step.get("state") in STATES
             and text(step.get("note", "")), "steps 에는 name · state · note 를 적습니다.")
    for group in groups:
        need(isinstance(group, dict) and text(group.get("title"), 120) and text(group.get("note", ""))
             and isinstance(group.get("items"), list), "groups 에는 title · note · items 를 적습니다.")
        for item in group["items"]:
            need(isinstance(item, dict) and isinstance(item.get("id"), str) and archive.ASSET_ID.fullmatch(item["id"])
                 and text(item.get("why", "")), "items 에는 id · why 를 적습니다.")
    return job


class Work:
    def __init__(self, folder):
        self.folder = Path(folder)

    def put(self, name, job):
        need(NAME.fullmatch(name), "작업 이름은 영문 소문자 · 숫자 · - 로 적습니다.")
        job = {**check(job), "updated": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        self.folder.mkdir(parents=True, exist_ok=True)
        partial = self.folder / f".{name}.partial"
        partial.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
        os.replace(partial, self.folder / f"{name}.json")
        return {"name": name, "groups": len(job.get("groups", []))}

    def get(self, name):
        need(NAME.fullmatch(name), "작업 이름이 올바르지 않습니다.")
        path = self.folder / f"{name}.json"
        if not path.is_file():
            raise FileNotFoundError("이 작업을 찾을 수 없습니다.")
        return {"name": name, **json.loads(path.read_text(encoding="utf-8"))}

    def list(self):
        jobs = [self.get(p.stem) for p in self.folder.glob("*.json")] if self.folder.is_dir() else []
        jobs.sort(key=lambda j: j["updated"], reverse=True)
        return {"jobs": [{"name": j["name"], "title": j["title"], "request": j.get("request", ""),
                          "status": j.get("status", "doing"), "updated": j["updated"],
                          "photos": sum(len(g["items"]) for g in j.get("groups", [])),
                          "cover": next((g["items"][0]["id"] for g in j.get("groups", []) if g["items"]), None)} for j in jobs]}


def main():
    if len(sys.argv) != 3:
        sys.exit("usage: python -m memory_reel.work FOLDER NAME < job.json")
    print(json.dumps(Work(sys.argv[1]).put(sys.argv[2], json.load(sys.stdin)), ensure_ascii=False))


if __name__ == "__main__":
    main()
