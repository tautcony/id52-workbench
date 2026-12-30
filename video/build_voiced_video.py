"""Mux Manim-rendered video with timestamped TTS voiceover WAVs and burned-in SRT subtitles.

Run after `video/generate_tts.py` and `manim ... video/id52_intro.py ID52Intro`:
    build/video/.venv/bin/python video/build_voiced_video.py
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TTS_DIR = REPO_ROOT / "build" / "video" / "tts"
VIDEO_SEARCH_ROOT = REPO_ROOT / "build" / "video" / "media" / "videos" / "id52_intro"
OUT_WAV = TTS_DIR / "voiceover_track.wav"
OUT_SRT = TTS_DIR / "subtitles.srt"
OUT_MP4 = REPO_ROOT / "build" / "video" / "ID52Intro_voiced.mp4"


def resolve_video_in(explicit: Path | None = None) -> Path:
    if explicit is not None:
        if not explicit.exists():
            raise FileNotFoundError(f"Video not found: {explicit}")
        return explicit
    candidates = sorted(
        VIDEO_SEARCH_ROOT.glob("*/ID52Intro.mp4"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        raise FileNotFoundError(f"No rendered ID52Intro.mp4 found under {VIDEO_SEARCH_ROOT}")
    return candidates[0]


def split_cn_clauses(text: str, max_len: int = 26) -> list[str]:
    """Split a Chinese sentence along natural punctuation into readable subtitle chunks."""
    parts = [p for p in re.split(r"(?<=[，。：——；])", text) if p.strip()]
    chunks: list[str] = []
    cur = ""
    for p in parts:
        p = p.strip()
        if not cur:
            cur = p
        elif len(cur) + len(p) <= max_len:
            cur += p
        else:
            chunks.append(cur.rstrip("，。：——；"))
            cur = p
    if cur:
        chunks.append(cur.rstrip("，。：——；"))
    return chunks or [text]


def fmt_srt_time(sec: float) -> str:
    ms = int(round(max(0.0, sec) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def build_srt(sync_events: list[dict]) -> None:
    lines: list[str] = []
    idx = 1
    for ev in sync_events:
        chunks = split_cn_clauses(ev["subtitle"])
        total_chars = max(1, sum(len(c) for c in chunks))
        t_cur = float(ev["start"])
        span = float(ev["audio_end"]) - float(ev["start"])
        for i, chunk in enumerate(chunks):
            dur = span * (len(chunk) / total_chars)
            t_end = float(ev["audio_end"]) if i == len(chunks) - 1 else t_cur + dur
            lines.append(f"{idx}\n{fmt_srt_time(t_cur)} --> {fmt_srt_time(t_end)}\n{chunk}\n")
            idx += 1
            t_cur = t_end
    OUT_SRT.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {idx - 1} subtitle cues -> {OUT_SRT}")


def build_audio_track(sync_events: list[dict], total_duration: float) -> None:
    inputs: list[str] = []
    filters: list[str] = []
    mix_labels: list[str] = []
    for i, ev in enumerate(sync_events):
        wav = REPO_ROOT / ev["audio"]
        delay_ms = int(round(float(ev["start"]) * 1000))
        inputs.extend(["-i", str(wav)])
        lbl = f"a{i}"
        filters.append(f"[{i}:a]adelay={delay_ms}|{delay_ms},volume=1.0[{lbl}]")
        mix_labels.append(f"[{lbl}]")

    n = len(sync_events)
    filters.append(
        f"{''.join(mix_labels)}amix=inputs={n}:duration=longest:normalize=0,"
        f"apad=whole_dur={total_duration:.3f},atrim=0:{total_duration:.3f}[out]"
    )
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        *inputs,
        "-filter_complex", ";".join(filters),
        "-map", "[out]",
        "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le",
        str(OUT_WAV),
    ]
    subprocess.run(cmd, check=True)
    print(f"Mixed {n} narration clips -> {OUT_WAV}")


def ffprobe_duration(path: Path) -> float:
    return float(
        subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            text=True,
        ).strip()
    )


def mux_final(video_in: Path) -> None:
    # Mux lossless H.264 video + normalized AAC voiceover + soft SRT track (Homebrew ffmpeg has no libass).
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-i", str(video_in),
            "-i", str(OUT_WAV),
            "-i", str(OUT_SRT),
            "-map", "0:v:0", "-map", "1:a:0", "-map", "2:s:0",
            "-c:v", "copy",
            "-c:a", "aac", "-b:a", "192k",
            "-c:s", "mov_text", "-metadata:s:s:0", "language=chi",
            str(OUT_MP4),
        ],
        check=True,
    )
    dur = ffprobe_duration(OUT_MP4)
    size_mb = OUT_MP4.stat().st_size / (1024 * 1024)
    print(f"Final voiced video ready: {OUT_MP4} ({dur:.2f}s, {size_mb:.2f} MiB)")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", type=Path, default=None, help="Explicit Manim-rendered ID52Intro.mp4 path")
    args = parser.parse_args()

    sync_path = TTS_DIR / "timeline_sync.json"
    if not sync_path.exists():
        raise FileNotFoundError(f"Missing {sync_path} — render Manim first!")
    sync_events = json.loads(sync_path.read_text(encoding="utf-8"))
    video_in = resolve_video_in(args.video)
    video_dur = ffprobe_duration(video_in)
    expected_end = float(sync_events[-1]["end"]) if sync_events else 0.0
    print(f"Using video: {video_in} ({video_dur:.2f}s; timeline_sync end={expected_end:.2f}s)")
    if abs(video_dur - expected_end) > 5.0:
        raise RuntimeError(
            f"Video duration ({video_dur:.2f}s) mismatches timeline_sync.json ({expected_end:.2f}s). "
            "Re-render Manim with the current manifest.json before muxing."
        )
    build_srt(sync_events)
    build_audio_track(sync_events, video_dur)
    mux_final(video_in)


if __name__ == "__main__":
    main()
