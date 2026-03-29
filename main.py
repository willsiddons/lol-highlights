"""Phase 7 — Orchestrator: run the full highlights pipeline end to end.

Accepts a session folder containing .rofl replay files and rendered
video files, then runs phases 1-6 in sequence. Caches parsed replays
by filename hash to skip re-processing.

Usage:
    python main.py --session <folder> [--player NAME] [--platform NA1]
                   [--order score|chrono] [--skip-ui] [--out output.mp4]
"""

import argparse
import hashlib
import json
import logging
import sys
from pathlib import Path

# Suppress ConnectionResetError spam from Gradio's asyncio on Windows.
# The ProactorEventLoop fires these harmlessly when a browser tab closes.
logging.getLogger("asyncio").addFilter(
    type("_NoConnReset", (logging.Filter,), {
        "filter": staticmethod(lambda r: not (
            r.exc_info and isinstance(r.exc_info[1], ConnectionResetError)
        ))
    })()
)

import config


# ── Cache ────────────────────────────────────────────────────────────

CACHE_DIR = Path(".cache")


def _file_hash(path: Path) -> str:
    """Fast hash of filename + size + mtime for cache keys."""
    stat = path.stat()
    key = f"{path.name}:{stat.st_size}:{stat.st_mtime_ns}"
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def _cached_events(rofl_path: Path) -> Path | None:
    """Return cached events JSON path if it exists."""
    cache_file = CACHE_DIR / f"{_file_hash(rofl_path)}_events.json"
    if cache_file.exists():
        return cache_file
    return None


def _save_cache(rofl_path: Path, events_data: dict) -> Path:
    """Save parsed events to cache."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = CACHE_DIR / f"{_file_hash(rofl_path)}_events.json"
    cache_file.write_text(json.dumps(events_data, indent=2), encoding="utf-8")
    return cache_file


# ── Discovery ────────────────────────────────────────────────────────


def find_session_files(session_dir: Path) -> list[tuple[Path, Path]]:
    """Find .rofl + video pairs in session folder.

    Expects either:
    - Matching filenames: game1.rofl + game1.mp4
    - Or a single video file for all replays
    """
    rofls = sorted(session_dir.glob("*.rofl"))
    videos = sorted(session_dir.glob("*.mp4")) + sorted(session_dir.glob("*.mkv"))

    if not rofls:
        print(f"No .rofl files found in {session_dir}", file=sys.stderr)
        sys.exit(1)

    if not videos:
        print(f"No video files found in {session_dir}", file=sys.stderr)
        sys.exit(1)

    pairs = []
    if len(videos) == 1:
        # Single video for all replays
        for rofl in rofls:
            pairs.append((rofl, videos[0]))
    else:
        # Match by stem
        video_map = {v.stem: v for v in videos}
        for rofl in rofls:
            video = video_map.get(rofl.stem)
            if video:
                pairs.append((rofl, video))
            else:
                print(f"  Warning: no matching video for {rofl.name}", file=sys.stderr)

    return pairs


# ── Pipeline ─────────────────────────────────────────────────────────


def run(session_dir: Path, player_name: str | None = None,
        platform: str = "NA1", order: str = "chrono",
        skip_ui: bool = False, output_path: Path | None = None):
    """Run the full pipeline on a session folder."""

    # Late imports to avoid loading heavy deps until needed
    import parse_replay
    import extract_clips
    import concat
    import crop

    clips_dir = session_dir / "clips"
    all_events = []

    # ── Phase 1: Parse replays ───────────────────────────────────
    print("=" * 60)
    print("Phase 1 — Parsing replays")
    print("=" * 60)

    pairs = find_session_files(session_dir)

    for rofl_path, video_path in pairs:
        cached = _cached_events(rofl_path)
        if cached:
            print(f"  [cached] {rofl_path.name}")
            with open(cached, encoding="utf-8") as f:
                events_data = json.load(f)
        else:
            print(f"  Parsing {rofl_path.name}...")
            events_data = parse_replay.run(rofl_path, player_name=player_name,
                                           platform=platform)
            _save_cache(rofl_path, events_data)

        events_data["_video"] = str(video_path)
        all_events.append(events_data)

    # ── Phase 2: Extract clips ───────────────────────────────────
    print()
    print("=" * 60)
    print("Phase 2 — Extracting clips")
    print("=" * 60)

    all_manifests = []
    for events_data in all_events:
        events = events_data.get("events", [])
        video_path = Path(events_data["_video"])

        if not events:
            print(f"  No events for {video_path.name}, skipping.")
            continue

        # Write temp events file
        events_file = clips_dir / f"events_{video_path.stem}.json"
        clips_dir.mkdir(parents=True, exist_ok=True)
        events_file.write_text(json.dumps(events_data, indent=2), encoding="utf-8")

        print(f"  Extracting from {video_path.name}...")
        manifest = extract_clips.run(events_file, video_path, clips_dir)
        all_manifests.extend(manifest)

    if not all_manifests:
        print("\nNo clips extracted. Nothing to do.")
        return

    # ── Phase 3: Score clips ─────────────────────────────────────
    print()
    print("=" * 60)
    print("Phase 3 — Scoring clips")
    print("=" * 60)

    import score_clips
    scored = score_clips.score_manifest(all_manifests)

    # Save scored manifest
    scored_path = clips_dir / "scored_manifest.json"
    scored_path.write_text(json.dumps(scored, indent=2), encoding="utf-8")

    above = [c for c in scored if c.get("score", 0) >= config.SCORE_THRESHOLD]
    print(f"\n{len(above)} / {len(scored)} clips above threshold")

    # ── Phase 4: Review UI ───────────────────────────────────────
    if skip_ui:
        print()
        print("=" * 60)
        print("Phase 4 — Skipping UI (auto-approving above threshold)")
        print("=" * 60)
        approved = above
    else:
        print()
        print("=" * 60)
        print("Phase 4 — Review UI")
        print("=" * 60)

        import review_ui
        approved_path = clips_dir / "approved.json"
        app = review_ui.run(scored_path, approved_path)
        print("  Launching review UI... Close the browser tab when done.")
        app.launch(inbrowser=True)

        # After UI closes, load approved list
        if not approved_path.exists():
            print("\nNo approved clips saved. Exiting.")
            return
        with open(approved_path, encoding="utf-8") as f:
            approved = json.load(f)

    if not approved:
        print("\nNo clips approved. Nothing to concatenate.")
        return

    approved_path = clips_dir / "approved.json"
    approved_path.write_text(json.dumps(approved, indent=2), encoding="utf-8")
    print(f"  {len(approved)} clips approved")

    # ── Phase 5: Smart crop ──────────────────────────────────────
    print()
    print("=" * 60)
    print("Phase 5 — Smart 9:16 crop")
    print("=" * 60)

    cropped = crop.run(approved_path, clips_dir)

    if not cropped:
        print("\nCropping failed. Falling back to uncropped clips.")
        cropped = approved

    cropped_path = clips_dir / "cropped_manifest.json"
    cropped_path.write_text(json.dumps(cropped, indent=2), encoding="utf-8")

    # ── Phase 6: Concat ──────────────────────────────────────────
    print()
    print("=" * 60)
    print("Phase 6 — Final assembly")
    print("=" * 60)

    final = concat.run(cropped_path, order=order, output_path=output_path)
    if final:
        print()
        print("=" * 60)
        print(f"Done! → {final}")
        print("=" * 60)
    else:
        print("\nConcat failed.", file=sys.stderr)
        sys.exit(1)


def main():
    parser = argparse.ArgumentParser(
        description="LOL Highlights — full pipeline orchestrator"
    )
    parser.add_argument("--session", "-s", type=Path, required=True,
                        help="Session folder with .rofl + video files")
    parser.add_argument("--player", "-p", help="Player name to focus on")
    parser.add_argument("--platform", default="NA1",
                        help="Platform code for Riot API (default: NA1)")
    parser.add_argument("--order", choices=["score", "chrono"], default="chrono",
                        help="Final clip ordering (default: score)")
    parser.add_argument("--skip-ui", action="store_true",
                        help="Auto-approve clips above score threshold")
    parser.add_argument("--out", "-o", type=Path, help="Output video path")
    args = parser.parse_args()

    if not args.session.is_dir():
        print(f"Error: {args.session} is not a directory", file=sys.stderr)
        sys.exit(1)

    run(args.session, player_name=args.player, platform=args.platform,
        order=args.order, skip_ui=args.skip_ui, output_path=args.out)


if __name__ == "__main__":
    main()
