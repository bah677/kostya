"""Render the standalone prayer cut using its local shot list, titles and audio."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FPS = 25
WIDTH = 1080
HEIGHT = 1920


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", *map(str, args)],
                   check=True, cwd=ROOT)


def main():
    edit = json.loads((ROOT / "edit.json").read_text())
    shots = edit["shots"]
    with tempfile.TemporaryDirectory(prefix="prayer-cut-") as work:
        work = Path(work)
        segments = []
        for i, shot in enumerate(shots):
            first = round(shot["start"] * FPS)
            end = shots[i + 1]["start"] if i + 1 < len(shots) else edit["duration"]
            length = round(end * FPS) - first
            if length <= 0:
                raise ValueError(f"Invalid shot duration at {first / FPS}s")
            # Crop before resize so portrait and landscape inserts fill the same gate.
            filters = ["setsar=1", "crop=min(iw\\,ih*9/16):min(ih\\,iw*16/9)",
                       f"fps={FPS}"]
            if shot.get("push"):
                zoom = shot["push"]
                filters.extend(["scale=1566:2784",
                    f"zoompan=z='1+{zoom}*on/{length}':x='iw/2-iw/zoom/2':"
                    f"y='ih/2-ih/zoom/2':d=1:s={WIDTH}x{HEIGHT}:fps={FPS}"])
            else:
                filters.append(f"scale={WIDTH}:{HEIGHT}")
            warmth = shot["warmth"]
            filters.extend(["eq=contrast=1.065:saturation=0.94:brightness=0.008",
                            f"colorbalance=rm={warmth}:bm={-warmth*0.8}:pl=1", "setsar=1"])
            # Give libass the master clock, then return the segment to zero-based PTS.
            graph = (f"[0:v]{','.join(filters)}[picture];"
                     "[picture][1:v]overlay=0:0:format=yuv420,"
                     f"setpts=PTS+{first}/({FPS}*TB),"
                     "ass=captions.ass:fontsdir=assets/fonts,"
                     f"setpts=N/({FPS}*TB),format=yuv420p[out]")
            segment = work / f"{i:02}.mp4"
            ffmpeg("-filter_complex_threads", 2, "-ss", shot["in"], "-threads", 2,
                   "-i", f"assets/{shot['pexels']}.mp4", "-i", "assets/shade.png",
                   "-filter_complex", graph, "-map", "[out]", "-an", "-frames:v", length,
                   "-c:v", "libx264", "-threads", 3, "-preset", "veryfast", "-crf", 18,
                   "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                   "-video_track_timescale", 25000, segment)
            count = int(subprocess.check_output(["ffprobe", "-v", "error", "-select_streams",
                        "v:0", "-show_entries", "stream=nb_frames", "-of", "csv=p=0", segment]))
            if count != length:
                raise RuntimeError(f"Shot {i + 1} has {count} frames, expected {length}")
            segments.append(segment)
            print(f"{i + 1}/{len(shots)}  {shot['description']}", flush=True)
        listing = work / "segments.ffconcat"
        listing.write_text("".join(f"file '{p.name}'\n" for p in segments))
        # The night render already contains the approved AAC mix.
        candidate = ROOT / ".forgiveness.rendering.mp4"
        ffmpeg("-f", "concat", "-safe", 1, "-i", listing, "-i", "assets/prayer.m4a",
               "-map", "0:v:0", "-map", "1:a:0", "-c", "copy", "-movflags", "+faststart",
               candidate)
        candidate.replace(ROOT / "forgiveness_v3.mp4")


if __name__ == "__main__":
    main()
