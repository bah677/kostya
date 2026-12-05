"""Восстановление сверенной недели ElevenLabs и пустых ответов клуба за 5 декабря."""
from collections import Counter
from datetime import datetime
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "avatar_kostya"))
from ai_cost_events import record


def recover():
    home = ROOT.parent.parent
    msk = ZoneInfo("Europe/Moscow")
    receipts = []
    completed = Counter()
    started = Counter()
    chars = Counter()
    timestamps = set()
    for path in (home / "biblia/log").glob("biblia_bot*.log"):
        if "error" in path.name:
            continue
        with path.open(errors="replace") as stream:
            for line in stream:
                day = line[:10]
                if not "2026-11-29" <= day <= "2026-12-05":
                    continue
                match = re.search(r"ElevenLabs TTS (start|ok) voice=(\S+)", line)
                if not match:
                    continue
                typ, voice = match.groups()
                stamp = line[:23]
                identity = (stamp, typ, voice)
                if identity in timestamps:
                    continue
                timestamps.add(identity)
                if typ == "ok":
                    completed[day, voice] += 1
                    continue
                started[day, voice] += 1
                model, amount = re.search(r"model=(\S+) chars=(\d+)", line).groups()
                chars[day] += int(amount)
                at = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S,%f").replace(tzinfo=msk)
                receipts.append(dict(source="biblia_bot", provider="elevenlabs", model=model,
                                     kind="prayer_speech", prompt=int(amount), at=at.timestamp(),
                                     request_id=f"ru-tts-log/{stamp}/{voice}"))
    if (started != completed or len(receipts) != 61 or sum(chars.values()) != 144959
            or sum(v for (d,_),v in started.items() if d == "2026-12-05") != 14
            or chars["2026-12-05"] != 34298):
        raise RuntimeError("Журналы расходятся со сверкой ElevenLabs")
    failures = []
    with (home / "club/log/bot.log").open(errors="replace") as stream:
        for line in stream:
            if not line.startswith("2026-12-05 "):
                continue
            match = re.search(r"DeepSeek (\S+) unavailable: EmptyCompletion", line)
            if match:
                at = datetime.strptime(line[:23], "%Y-%m-%d %H:%M:%S,%f").replace(tzinfo=msk)
                failures.append(dict(source="club_db", provider="deepseek", model=match[1],
                                     kind="empty_completion", unresolved=True, at=at.timestamp(),
                                     request_id=f"club-empty-log/{len(failures)}/{at.isoformat()}"))
    if len(failures) != 180:
        raise RuntimeError("Число пустых ответов расходится со сверкой клуба")
    for item in receipts + failures:
        if not record(**item):
            raise RuntimeError("Не удалось записать событие")
    print(f"Озвучки: {len(receipts)}. Попытки без usage: {len(failures)}.")


if __name__ == "__main__":
    recover()
