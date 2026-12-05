"""Typeset timed phrases inside the portrait safe area of the approved prayer cut."""

import re
from functools import lru_cache
from pathlib import Path

from PIL import ImageFont

from youtube_prayer.audio_pipeline import cue_chunks_from_words
from youtube_prayer.render import _ass_escape_text, _sec_to_ass_time, subtitle_chunks_full

ASSETS = Path(__file__).with_name("story_assets")
CREAM = r"\1c&HFAF7F1&"
GOLD = r"\1c&H9BCDF6&"
SHADOW = r"\bord1.2\3c&H202023&\3a&H72&\shad2.5\4c&H101014&\4a&H48&\blur0.35"
ACCENTS = {"мир", "сердце", "любовь", "аминь", "простить", "надежда", "вера", "боль"}


def timed_phrases(words, spoken, duration):
    cleaned = [
        (a, b, w.replace("<<", "«").replace(">>", "»"))
        for a, b, w in words or ()
        if re.search(r"\w", w)
    ]
    if cleaned:
        return cue_chunks_from_words(cleaned, words_per_cue=4)
    text = " ".join(w for w in spoken.split() if re.search(r"\w", w))
    return subtitle_chunks_full(text, duration_sec=duration, words_per_cue=4)


@lru_cache(maxsize=64)
def _font(name, size):
    return ImageFont.truetype(str(ASSETS / "fonts" / name), size)


def _fit(text, name, size, width):
    words = text.split()
    while size > 1:
        font = _font(name, size)
        if font.getlength(text) <= width:
            return [text], size, font.getlength(text)
        cuts = [(" ".join(words[:i]), " ".join(words[i:])) for i in range(1, len(words))]
        if cuts:
            pair = min(cuts, key=lambda p: max(font.getlength(s) for s in p))
            longest = max(font.getlength(s) for s in pair)
            if longest <= width:
                return pair, size, longest
        size -= 2
    raise ValueError("Text cannot fit into the Shorts safe area")


def write_titles(path, title, cues, duration):
    events = [(ASSETS / "header.ass").read_text()]

    def event(start, end, tags, body, layer=2):
        events.append(
            f"Dialogue: {layer},{_sec_to_ass_time(start)},{_sec_to_ass_time(end)},"
            f"S,,0,0,0,,{{{tags}}}{body}\n"
        )

    lines, size, width = _fit(title, "Cormorant-Bold.ttf", 110, 790)
    # Pillow measures the em square; libass scales this font to its line height.
    w = min(850, round(width * 0.86) + 60)
    h = 124 if len(lines) == 1 else 235
    x, y = 520 - w // 2, 263
    r = 24
    box = (
        f"m {r} 0 l {w - r} 0 b {w - 10} 0 {w} 10 {w} {r} l {w} {h - r} "
        f"b {w} {h - 10} {w - 10} {h} {w - r} {h} l {r} {h} "
        f"b 10 {h} 0 {h - 10} 0 {h - r} l 0 {r} b 0 10 10 0 {r} 0"
    )
    event(0, duration, rf"\an7\pos({x},{y})\p1\bord0\shad0\1c&H201917&\1a&H54&", box, 1)
    event(
        0,
        duration,
        rf"\an5\pos(520,{y + h // 2 - 13})\fnCormorant\b1\fs{size}" + CREAM + r"\bord0\shad0",
        r"\N".join(_ass_escape_text(line) for line in lines),
    )
    for i, (start, end, phrase) in enumerate(cues):
        lines, size, _ = _fit(phrase, "Montserrat-SemiBold.ttf", 96, 790)
        colored = []
        for line in lines:
            words = []
            for token in line.split():
                value = _ass_escape_text(token)
                if token.strip("«».,…!?;:").lower() in ACCENTS:
                    value = "{" + GOLD + "}" + value + "{" + CREAM + "}"
                words.append(value)
            colored.append(" ".join(words))
        until = min(duration, end + 0.65, cues[i + 1][0] if i + 1 < len(cues) else duration)
        if until > start:
            event(
                start,
                until,
                rf"\an5\pos(520,1440)\fnMontserrat SemiBold\fs{size}"
                + CREAM
                + SHADOW
                + r"\fad(85,75)",
                r"\N".join(colored),
            )
    path.write_text("".join(events), encoding="utf-8")
