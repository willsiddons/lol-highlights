"""Phase 3 — Score clips using OpenCLIP vision model.

Loads each clip, samples frames, and scores them against text prompts
describing exciting League of Legends moments. Attaches scores to the
clip manifest and sorts by score descending.

Usage:
    python score_clips.py manifest.json [--out scored_manifest.json]
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
import open_clip
import torch
from PIL import Image

import config

# ── Model loading ────────────────────────────────────────────────────

_model = None
_preprocess = None
_tokenizer = None
_device = None


def _load_model():
    global _model, _preprocess, _tokenizer, _device
    if _model is not None:
        return

    _device = "cuda" if torch.cuda.is_available() else "cpu"
    _model, _, _preprocess = open_clip.create_model_and_transforms(
        "ViT-B-32", pretrained="laion2b_s34b_b79k"
    )
    _tokenizer = open_clip.get_tokenizer("ViT-B-32")
    _model = _model.to(_device).eval()


# ── Text prompts for scoring ────────────────────────────────────────

HIGHLIGHT_PROMPTS = [
    "an exciting League of Legends team fight with multiple champions",
    "a League of Legends pentakill or multikill with kill announcements",
    "a close near-death escape in League of Legends with low health bar",
    "an epic League of Legends outplay with flashy ability effects",
    "a dramatic League of Legends baron or dragon fight",
]

BORING_PROMPTS = [
    "a player farming minions in lane in League of Legends",
    "an empty League of Legends map with no action",
    "a League of Legends loading screen or menu",
    "a player walking through the jungle with nothing happening",
]


@torch.no_grad()
def _encode_prompts() -> tuple[torch.Tensor, torch.Tensor]:
    """Encode highlight and boring prompts into text embeddings."""
    _load_model()
    highlight_tokens = _tokenizer(HIGHLIGHT_PROMPTS).to(_device)
    boring_tokens = _tokenizer(BORING_PROMPTS).to(_device)

    highlight_emb = _model.encode_text(highlight_tokens)
    highlight_emb = highlight_emb / highlight_emb.norm(dim=-1, keepdim=True)

    boring_emb = _model.encode_text(boring_tokens)
    boring_emb = boring_emb / boring_emb.norm(dim=-1, keepdim=True)

    return highlight_emb, boring_emb


# ── Frame extraction ────────────────────────────────────────────────

def extract_frames(clip_path: Path, num_frames: int = config.CLIP_FRAMES_PER_CLIP) -> list[Image.Image]:
    """Extract evenly-spaced frames from a clip using ffprobe + ffmpeg."""
    # Get duration
    probe_cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(clip_path),
    ]
    result = subprocess.run(probe_cmd, capture_output=True, text=True)
    if result.returncode != 0:
        return []
    duration = float(result.stdout.strip())

    if duration <= 0:
        return []

    frames = []
    for i in range(num_frames):
        t = duration * (i + 0.5) / num_frames
        cmd = [
            "ffmpeg", "-y", "-v", "error",
            "-ss", f"{t:.3f}",
            "-i", str(clip_path),
            "-frames:v", "1",
            "-f", "image2pipe",
            "-vcodec", "png",
            "pipe:1",
        ]
        result = subprocess.run(cmd, capture_output=True)
        if result.returncode == 0 and result.stdout:
            from io import BytesIO
            img = Image.open(BytesIO(result.stdout)).convert("RGB")
            frames.append(img)

    return frames


# ── Scoring ──────────────────────────────────────────────────────────


@torch.no_grad()
def _clip_score_frames(frames: list[Image.Image],
                       highlight_emb: torch.Tensor,
                       boring_emb: torch.Tensor) -> float:
    """Score pre-extracted frames with CLIP. Returns 0–1."""
    if not frames:
        return 0.0
    frame_tensors = torch.stack([_preprocess(f) for f in frames]).to(_device)
    image_emb = _model.encode_image(frame_tensors)
    image_emb = image_emb / image_emb.norm(dim=-1, keepdim=True)
    highlight_sim = (image_emb @ highlight_emb.T).mean().item()
    boring_sim = (image_emb @ boring_emb.T).mean().item()
    score = (highlight_sim - boring_sim + 1) / 2
    return round(max(0.0, min(1.0, score)), 4)


def _kill_feed_density(frames: list[Image.Image]) -> float:
    """Estimate kill feed activity from the top-right corner of frames.

    Uses Canny edge density as a proxy: more stacked kill notifications
    produce more edges in that region. Returns 0–1.
    """
    if not frames:
        return 0.0
    x0_f, y0_f, x1_f, y1_f = config.KILL_FEED_REGION
    densities = []
    for frame in frames:
        w, h = frame.size
        region = frame.crop((int(w * x0_f), int(h * y0_f),
                              int(w * x1_f), int(h * y1_f)))
        gray = cv2.cvtColor(np.array(region), cv2.COLOR_RGB2GRAY)
        edges = cv2.Canny(gray, 50, 150)
        densities.append(edges.mean() / 255.0)
    raw = float(np.mean(densities))
    return round(min(1.0, raw / config.KILL_FEED_MAX_DENSITY), 4)


@torch.no_grad()
def score_clip(clip_path: Path, highlight_emb: torch.Tensor,
               boring_emb: torch.Tensor) -> float:
    """Score a single clip with CLIP (standalone use). Returns 0–1."""
    _load_model()
    return _clip_score_frames(extract_frames(clip_path), highlight_emb, boring_emb)


def context_score(entry: dict) -> float:
    """Score based on game-context signals (w2).

    - Game-time scaling: events later in the game score higher.
      Scales linearly from 0.4 at game start to 1.0 at game end.
    - Rarity override: penta/quadra always return 1.0.
    """
    event_type = entry.get("type", "")

    # Rarity override — rare events always make the cut
    if event_type in ("penta_kill", "quadra_kill"):
        return 1.0

    game_time_ratio = entry.get("gameTimeRatio", 0.5)
    time_score = 0.4 + 0.6 * game_time_ratio  # 0.4 → 1.0 over game duration
    return round(min(1.0, time_score), 4)


def composite_score(clip_score: float, entry: dict) -> float:
    """Blend w1 (event) + w2 (context) + w3 (CLIP vision) into a final score."""
    event_type = entry.get("type", "")

    # w1 — event-type base weight + bonuses
    event_w = config.EVENT_BASE_WEIGHTS.get(event_type, config.EVENT_BASE_WEIGHT_DEFAULT)
    if entry.get("assistCount", 1) == 0:
        event_w += config.SOLO_KILL_BONUS
    if entry.get("shutdownBounty", 0) > 0:
        event_w += config.SHUTDOWN_BONUS
    extra_kills = max(0, entry.get("eventCount", 1) - 1)
    event_w += extra_kills * config.STREAK_BONUS
    event_w = min(1.0, event_w)

    # w2 — context score
    ctx_w = context_score(entry)

    # w3 — vision: CLIP + kill feed density
    kf = entry.get("killFeedDensity", 0.0)
    vision_w = config.CLIP_VISION_RATIO * clip_score + (1 - config.CLIP_VISION_RATIO) * kf

    return round(
        config.EVENT_WEIGHT * event_w
        + config.CONTEXT_WEIGHT * ctx_w
        + config.CLIP_WEIGHT * vision_w,
        4,
    )


def score_manifest(manifest: list[dict]) -> list[dict]:
    """Score all clips in a manifest and sort by composite score descending."""
    _load_model()
    highlight_emb, boring_emb = _encode_prompts()

    for entry in manifest:
        clip_path = Path(entry["file"])
        if not clip_path.exists():
            print(f"  [{entry['index']:03d}] MISSING {clip_path.name}", file=sys.stderr)
            entry["clipScore"] = 0.0
            entry["score"] = 0.0
            continue

        frames = extract_frames(clip_path)
        clip_score = _clip_score_frames(frames, highlight_emb, boring_emb)
        kf_density = _kill_feed_density(frames)
        entry["clipScore"] = clip_score
        entry["killFeedDensity"] = kf_density
        comp = composite_score(clip_score, entry)
        entry["score"] = comp
        print(f"  [{entry['index']:03d}] {entry['type']:15s} "
              f"clip={clip_score:.4f}  kf={kf_density:.4f}  composite={comp:.4f}")

    manifest.sort(key=lambda e: e["score"], reverse=True)
    return manifest


# ── Main ─────────────────────────────────────────────────────────────


def run(manifest_path: Path) -> list[dict]:
    """Full Phase 3 pipeline: manifest → scored + sorted manifest."""
    with open(manifest_path, encoding="utf-8") as f:
        manifest = json.load(f)

    if not manifest:
        print("No clips to score.", file=sys.stderr)
        return []

    print(f"Scoring {len(manifest)} clips with CLIP ViT-B/32...")
    scored = score_manifest(manifest)

    above = [e for e in scored if e["score"] >= config.SCORE_THRESHOLD]
    below = len(scored) - len(above)
    print(f"\n{len(above)} clips above threshold ({config.SCORE_THRESHOLD}), "
          f"{below} below")

    return scored


def main():
    parser = argparse.ArgumentParser(description="Score clips with CLIP vision model")
    parser.add_argument("manifest", type=Path, help="Clip manifest JSON")
    parser.add_argument("--out", "-o", type=Path, help="Output scored manifest path")
    args = parser.parse_args()

    scored = run(args.manifest)

    output = json.dumps(scored, indent=2)
    if args.out:
        args.out.write_text(output, encoding="utf-8")
        print(f"Wrote scored manifest → {args.out}")
    else:
        manifest_dir = args.manifest.parent
        out_path = manifest_dir / "scored_manifest.json"
        out_path.write_text(output, encoding="utf-8")
        print(f"Wrote scored manifest → {out_path}")


if __name__ == "__main__":
    main()
