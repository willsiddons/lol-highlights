# LOL Highlights

Automatically turns League of Legends replay files into vertical (9:16) YouTube Shorts highlight reels under 60 seconds.

The pipeline parses `.rofl` replay files, extracts clips around key game events (kills, multi-kills, objectives, deaths), scores them with a CLIP vision model, lets you approve/reject via a browser UI, then crops and concatenates the approved clips into a final vertical video.

## Requirements

- Python 3.11+
- [ffmpeg](https://ffmpeg.org/download.html) (must be on PATH)
- A [Riot Games API key](https://developer.riotgames.com/) for fetching event timestamps

### Install Python dependencies

```bash
pip install ffmpeg-python open_clip_torch opencv-python gradio rich
```

## Quick start

### Full pipeline (one command)

```bash
python main.py --session ./my_session --player "YourName" --out highlights.mp4
```

This expects a session folder containing:
- One or more `.rofl` replay files
- Matching `.mp4` video files (recorded gameplay or rendered replays)

Files are matched by name — `game1.rofl` pairs with `game1.mp4`. If there's only one video file, it's used for all replays.

### Headless mode (no review UI)

```bash
python main.py --session ./my_session --player "YourName" --skip-ui --out highlights.mp4
```

Auto-approves all clips scoring above the threshold (default 0.25).

## Running phases individually

Each phase can be run standalone for debugging or custom workflows.

### Phase 1 — Parse replay

```bash
python parse_replay.py game.rofl --player "YourName" --platform NA1 --out events.json
```

Parses the `.rofl` binary, extracts player stats, then fetches the match timeline from the Riot API using the embedded game ID. Outputs a JSON file with timestamped kill, multi-kill, objective, and death events.

**Riot API key:** Set the `RIOT_API_KEY` environment variable or edit `config.py`.

**Supported platforms:** `NA1`, `EUW1`, `EUN1`, `KR`, `BR1`, `JP1`, `LA1`, `LA2`, `OC1`, `TR1`, `RU`, `PH2`, `SG2`, `TH2`, `TW2`, `VN2`

**Regional routing** (in `config.py`): `americas`, `europe`, `asia`, `sea`

### Phase 2 — Extract clips

```bash
python extract_clips.py events.json replay_video.mp4 --clips-dir clips/ --out manifest.json
```

Slices the video into clips around each event using the timing windows from `config.py`. Uses ffmpeg stream copy (no re-encoding). Overlapping clips are merged, keeping the highest-priority event.

### Phase 3 — Score clips

```bash
python score_clips.py clips/manifest.json --out clips/scored_manifest.json
```

Samples 6 frames per clip and scores them with OpenCLIP ViT-B/32. Clips are scored on how much they look like exciting moments (team fights, multikills, outplays) vs boring ones (farming, empty map). Sorted by score descending.

### Phase 4 — Review UI

```bash
python review_ui.py clips/scored_manifest.json --out approved.json --port 7860
```

Opens a Gradio UI in your browser where you can watch each clip and approve or reject it. Click **Save & Finish** when done.

### Phase 5 — Smart vertical crop

```bash
python crop.py approved.json --clips-dir clips/ --out clips/cropped_manifest.json
```

Analyzes each clip to find the center of action (ability effects, champion positions) and applies a 9:16 crop centered on the action. Uses OpenCV for detection and ffmpeg for the crop.

### Phase 6 — Concatenate

```bash
python concat.py approved.json --order score --out highlights.mp4
```

Concatenates approved clips into the final highlight reel, trimmed to fit under 58 seconds. Order by `score` (best clips first) or `chrono` (game timeline order).

## Configuration

All tunable values live in `config.py`:

| Setting | Default | Description |
|---------|---------|-------------|
| `KILL_WINDOW` | (-8, 4) | Seconds before/after a kill event |
| `MULTIKILL_WINDOW` | (-12, 5) | Seconds before/after a multi-kill |
| `OBJECTIVE_WINDOW` | (-6, 6) | Seconds before/after an objective |
| `NEAR_DEATH_WINDOW` | (-5, 8) | Seconds before/after a near-death |
| `SCORE_THRESHOLD` | 0.25 | Minimum CLIP score for auto-approval |
| `MAX_OUTPUT_SECONDS` | 58 | Max duration of the final video |
| `DEDUP_WINDOW_SECONDS` | 15 | Min gap between clips to avoid overlap |
| `RIOT_API_KEY` | None | Riot API key (or use env var) |
| `RIOT_REGION` | "americas" | Regional routing for Riot API |

## File structure

```
main.py              — orchestrator (runs phases 1-6)
parse_replay.py      — .rofl binary parser + Riot API timeline
extract_clips.py     — ffmpeg clip slicing (stream copy)
score_clips.py       — CLIP vision scoring
review_ui.py         — Gradio approval UI
crop.py              — smart 9:16 crop with OpenCV
concat.py            — final assembly
config.py            — all tunable constants
clips/               — working directory (safe to delete)
.cache/              — parsed replay cache (safe to delete)
```

## Session folder layout

```
my_session/
  game1.rofl
  game1.mp4
  game2.rofl
  game2.mp4
```

Or with a single video:

```
my_session/
  game1.rofl
  gameplay.mp4
```

## Notes

- `.rofl` metadata only contains aggregate stats (total kills, not timestamps). Individual event timestamps are fetched from the Riot API using the game ID embedded in the replay file.
- Both ROFL (pre-patch 14.9) and ROFL2 (patch 14.11+) formats are supported.
- Clip extraction uses stream copy — no quality loss. The vertical crop in Phase 5 requires re-encoding (libx264 CRF 18, near-lossless).
- Parsed replays are cached by filename hash. Delete `.cache/` to force re-parsing.
- The `clips/` directory is a working directory and can be cleared at any time.
