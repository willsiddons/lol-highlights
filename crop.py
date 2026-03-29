"""Phase 5 — Smart 9:16 vertical crop with OpenCV subject tracking.

Detects the center of action per frame, smooths the crop window across
time, and applies the crop via ffmpeg (no distortion, just a crop).

Usage:
    python crop.py approved.json [--clips-dir clips/] [--out cropped_manifest.json]
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

import config

OUTPUT_ASPECT = 9 / 16  # width / height of the 9:16 output
SAMPLE_STEP = 1         # analyze every Nth frame (1 = all frames)


# ── Action detection ─────────────────────────────────────────────────


def detect_action_center_x(frame: np.ndarray) -> float:
    """Estimate the horizontal center of action in a frame.

    Uses a combination of:
    1. High-saturation regions (ability effects, health bars, UI elements)
    2. Motion-heavy areas via edge density
    Returns x-coordinate as a fraction of frame width [0, 1].
    """
    h, w = frame.shape[:2]

    # Convert to HSV, threshold on saturation + value for bright/colorful areas
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    sat = hsv[:, :, 1]
    val = hsv[:, :, 2]

    # Mask: high saturation OR very bright (captures effects and UI)
    mask = ((sat > 100) | (val > 220)).astype(np.uint8)

    # Also add edge density (captures champion outlines and spell particles)
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 80, 200)
    edge_mask = (edges > 0).astype(np.uint8)

    combined = cv2.bitwise_or(mask, edge_mask)

    # Crop out top/bottom UI bars (minimap, HUD) — focus on game area
    ui_margin_top = int(h * 0.08)
    ui_margin_bot = int(h * 0.15)
    roi = combined[ui_margin_top : h - ui_margin_bot, :]

    # Compute column-wise density
    col_density = roi.sum(axis=0).astype(np.float64)
    total = col_density.sum()
    if total == 0:
        return 0.5

    # Weighted average x position
    xs = np.arange(w, dtype=np.float64)
    center_x = (col_density * xs).sum() / total
    return center_x / w


def compute_crop_trajectory(video_path: Path) -> list[float]:
    """Analyze video and return per-frame horizontal center positions [0, 1]."""
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Cannot open video: {video_path}")

    centers = []
    frame_idx = 0

    while True:
        ret, frame = cap.read()
        if not ret:
            break

        if frame_idx % SAMPLE_STEP == 0:
            cx = detect_action_center_x(frame)
            centers.append(cx)
        frame_idx += 1

    cap.release()

    if not centers:
        return [0.5]

    # Upsample if we skipped frames
    if SAMPLE_STEP > 1:
        full = []
        for i, c in enumerate(centers):
            full.extend([c] * SAMPLE_STEP)
        centers = full[:frame_idx]

    return centers


def smooth_trajectory(centers: list[float]) -> list[float]:
    """Smooth the crop center trajectory with a moving average."""
    window = config.CROP_SMOOTHING_WINDOW
    if len(centers) <= window:
        avg = sum(centers) / len(centers)
        return [avg] * len(centers)

    kernel = np.ones(window) / window
    padded = np.pad(centers, (window // 2, window // 2), mode="edge")
    smoothed = np.convolve(padded, kernel, mode="valid")

    return smoothed[:len(centers)].tolist()


# ── Crop application via ffmpeg ──────────────────────────────────────


def _get_video_dimensions(video_path: Path) -> tuple[int, int, float]:
    """Return (width, height, fps) of a video."""
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height,r_frame_rate",
        "-of", "json",
        str(video_path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {result.stderr.strip()}")

    info = json.loads(result.stdout)
    stream = info["streams"][0]
    w = int(stream["width"])
    h = int(stream["height"])
    # r_frame_rate is like "30/1" or "30000/1001"
    num, den = map(int, stream["r_frame_rate"].split("/"))
    fps = num / den
    return w, h, fps


def apply_fit_blur(video_path: Path, output_path: Path) -> bool:
    """Scale full 16:9 frame to fit 9:16 width; fill bars with blurred background.

    Output dimensions: ih × iw (portrait — source height becomes output width).
    Background: source over-scaled to fill portrait, boxblurred + darkened.
    Foreground: source scaled to fit portrait width, centred vertically.
    """
    darken = round(1.0 - config.CROP_BLUR_DARKEN, 2)
    blur_r = config.CROP_BLUR_RADIUS
    vf = (
        f"split=2[bg][fg];"
        f"[bg]scale=ih:iw:force_original_aspect_ratio=increase,"
        f"crop=ih:iw,"
        f"boxblur={blur_r}:3,"
        f"colorlevels=rimax={darken}:gimax={darken}:bimax={darken}[blurred];"
        f"[fg]scale=ih:-2[sharp];"
        f"[blurred][sharp]overlay=(W-w)/2:(H-h)/2"
    )
    cmd = [
        "ffmpeg", "-y",
        "-i", str(video_path),
        "-vf", vf,
        "-c:v", "libx264", "-preset", "fast", "-crf", "18",
        "-c:a", "copy",
        str(output_path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"ffmpeg fit_blur failed for {video_path.name}: {result.stderr.strip()[:200]}",
              file=sys.stderr)
        return False
    return output_path.exists() and output_path.stat().st_size > 0


def apply_crop(video_path: Path, output_path: Path,
               centers: list[float]) -> bool:
    """Apply a 9:16 crop, optionally widened then scaled back to 9:16."""
    w, h, fps = _get_video_dimensions(video_path)

    # Base 9:16 crop width; optionally widen to show more context
    base_crop_w = int(h * OUTPUT_ASPECT)
    crop_w = min(w, int(base_crop_w * config.CROP_WIDEN_FACTOR))
    crop_h = h
    if crop_w > w:
        crop_w = w
        crop_h = int(w / OUTPUT_ASPECT)

    median_center = sorted(centers)[len(centers) // 2]
    crop_x = int(median_center * w - crop_w / 2)
    crop_x = max(0, min(crop_x, w - crop_w))
    crop_y = max(0, (h - crop_h) // 2)

    # If widened, scale back to the standard 9:16 output size
    scale_str = f",scale={base_crop_w}:{h}" if config.CROP_WIDEN_FACTOR != 1.0 else ""
    vf = f"crop={crop_w}:{crop_h}:{crop_x}:{crop_y}{scale_str}"

    cmd = [
        "ffmpeg", "-y",
        "-i", str(video_path),
        "-vf", vf,
        "-c:v", "libx264", "-preset", "fast", "-crf", "18",
        "-c:a", "copy",
        str(output_path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"ffmpeg crop failed for {video_path.name}: {result.stderr.strip()[:200]}",
              file=sys.stderr)
        return False
    return output_path.exists() and output_path.stat().st_size > 0


# ── Main pipeline ────────────────────────────────────────────────────


def crop_clip(clip_path: Path, output_path: Path) -> bool:
    """Full crop pipeline for a single clip. Mode set by config.CROP_MODE."""
    if config.CROP_MODE == "fit_blur":
        return apply_fit_blur(clip_path, output_path)
    centers = compute_crop_trajectory(clip_path)
    smoothed = smooth_trajectory(centers)
    return apply_crop(clip_path, output_path, smoothed)


def run(approved_path: Path, clips_dir: Path = Path("clips")) -> list[dict]:
    """Full Phase 5 pipeline: approved clips → cropped clips + manifest."""
    with open(approved_path, encoding="utf-8") as f:
        clips = json.load(f)

    if not clips:
        print("No clips to crop.", file=sys.stderr)
        return []

    cropped_dir = clips_dir / "cropped"
    cropped_dir.mkdir(parents=True, exist_ok=True)

    cropped_manifest = []

    for clip in clips:
        src = Path(clip["file"])
        if not src.exists():
            print(f"  MISSING {src.name}", file=sys.stderr)
            continue

        dst = cropped_dir / f"cropped_{src.name}"
        print(f"  Cropping {src.name}...")

        ok = crop_clip(src, dst)
        if ok:
            entry = dict(clip)
            entry["originalFile"] = entry["file"]
            entry["file"] = str(dst)
            cropped_manifest.append(entry)
            print(f"    → {dst.name}")
        else:
            print(f"    FAILED", file=sys.stderr)

    return cropped_manifest


def main():
    parser = argparse.ArgumentParser(description="Smart 9:16 crop for approved clips")
    parser.add_argument("approved", type=Path, help="Approved clips JSON")
    parser.add_argument("--clips-dir", type=Path, default=Path("clips"),
                        help="Clips working directory (default: clips/)")
    parser.add_argument("--out", "-o", type=Path, help="Output cropped manifest path")
    args = parser.parse_args()

    cropped = run(args.approved, args.clips_dir)

    output = json.dumps(cropped, indent=2)
    out_path = args.out or (args.clips_dir / "cropped_manifest.json")
    out_path.write_text(output, encoding="utf-8")
    print(f"\nCropped {len(cropped)} clips → {out_path}")


if __name__ == "__main__":
    main()
