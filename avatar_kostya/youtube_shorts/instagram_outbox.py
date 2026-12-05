"""Private handoff from the Russian Shorts renderer to the Instagram publisher."""
import argparse
import json
import os
import re
import shutil
import tempfile
import time
from datetime import datetime
from pathlib import Path

OUTBOX = Path(__file__).resolve().parents[1] / "data" / "instagram_prayers"
FOLLOW = "Подпишись на @lubyashieboga, чтобы не потерять эту молитву. Здесь каждый день появляются новые молитвы."
JOB_KEY = re.compile(r"(?:\d{4}-\d{2}-\d{2}-\d{2}|preview-forgiveness-v3)\Z")


def caption(title, prayer):
    opening = title.strip() + "\n\n"
    body = prayer.strip()
    limit = 2200 - len(opening) - len(FOLLOW) - 2
    if len(body) > limit:
        body = body[:limit - 1].rsplit(" ", 1)[0].rstrip(",.:;") + "…"
    return opening + body + "\n\n" + FOLLOW


def enqueue(key, video, title, prayer, when, *, preview=False):
    if not JOB_KEY.fullmatch(key) or when.tzinfo is None:
        raise ValueError("Invalid Instagram job or timezone")
    if not preview and not (Path.home() / ".config/instagram-lubyashieboga/credentials.json").is_file():
        return False
    OUTBOX.mkdir(mode=0o700, parents=True, exist_ok=True)
    job = OUTBOX / key
    if job.exists():
        return False
    stage = Path(tempfile.mkdtemp(prefix=".incoming-", dir=OUTBOX))
    try:
        try:
            os.link(video, stage / "video.mp4")
        except OSError:
            shutil.copyfile(video, stage / "video.mp4")
        data = {"key": key, "account": "lubyashieboga", "account_id": "17841460892483516",
                "at": when.isoformat(), "caption": caption(title, prayer),
                "bytes": (stage / "video.mp4").stat().st_size}
        (stage / "job.json").write_text(json.dumps(data, ensure_ascii=False))
        try:
            stage.rename(job)
        except OSError:
            if not job.is_dir():
                raise
            return False
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("op", choices=["next", "prepare", "ack"])
    parser.add_argument("key", nargs="?")
    parser.add_argument("media_id", nargs="?")
    args = parser.parse_args()
    if args.op in ("next", "prepare"):
        horizon = time.time() + (900 if args.op == "prepare" else 0)
        due = []
        for path in OUTBOX.glob("*/job.json"):
            if not JOB_KEY.fullmatch(path.parent.name) or (path.parent / "published").exists():
                continue
            retry = path.parent / "retry_after"
            if retry.exists() and retry.stat().st_mtime > time.time():
                continue
            job = json.loads(path.read_text())
            at = datetime.fromisoformat(job["at"]).timestamp()
            if at <= horizon:
                due.append((at, job["key"], job))
        print(json.dumps(min(due)[2] if due else None, ensure_ascii=False))
    else:
        if not JOB_KEY.fullmatch(args.key or "") or not re.fullmatch(r"[0-9]+", args.media_id or ""):
            raise ValueError("Invalid publication receipt")
        folder = OUTBOX / args.key
        receipt = folder / "published"
        if receipt.exists() and receipt.read_text() != args.media_id:
            raise ValueError("Conflicting publication receipt")
        temporary = folder / ".published.tmp"
        temporary.write_text(args.media_id)
        temporary.replace(receipt)
        (folder / "video.mp4").unlink(missing_ok=True)


if __name__ == "__main__":
    main()
