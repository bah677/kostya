#!/usr/bin/env python3
"""Publish due prayer Reels using the local queue and the prayer account."""
import fcntl
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from connect import ACCOUNT, CONFIG, FACEBOOK_GRAPH, GRAPH, USERNAME, save, verify

HOME = Path.home()
STATE = HOME / ".local/state/instagram-prayers"
PROJECT = Path(__file__).resolve().parents[2]
OUTBOX = PROJECT / "data/instagram_prayers"
NAME = re.compile(r"(?:\d{4}-\d{2}-\d{2}-\d{2}|preview-forgiveness-v3)\Z")


def run(args, timeout=90):
    # API errors can include the original request. Keep credentials and URLs out of logs.
    proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    if proc.returncode:
        raise RuntimeError(f"Command failed: {Path(args[0]).name} ({proc.returncode})")
    return proc.stdout.strip()


def bridge(*args):
    return run([sys.executable, PROJECT / "youtube_shorts/instagram_outbox.py", *args])


def api(path, params, *, post=False):
    credentials = json.loads(CONFIG.read_text())
    token = credentials["access_token"]
    graph = {"instagram": GRAPH, "facebook": FACEBOOK_GRAPH}[credentials.get("login", "instagram")]
    encoded = urllib.parse.urlencode(params)
    url = f"{graph}/{path}"
    request = urllib.request.Request(
        url if post else url + "?" + encoded,
        data=encoded.encode() if post else None,
        headers={"Authorization": "Bearer " + token},
    )
    with urllib.request.urlopen(request, timeout=90) as response:
        return json.load(response)


def store(path, state):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False))
    tmp.replace(path)


def check_connection():
    marker = STATE / "verified"
    if marker.is_file() and time.time() - marker.stat().st_mtime < 6*3600:
        return
    token = json.loads(CONFIG.read_text())["access_token"]
    login = verify(token)
    if login == "instagram" and time.time() - CONFIG.stat().st_mtime > 7*86400:
        try:
            url = GRAPH.split("/v")[0] + "/refresh_access_token?" + urllib.parse.urlencode(
                {"grant_type": "ig_refresh_token", "access_token": token})
            with urllib.request.urlopen(url, timeout=30) as resp:
                fresh = json.load(resp)["access_token"]
            fresh_login = verify(fresh)
            if fresh_login != login:
                raise ValueError("Unexpected login type after refresh")
            save(fresh, login)
        except (ValueError, KeyError, OSError):
            print("Refresh pending; retrying on next connection check.", flush=True)
    marker.touch()


def media_location(name):
    if not re.fullmatch(r"[a-f0-9]{48}\.mp4", name):
        raise ValueError("Invalid media filename")
    base = os.environ.get("PRAYER_MEDIA_BASE_URL", "https://studiokos.mironbot.ru/static/instagram-prayers").rstrip("/")
    if not base.startswith("https://"):
        raise ValueError("Expected HTTPS media address")
    directory = Path(os.environ.get("PRAYER_MEDIA_DIR", PROJECT / "web/static/instagram-prayers"))
    directory.mkdir(exist_ok=True, mode=0o700)
    return directory / name, base + "/" + name


def process(job):
    key = job["key"]
    if not NAME.fullmatch(key) or job["account_id"] != ACCOUNT or job["account"] != USERNAME:
        raise ValueError("Unexpected job identity")
    folder = STATE / key
    folder.mkdir(exist_ok=True)
    record = folder / "state.json"
    state = json.loads(record.read_text()) if record.exists() else {}
    if not state.get("media_id"):
        if "filename" not in state:
            state["filename"] = secrets.token_hex(24) + ".mp4"
            store(record, state)
        target, url = media_location(state["filename"])
        if not target.is_file():
            source = OUTBOX / key / "video.mp4"
            if source.stat().st_size != job["bytes"]:
                raise RuntimeError("Incomplete source video")
            temp = target.with_suffix(".part")
            shutil.copyfile(source, temp)
            temp.chmod(0o644)
            temp.replace(target)
        if not state.get("container"):
            state["container"] = api(ACCOUNT + "/media", {
                "media_type": "REELS", "video_url": url,
                "caption": job["caption"], "share_to_feed": "true",
            }, post=True)["id"]
            store(record, state)
        status = api(str(state["container"]), {"fields": "status_code"})["status_code"]
        if status == "PUBLISHED":
            matches = [row for row in api(ACCOUNT + "/media", {"fields": "id,caption", "limit": 50}).get("data", []) if row.get("caption") == job["caption"]]
            if len(matches) != 1:
                raise RuntimeError("Published container awaiting media receipt")
            state["media_id"] = matches[0]["id"]
        elif status == "FINISHED" and not state.get("publish_started"):
            publish_at = datetime.fromisoformat(job["at"]).timestamp()
            if time.time() < publish_at:
                return publish_at
            state["publish_started"] = True
            store(record, state)
            # An interrupted response must never cause a second publish request.
            state["media_id"] = api(ACCOUNT + "/media_publish", {"creation_id": state["container"]}, post=True)["id"]
        elif status in {"ERROR", "EXPIRED"} and not state.get("publish_started"):
            state.pop("container", None)
            store(record, state)
            raise RuntimeError("Container expired or failed; recreating on next poll")
        else:
            return
        store(record, state)
    media_id = str(state["media_id"])
    if not media_id.isdecimal():
        raise ValueError("Unexpected media receipt")
    media_location(state["filename"])[0].unlink(missing_ok=True)
    bridge("ack", key, media_id)
    print(f"Published {key} as {media_id}", flush=True)


def main():
    os.umask(0o077)
    if not CONFIG.exists():
        return
    STATE.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (STATE / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        check_connection()
        job = json.loads(bridge("prepare"))
        if job:
            key = job["key"]
            if not NAME.fullmatch(key):
                raise ValueError("Invalid job key")
            # Leave later due prayers eligible while Meta processes or retries this one.
            retry = OUTBOX / key / "retry_after"
            retry.touch()
            try:
                check_at = process(job)
            except Exception:
                retry_at = time.time() + 300
                os.utime(retry, (retry_at, retry_at))
                raise
            if (retry.parent / "published").exists():
                retry.unlink(missing_ok=True)
            else:
                now = time.time()
                publish_at = datetime.fromisoformat(job["at"]).timestamp()
                retry_at = check_at or (min(now + 45, publish_at) if now < publish_at else now + 45)
                os.utime(retry, (retry_at, retry_at))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("Prayer publisher:", str(error) if isinstance(error, RuntimeError) else type(error).__name__, file=sys.stderr)
        sys.exit(1)
