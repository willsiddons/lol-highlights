"""Phase 2 — Slice video clips around game events using ffmpeg stream copy.

Accepts the event JSON produced by parse_replay.py plus a path to the
rendered replay video. Outputs individual clip files and a clip manifest.

Usage:
    python extract_clips.py events.json video.mp4 [--clips-dir clips/] [--out manifest.json]
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

import config


# ── Clip directory management ────────────────────────────────────────


def prepare_clips_dir(clips_dir: Path) -> Path:
    """Ensure clips directory exists and is empty."""
    clips_dir.mkdir(parents=True, exist_ok=True)
    for f in clips_dir.glob("*.mp4"):
        f.unlink()
    return clips_dir


# ── Overlap merging ──────────────────────────────────────────────────


def merge_overlapping(events: list[dict]) -> list[dict]:
    """Merge events whose clip windows overlap or fall within DEDUP_WINDOW_SECONDS.

    Each merged group keeps the highest-priority event's metadata but
    expands the clip window to cover all grouped events.
    """
    if not events:
        return []

    PRIORITY = {
        "penta_kill": 10, "quadra_kill": 9, "triple_kill": 8,
        "double_kill": 7, "kill": 5,
    }

    sorted_events = sorted(events, key=lambda e: e["clipStartSec"])
    merged = []
    current = dict(sorted_events[0])
    current["eventCount"] = 1
    current["sortTimestampSec"] = current["timestampSec"]

    for event in sorted_events[1:]:
        # Events overlap if the next clip starts before current clip ends + dedup window
        if event["clipStartSec"] <= current["clipEndSec"] + config.DEDUP_WINDOW_SECONDS:
            prev_count = current["eventCount"]
            earliest_ts = current["sortTimestampSec"]
            # Expand window
            current["clipEndSec"] = max(current["clipEndSec"], event["clipEndSec"])
            # Keep higher-priority event metadata
            if PRIORITY.get(event["type"], 0) > PRIORITY.get(current["type"], 0):
                best = dict(event)
                best["clipStartSec"] = current["clipStartSec"]
                best["clipEndSec"] = current["clipEndSec"]
                current = best
            current["eventCount"] = prev_count + 1
            current["sortTimestampSec"] = earliest_ts  # always the group's earliest
        else:
            merged.append(current)
            current = dict(event)
            current["eventCount"] = 1
            current["sortTimestampSec"] = current["timestampSec"]

    merged.append(current)
    return merged


# ── Clip duration clamping ───────────────────────────────────────────


def clamp_clip_duration(events: list[dict]) -> list[dict]:
    """Clamp clips to their duration cap, trimmed symmetrically around the event.

    Multi-event merged clips get MAX_CLIP_SECONDS; single-event clips get
    MAX_SINGLE_CLIP_SECONDS. The key moment stays centred rather than
    losing the tail.
    """
    for event in events:
        is_multi = event.get("eventCount", 1) > 1
        max_dur = config.MAX_CLIP_SECONDS if is_multi else config.MAX_SINGLE_CLIP_SECONDS
        duration = event["clipEndSec"] - event["clipStartSec"]
        if duration > max_dur:
            center = event["timestampSec"]
            half = max_dur / 2
            event["clipStartSec"] = round(max(0.0, center - half), 2)
            event["clipEndSec"] = round(center + half, 2)
    return events


# ── ffmpeg clip extraction ───────────────────────────────────────────


def _probe_duration(video_path: Path) -> float:
    """Get video duration in seconds via ffprobe."""
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(video_path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {result.stderr.strip()}")
    return float(result.stdout.strip())


def extract_clip(video_path: Path, start_sec: float, end_sec: float,
                 output_path: Path, video_duration: float) -> bool:
    """Extract a single clip using ffmpeg stream copy (no re-encode).

    Uses -ss before -i for fast seeking, then -t for duration.
    Returns True on success.
    """
    # Clamp to video bounds
    start_sec = max(0, start_sec)
    end_sec = min(end_sec, video_duration)
    duration = end_sec - start_sec

    if duration <= 0:
        return False

    cmd = [
        "ffmpeg", "-y",
        "-ss", f"{start_sec:.3f}",
        "-i", str(video_path),
        "-t", f"{duration:.3f}",
        "-c", "copy",
        "-avoid_negative_ts", "make_zero",
        str(output_path),
    ]

    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"Warning: ffmpeg failed for {output_path.name}: {result.stderr.strip()[:200]}",
              file=sys.stderr)
        return False

    return output_path.exists() and output_path.stat().st_size > 0


# ── Manifest building ───────────────────────────────────────────────


def build_manifest(events: list[dict], clips_dir: Path,
                   video_path: Path, game_length_sec: float = 0) -> list[dict]:
    """Build clip manifest entries with file paths and durations."""
    manifest = []
    for i, event in enumerate(events):
        clip_name = f"clip_{i:03d}_{event['type']}.mp4"
        clip_path = clips_dir / clip_name
        duration = round(event["clipEndSec"] - event["clipStartSec"], 2)

        ts = event.get("timestampSec", 0)
        game_time_ratio = round(ts / game_length_sec, 4) if game_length_sec > 0 else 0.5
        entry = {
            "index": i,
            "file": str(clip_path),
            "filename": clip_name,
            "type": event["type"],
            "timestampSec": ts,
            "gameTimeRatio": game_time_ratio,
            "clipStartSec": event["clipStartSec"],
            "clipEndSec": event["clipEndSec"],
            "durationSec": duration,
            "source": str(video_path),
        }

        # Carry forward any extra event metadata
        for key in ("killerId", "victimId", "multiKillLength", "assistCount",
                    "shutdownBounty", "eventCount", "sortTimestampSec",
                    "monsterType", "monsterSubType", "killerTeamId", "teamId"):
            if key in event:
                entry[key] = event[key]

        manifest.append(entry)
    return manifest


# ── Main pipeline ────────────────────────────────────────────────────


def run(events_path: Path, video_path: Path,
        clips_dir: Path = Path("clips"),
        ) -> list[dict]:
    """Full Phase 2 pipeline: events + video → clips + manifest."""
    # Load events
    with open(events_path, encoding="utf-8") as f:
        data = json.load(f)

    events = data.get("events", data) if isinstance(data, dict) else data
    game_length_sec = data.get("gameLengthSec", 0) if isinstance(data, dict) else 0
    if not events:
        print("No events to extract.", file=sys.stderr)
        return []

    # Validate video exists
    if not video_path.exists():
        print(f"Error: video not found: {video_path}", file=sys.stderr)
        sys.exit(1)

    # Probe video duration
    video_duration = _probe_duration(video_path)

    # Merge overlapping clips, then enforce per-clip duration cap
    merged = merge_overlapping(events)
    merged = clamp_clip_duration(merged)

    # Prepare output directory
    prepare_clips_dir(clips_dir)

    # Build manifest
    manifest = build_manifest(merged, clips_dir, video_path, game_length_sec)

    # Extract each clip
    extracted = []
    for entry in manifest:
        ok = extract_clip(
            video_path,
            entry["clipStartSec"],
            entry["clipEndSec"],
            Path(entry["file"]),
            video_duration,
        )
        if ok:
            extracted.append(entry)
            print(f"  [{entry['index']:03d}] {entry['type']:15s} "
                  f"{entry['clipStartSec']:7.1f}s → {entry['clipEndSec']:7.1f}s  "
                  f"({entry['durationSec']:.1f}s)")
        else:
            print(f"  [{entry['index']:03d}] SKIPPED {entry['type']}", file=sys.stderr)

    return extracted


def main():
    parser = argparse.ArgumentParser(description="Extract video clips from events")
    parser.add_argument("events", type=Path, help="Event JSON from parse_replay.py")
    parser.add_argument("video", type=Path, help="Rendered replay video file")
    parser.add_argument("--clips-dir", type=Path, default=Path("clips"),
                        help="Output directory for clips (default: clips/)")
    parser.add_argument("--out", "-o", type=Path, help="Output manifest JSON path")
    args = parser.parse_args()

    print(f"Extracting clips from {args.video}...")
    manifest = run(args.events, args.video, args.clips_dir)

    output = json.dumps(manifest, indent=2)
    if args.out:
        args.out.write_text(output, encoding="utf-8")
        print(f"\nWrote {len(manifest)} clips → {args.out}")
    else:
        out_path = args.clips_dir / "manifest.json"
        out_path.write_text(output, encoding="utf-8")
        print(f"\nWrote {len(manifest)} clips → {out_path}")


if __name__ == "__main__":
    main()
