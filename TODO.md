# TODO

## Done (v1)
- [x] Phase 1 — Replay parser (.rofl → event JSON via Riot API)
- [x] Phase 2 — Clip extractor (ffmpeg stream copy, dedup, manifest)
- [x] Phase 3 — CLIP vision scorer (ViT-B/32, highlight vs boring prompts)
- [x] Phase 4 — Gradio approval UI
- [x] Phase 5 — Smart 9:16 crop (OpenCV action detection + ffmpeg)
- [x] Phase 6 — Concat (trim to budget + ffmpeg concat demuxer)
- [x] Phase 7 — main.py orchestrator (session folder, caching)

---

## v2 — Scoring overhaul

Replace the pure CLIP vision score with a composite score that blends
game-data signals with visual analysis. Vision alone can't distinguish
a meaningless cleanup kill from a 1v3 outplay.

### Composite score formula
- [x] Define weighted score: `final = w1*event + w2*context + w3*vision`
- [x] All weights in config.py, easy to tune

### Event-type score (w1)
- [x] Base score per event type (penta > quadra > triple > double > solo kill > assist > death)
- [x] Bonus for solo kills (no assists on the kill)
- [x] Bonus for shutdown kills (if available from timeline)
- [x] Bonus for multikill streak (double→triple within a window scores higher than isolated double)

### Context score (w2)
- [x] Game-time scaling — late game events score higher (teamfight at 30min > skirmish at 5min)
- [x] Kill participation — player was killer vs assist vs victim
- [x] Rarity — pentas and quadras from the whole match should always make the cut regardless of vision score

### Vision score (w3) — keep but downweight
- [x] Keep CLIP scoring as a tiebreaker / bonus signal
- [x] Reduce its influence relative to game-data signals
- [x] Consider dropping to 3-4 sampled frames instead of 6 (speed up)

### Kill feed density (stretch)
- [x] Detect kill feed entries in top-right corner of sampled frames
- [x] Count stacked kill notifications as a proxy for teamfight intensity
- [x] Simple color/template matching on the UI region — no ML needed

---

## v2 — Clip duration fix

Current timing windows produce clips that are too long for a fast-paced
highlight reel. Tighten them so clips feel punchy.

### Shorter windows
- [x] Default clip target: 5–10 seconds
- [x] New timing windows in config.py:
  - KILL_WINDOW = (-4, 2)         — was (-8, 4)
  - MULTIKILL_WINDOW = (-5, 4)    — was (-12, 5)
  - NEAR_DEATH_WINDOW = (-3, 5)   — was (-5, 8)
- [x] Add MAX_CLIP_SECONDS = 15 to config.py — hard cap per clip
- [x] In extract_clips.py, clamp any clip that exceeds MAX_CLIP_SECONDS
  - Trim symmetrically around the event timestamp, not just chop the tail

### Dynamic duration for long fights
- [x] If a merged/deduped clip spans multiple events (e.g. triple kill across 8 seconds), allow up to 15 seconds
- [x] Single-event clips stay at 5–10 seconds
- [x] Add `eventCount` field to merged clips so downstream can see why a clip is longer

---

## v2 — Crop fix (show more play area)

Current crop is too tight — loses context on what's happening around
the player. Should feel like watching a replay, not a zoomed-in webcam.

### Widen the crop window
- [x] Increase crop width ratio — e.g. use 10:16 or 11:16 internal ratio then letterbox/pad to 9:16
- [x] OR: scale down the full 16:9 frame to fit the 9:16 width, then fill top/bottom with blurred background of the same frame
- [x] Pick approach: pure crop (more gameplay visible but cuts sides) vs scale-to-fit with blur bars (shows everything but smaller)
- [x] Make crop style configurable in config.py: CROP_MODE = "crop" | "fit_blur"

### Blur-bar approach (preferred for gameplay clarity)
- [x] Scale source frame to fit 9:16 width
- [x] Generate blurred + darkened version of same frame as background
- [x] Composite: blur bg (full 9:16) + sharp gameplay (centered, smaller)
- [x] Apply via ffmpeg filter chain: split, scale, boxblur, overlay

### If staying with pure crop
- [x] Widen the crop region by 15-20% vs current
- [x] Clamp less aggressively so the crop drifts with the action more naturally
- [x] Reduce smoothing window — let the crop follow fights faster

---

## v2 — Chronological ordering

Highlights should play in game order so there's a narrative arc
(early skirmish → mid-game outplay → late teamfight).

### Changes
- [x] Set default ordering to "chrono" in config.py and main.py
- [x] Remove --order flag or keep it but default to chrono
- [x] In concat.py, `order_clips` already supports chrono — just flip the default
- [x] Ensure merged clips use the earliest event timestamp for ordering

---

## Bugs / fixes
- [x] Remove objective events entirely (dragon, baron, herald, voidgrub, nexus) from parse_replay.py, extract_clips.py, and config.py — only keep kills, multikills, deaths, and near-deaths
- [x] Player name match: strip the "#NA1" tag if user passes full Riot ID with tagline
- [x] Near-death estimation is a stub (returns []) — wire up timeline damage events if available
