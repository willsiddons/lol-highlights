# LOL Highlights Pipeline

## What this project does
Parses League of Legends .rofl replay files, extracts highlight clips around
key game events, scores them with a CLIP vision model, presents them for
approval via a Gradio UI, then crops and concatenates the approved clips
into a vertical (9:16) YouTube Shorts reel under 60 seconds.

## Stack
- Python 3.11+
- ffmpeg-python (clip extraction and concat)
- open_clip_torch (vision scoring)
- opencv-python (subject tracking for vertical crop)
- gradio (approval UI)
- rich (terminal logging)

## Rules
- Never re-encode video during clip extraction — use stream copy only
- No distortion on the final output — only cuts and crops
- All ffmpeg operations must be lossless or stream-copy where possible
- Clips directory is a temp working dir, always clearable
- Config values (timing windows, thresholds) live only in config.py

## File structure
- main.py              — orchestrator
- parse_replay.py      — .rofl → event timestamps
- extract_clips.py     — ffmpeg clip slicing
- score_clips.py       — CLIP vision scoring
- review_ui.py         — Gradio approval UI
- crop.py              — smart 9:16 crop with OpenCV
- concat.py            — final assembly
- config.py            — all tunable constants
- clips/               — working dir (gitignored)

## Key config values (in config.py)
KILL_WINDOW = (-8, 4)
MULTIKILL_WINDOW = (-12, 5)
OBJECTIVE_WINDOW = (-6, 6)
NEAR_DEATH_WINDOW = (-5, 8)
SCORE_THRESHOLD = 0.25
MAX_OUTPUT_SECONDS = 58
DEDUP_WINDOW_SECONDS = 15