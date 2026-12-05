"""Build the portrait prayer story from its own narration, title and mixed audio."""

import asyncio
import json
import logging
import math
import subprocess
import tempfile
from pathlib import Path

import httpx

from youtube_prayer.compose import deepseek_complete
from youtube_prayer.metadata import _parse_json_obj
from youtube_prayer.stock_broll import _fetch_capped, _pexels_key, _PEXELS_SEARCH
from youtube_shorts.story_titles import ASSETS, timed_phrases, write_titles

log = logging.getLogger(__name__)
FPS = 25
DIRECTOR = """Ты режиссёр короткометражного фильма к молитве. Для каждого пронумерованного
отрезка предложи один поисковый запрос на английском для реального вертикального видео Pexels
и более простой альтернативный запрос. Придумай единый бытовой сюжет по теме конкретной молитвы:
первая сцена сразу показывает ситуацию, повторяющийся предмет связывает планы, действие разрешается
в финале. Чередуй общие планы, лица и предметные детали. Ищи наблюдаемое движение. Для одного героя
сохраняй возраст, одежду и место; предпочитай руки, ракурсы со спины и одной съёмочной серии.
Показывай одних и тех же людей или предметные детали. На призыве в конце продолжай
развязку истории. Избегай текста в кадре, абстрактных слов и случайных пейзажей. Не добавляй сцен.
Ответ только JSON: {"shots":[{"query":"3-7 search words","alternate":"2-4 words"}]}.
Порядок и число строк должны точно соответствовать отрезкам."""


def shot_beats(cues, duration):
    beats = [{"start": 0.0, "phrase": ""}]
    for start, _, text in cues:
        if start - beats[-1]["start"] >= 4.7 and duration - start >= 2.7:
            beats.append({"start": round(start * FPS) / FPS, "phrase": ""})
        beats[-1]["phrase"] = (beats[-1]["phrase"] + " " + text).strip()
    return beats


async def plan_queries(topic, beats):
    prompt = topic + "\n" + "\n".join(f"{i + 1}. {b['phrase']}" for i, b in enumerate(beats))
    for _ in range(2):
        raw, _finish = await deepseek_complete(
            DIRECTOR, prompt, max_tokens=3000, thinking="disabled", request_kind="yt_shorts_story"
        )
        try:
            rows = _parse_json_obj(raw or "")["shots"]
            if len(rows) == len(beats) and all(
                isinstance(row, dict)
                and all(
                    isinstance(row.get(k), str) and row[k].strip() for k in ("query", "alternate")
                )
                for row in rows
            ):
                return rows
        except (ValueError, KeyError, TypeError):
            pass
    raise RuntimeError("Не получен полный монтажный план для молитвы")


def clip_duration(path):
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=duration",
            "-of",
            "csv=p=0",
            path,
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    try:
        return float(result.stdout.strip())
    except ValueError:
        return 0.0


def eligible_files(video):
    files = [
        f
        for f in video.get("video_files", ())
        if f.get("file_type") == "video/mp4"
        and f.get("link")
        and 540 <= (f.get("width") or 0) <= 1440
        and (f.get("height") or 0) > f["width"]
    ]
    return sorted(files, key=lambda f: abs(f["width"] - 1080))[:2]


async def search_clips(client, key, query, needed):
    try:
        response = await client.get(
            _PEXELS_SEARCH,
            headers={"Authorization": key},
            params={"query": query, "per_page": 12, "orientation": "portrait"},
        )
        response.raise_for_status()
        return [
            v
            for v in response.json().get("videos", [])
            if v.get("duration", 0) >= needed and eligible_files(v)
        ]
    except (httpx.HTTPError, ValueError) as err:
        log.warning("Story stock search %r: %s", query, err)
        return []


async def shortlist(topic, beats, pools):
    """Review what the stock search actually returned before downloading footage."""
    catalogue = []
    for beat, pool in zip(beats, pools):
        choices = []
        for v in pool:
            slug = v["url"].rstrip("/").rsplit("/", 1)[-1]
            choices.append([v["id"], slug, v["user"]["id"]])
        catalogue.append([beat["phrase"], choices])
    prompt = """Ты монтажёр. Выбери реальные дубли по описаниям, не по предполагаемому
поисковому запросу. Строка содержит слова молитвы, затем варианты [ID, описание, автор].
Предпочти правдоподобный связный сюжет, подходящие эмоции, повторяющуюся героиню,
предмет и съёмочную серию. Уместная деталь лучше несвязанного лица. Отбрасывай рекламу,
косметику, съёмку продуктов и неуместные сцены. Для призыва в финале продолжи развязку.
Для каждого отрезка верни до трёх подходящих ID в порядке предпочтения; если всё мимо,
верни пустой список. Не повторяй основной ID подряд. Формат JSON {"choices":[[ID,ID],[],...]}."""
    raw, _ = await deepseek_complete(
        prompt,
        topic + "\n" + json.dumps(catalogue, ensure_ascii=False),
        max_tokens=1600,
        thinking="disabled",
        request_kind="yt_shorts_stock_pick",
    )
    try:
        preferred = _parse_json_obj(raw or "")["choices"]
        if len(preferred) == len(pools) and all(isinstance(row, list) for row in preferred):
            return [
                [v for vid in row for v in pool if v["id"] == vid]
                for row, pool in zip(preferred, pools)
            ]
    except (ValueError, KeyError, TypeError):
        pass
    return pools


async def download_take(client, folder, pool, seen, needed, query):
    for video in pool:
        if video["id"] in seen:
            continue
        path = folder / f"{video['id']}.mp4"
        for variant in eligible_files(video):
            size = await _fetch_capped(client, variant["link"], path, max_bytes=60 * 1024 * 1024)
            if not size:
                continue
            length = await asyncio.to_thread(clip_duration, path)
            if length >= needed + 0.12:
                return dict(
                    pexels=video["id"],
                    source=video["url"],
                    author=video["user"]["id"],
                    query=query,
                    offset=round(min(4, (length - needed) * 0.35), 2),
                )
    return None


async def select_shots(folder, topic, beats, queries, duration):
    key = _pexels_key()
    if not key:
        raise RuntimeError("Не настроен Pexels для сюжетного монтажа")
    seen, shots = set(), []
    lengths = [b["start"] - a["start"] for a, b in zip(beats, beats[1:])]
    lengths.append(duration - beats[-1]["start"])
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(45, connect=12), follow_redirects=True
    ) as client:
        pools = [
            await search_clips(client, key, query["query"], length)
            for query, length in zip(queries, lengths)
        ]
        ranked = await shortlist(topic, beats, pools)
        missing = [i for i, row in enumerate(ranked) if not row]
        alternate = {}
        if missing:
            extra = [
                await search_clips(client, key, queries[i]["alternate"], lengths[i])
                for i in missing
            ]
            picks = await shortlist(topic, [beats[i] for i in missing], extra)
            alternate = dict(zip(missing, zip(picks, extra)))
        for i, (beat, query, needed) in enumerate(zip(beats, queries, lengths)):
            chosen = None
            for primary, q in ((True, query["query"]), (False, query["alternate"])):
                if primary:
                    pool = ranked[i]
                elif i in alternate:
                    best, candidates = alternate[i]
                    pool = best or candidates
                else:
                    pool = await search_clips(client, key, q, needed)
                chosen = await download_take(client, folder, pool, seen, needed, q)
                if chosen:
                    break
            if not chosen:
                for earlier in reversed(shots[:-1]):
                    path = folder / f"{earlier['pexels']}.mp4"
                    length = await asyncio.to_thread(clip_duration, path)
                    if length >= needed + 0.12:
                        chosen = {**earlier, "offset": round(max(0, length - needed - 0.12), 2)}
                        break
            if not chosen:
                # The opening can borrow an unused insert from the nearest planned scene.
                for j in sorted(range(len(ranked)), key=lambda j: abs(j - i)):
                    pool = [v for v in ranked[j] if v.get("duration", 0) >= needed]
                    chosen = await download_take(
                        client, folder, pool, seen, needed, queries[j]["query"]
                    )
                    if chosen:
                        break
            if not chosen:
                raise RuntimeError(f"Нет подходящего видео для сцены {i + 1}: {query['query']}")
            seen.add(chosen["pexels"])
            shots.append({**chosen, **beat})
    return shots


def ffmpeg(cwd, *args):
    subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-y", *map(str, args)],
        cwd=cwd,
        check=True,
        timeout=600,
    )


def render_scenes(work, shots, audio, duration, out):
    with tempfile.TemporaryDirectory(dir=work, prefix="broll_segments_") as tmp:
        segments = []
        for i, shot in enumerate(shots):
            first = round(shot["start"] * FPS)
            end = (
                round(shots[i + 1]["start"] * FPS)
                if i + 1 < len(shots)
                else math.ceil(duration * FPS)
            )
            frames = end - first
            filters = ["setsar=1", "crop=min(iw\\,ih*9/16):min(ih\\,iw*16/9)", "fps=25"]
            if i % 4 == 2:
                filters.extend(
                    [
                        "scale=1566:2784",
                        f"zoompan=z='1+.035*on/{frames}':"
                        "x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':d=1:s=1080x1920:fps=25",
                    ]
                )
            else:
                filters.append("scale=1080:1920")
            warmth = -0.012 + 0.039 * i / max(1, len(shots) - 1)
            filters.extend(
                [
                    "eq=contrast=1.065:saturation=0.94:brightness=0.008",
                    f"colorbalance=rm={warmth}:bm={-0.8 * warmth}:pl=1",
                    "setsar=1",
                ]
            )
            graph = (
                f"[0:v]{','.join(filters)}[picture];[picture][1:v]overlay=0:0:format=yuv420,"
                f"setpts=PTS+{first}/(25*TB),ass=story.ass:fontsdir={ASSETS / 'fonts'},"
                "setpts=N/(25*TB),format=yuv420p[out]"
            )
            segment = Path(tmp) / f"{i:03}.mp4"
            ffmpeg(
                work,
                "-filter_complex_threads",
                2,
                "-ss",
                shot["offset"],
                "-threads",
                2,
                "-i",
                f"broll_story/{shot['pexels']}.mp4",
                "-i",
                ASSETS / "shade.png",
                "-filter_complex",
                graph,
                "-map",
                "[out]",
                "-an",
                "-frames:v",
                frames,
                "-c:v",
                "libx264",
                "-threads",
                3,
                "-preset",
                "veryfast",
                "-crf",
                18,
                "-colorspace",
                "bt709",
                "-color_primaries",
                "bt709",
                "-color_trc",
                "bt709",
                "-video_track_timescale",
                25000,
                segment,
            )
            if abs(clip_duration(segment) - frames / FPS) > 0.005:
                raise RuntimeError(f"Неполная сцена {i + 1} в сюжетном монтаже")
            segments.append(segment)
        listing = Path(tmp) / "scenes.ffconcat"
        listing.write_text("".join(f"file '{p.name}'\n" for p in segments))
        candidate = Path(tmp) / "short.mp4"
        ffmpeg(
            work,
            "-f",
            "concat",
            "-safe",
            1,
            "-i",
            listing,
            "-i",
            audio,
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            candidate,
        )
        candidate.replace(out)


async def render_story_short(work_dir, *, title, topic, spoken, word_timings, audio, duration, out):
    work = work_dir.resolve()
    folder = work / "broll_story"
    folder.mkdir(exist_ok=True)
    cues = timed_phrases(word_timings, spoken, duration)
    if not cues:
        raise ValueError("Нет фраз для сюжетного монтажа")
    beats = shot_beats(cues, duration)
    queries = await plan_queries(topic, beats)
    shots = await select_shots(folder, topic, beats, queries, duration)
    (work / "story_edit.json").write_text(
        json.dumps(
            {"mode": "story_v3", "title": title, "duration": duration, "shots": shots},
            ensure_ascii=False,
            indent=2,
        )
    )
    write_titles(work / "story.ass", title, cues, math.ceil(duration * FPS) / FPS)
    await asyncio.to_thread(render_scenes, work, shots, audio.resolve(), duration, out.resolve())
    return folder / f"{shots[0]['pexels']}.mp4"
