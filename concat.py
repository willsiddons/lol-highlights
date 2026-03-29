"""Phase 6 — Concatenate approved clips into a final highlight reel.

Orders clips by score or chronology, trims to fit MAX_OUTPUT_SECONDS,
and concatenates via ffmpeg concat demuxer.

Usage:
    python concat.py approved.json [--order score|chrono] [--out output.mp4]
"""

import argparse
import json
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import config


# ── Ordering ─────────────────────────────────────────────────────────


def order_clips(clips: list[dict], order: str = "chrono") -> list[dict]:
    """Order clips by chronology (game time) or score (descending)."""
    if order == "score":
        return sorted(clips, key=lambda c: c.get("score", 0), reverse=True)
    return sorted(clips, key=lambda c: c.get("sortTimestampSec", c.get("timestampSec", 0)))


# ── Duration trimming ────────────────────────────────────────────────


def _probe_duration(path: Path) -> float:
    """Get actual file duration via ffprobe."""
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        return 0.0
    try:
        return float(result.stdout.strip())
    except ValueError:
        return 0.0


def trim_to_budget(clips: list[dict], max_seconds: float) -> list[dict]:
    """Select clips that fit within the time budget, preserving order."""
    selected = []
    total = 0.0

    for clip in clips:
        clip_path = Path(clip["file"])
        if not clip_path.exists():
            continue

        duration = _probe_duration(clip_path)
        if duration <= 0:
            continue

        if total + duration > max_seconds:
            continue

        clip["actualDurationSec"] = round(duration, 2)
        selected.append(clip)
        total += duration

    return selected


# ── Concat via demuxer ───────────────────────────────────────────────


def concat_clips(clips: list[dict], output_path: Path) -> bool:
    """Concatenate clips using the ffmpeg concat demuxer (stream copy)."""
    if not clips:
        print("No clips to concatenate.", file=sys.stderr)
        return False

    # Write concat list to a temp file
    with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False,
                                     encoding="utf-8") as f:
        for clip in clips:
            # Escape single quotes in paths for ffmpeg concat format
            safe_path = Path(clip["file"]).resolve().as_posix().replace("'", "'\\''")
            f.write(f"file '{safe_path}'\n")
        concat_list = Path(f.name)

    try:
        cmd = [
            "ffmpeg", "-y",
            "-f", "concat",
            "-safe", "0",
            "-i", str(concat_list),
            "-c", "copy",
            str(output_path),
        ]

        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            print(f"ffmpeg concat failed: {result.stderr.strip()[:300]}", file=sys.stderr)
            return False

        return output_path.exists() and output_path.stat().st_size > 0
    finally:
        concat_list.unlink(missing_ok=True)


# ── Main pipeline ────────────────────────────────────────────────────


def run(approved_path: Path, order: str = "score",
        output_path: Path | None = None) -> Path | None:
    """Full Phase 6 pipeline: approved clips → final highlight reel."""
    with open(approved_path, encoding="utf-8") as f:
        clips = json.load(f)

    if not clips:
        print("No approved clips.", file=sys.stderr)
        return None

    # Order
    ordered = order_clips(clips, order)

    # Trim to budget
    selected = trim_to_budget(ordered, config.MAX_OUTPUT_SECONDS)
    if not selected:
        print("No clips fit within the time budget.", file=sys.stderr)
        return None

    total_duration = sum(c["actualDurationSec"] for c in selected)
    print(f"Selected {len(selected)} clips ({total_duration:.1f}s / "
          f"{config.MAX_OUTPUT_SECONDS}s budget)")

    for c in selected:
        print(f"  {c.get('type', ''):15s} {c['actualDurationSec']:5.1f}s  "
              f"score={c.get('score', 'N/A')}")

    # Output path
    if output_path is None:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        output_path = Path(f"session_highlights_{ts}.mp4")

    # Concat
    print(f"\nConcatenating → {output_path}")
    ok = concat_clips(selected, output_path)
    if ok:
        final_dur = _probe_duration(output_path)
        print(f"Done: {output_path} ({final_dur:.1f}s)")
        return output_path
    else:
        return None


def main():
    parser = argparse.ArgumentParser(description="Concatenate approved clips into highlight reel")
    parser.add_argument("approved", type=Path, help="Approved clips JSON")
    parser.add_argument("--order", choices=["score", "chrono"], default="chrono",
                        help="Clip ordering (default: score)")
    parser.add_argument("--out", "-o", type=Path, help="Output video path")
    args = parser.parse_args()

    result = run(args.approved, args.order, args.out)
    if result is None:
        sys.exit(1)


if __name__ == "__main__":
    main()
