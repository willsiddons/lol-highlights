"""All tunable constants for the LOL Highlights pipeline."""

# ── Timing windows (seconds relative to event) ──────────────────────
KILL_WINDOW = (-4, 2)
MULTIKILL_WINDOW = (-5, 4)
NEAR_DEATH_WINDOW = (-3, 5)
MAX_CLIP_SECONDS = 15           # hard cap for merged multi-event clips
MAX_SINGLE_CLIP_SECONDS = 10    # cap for single-event clips

# ── Scoring ──────────────────────────────────────────────────────────
SCORE_THRESHOLD = 0.25

# ── Composite scoring (v2) ───────────────────────────────────────────
# Weight given to the CLIP visual signal vs the event-type signal.
# CLIP is weak on LoL footage so event weight dominates by default.
CLIP_WEIGHT = 0.30          # w3 — combined vision signal weight
CLIP_FRAMES_PER_CLIP = 4    # frames sampled per clip for vision scoring (fewer = faster)
CLIP_VISION_RATIO = 0.65    # CLIP's share within w3; (1-ratio) goes to kill feed density

# Kill feed region: (x0, y0, x1, y1) as fractions of frame dimensions.
# Top-right corner where LoL stacks kill notifications.
KILL_FEED_REGION = (0.84, 0.0, 1.0, 0.35)
# Canny edge density (0–1 normalized) that corresponds to a fully active kill feed.
# Tune upward if scores feel too high, downward if too low.
KILL_FEED_MAX_DENSITY = 0.04
EVENT_WEIGHT = 0.45     # w1 — event type + bonuses
CONTEXT_WEIGHT = 0.25   # w2 — game-time scaling + rarity

# Event-type base weights (0–1). Used as the non-CLIP component.
EVENT_BASE_WEIGHTS = {
    "penta_kill":    1.00,
    "quadra_kill":   0.85,
    "triple_kill":   0.70,
    "double_kill":   0.55,
    "kill":          0.40,
}
EVENT_BASE_WEIGHT_DEFAULT = 0.30  # fallback for unknown types

# Bonuses added to the event weight before blending with CLIP score.
# Values are capped so the combined event component stays ≤ 1.0.
SOLO_KILL_BONUS = 0.10      # kill with no assists
SHUTDOWN_BONUS = 0.15       # shutdownBounty > 0 (killing a fed player)
STREAK_BONUS = 0.08         # per extra kill merged into the same clip window

# ── Crop ─────────────────────────────────────────────────────────────
# "fit_blur": scale full 16:9 frame to fit 9:16 width, blur-filled bars top/bottom
# "crop":     pure crop following action center, no re-scaling
CROP_MODE = "fit_blur"

# fit_blur settings
CROP_BLUR_RADIUS = 20       # boxblur radius for background bars
CROP_BLUR_DARKEN = 0.40     # fraction to darken background (0 = none, 1 = black)

# crop mode settings
CROP_SMOOTHING_WINDOW = 7   # frames for trajectory smoothing (lower = snappier tracking)
CROP_WIDEN_FACTOR = 1.175   # multiply 9:16 crop width by this; output is scaled back to 9:16

# ── Output ───────────────────────────────────────────────────────────
MAX_OUTPUT_SECONDS = 58

# ── Deduplication ────────────────────────────────────────────────────
DEDUP_WINDOW_SECONDS = 15

# ── Riot API ─────────────────────────────────────────────────────────
# Set via RIOT_API_KEY environment variable or override here
RIOT_API_KEY = ""  # Set via RIOT_API_KEY environment variable
# Regional routing: americas, europe, asia, sea
RIOT_REGION = "americas"
