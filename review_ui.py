"""Phase 4 — Gradio approval UI for reviewing scored clips.

Displays clips sorted by score with metadata. User can approve, reject,
or skip each clip. Saves approved list to approved.json.

Usage:
    python review_ui.py scored_manifest.json [--out approved.json]
"""

import argparse
import json
import sys
from pathlib import Path

import gradio as gr


# ── State ────────────────────────────────────────────────────────────

class ReviewState:
    def __init__(self, manifest: list[dict], out_path: Path):
        self.manifest = manifest
        self.out_path = out_path
        self.current = 0
        self.decisions: dict[int, str] = {}  # index → "approved" | "rejected"

    @property
    def total(self) -> int:
        return len(self.manifest)

    @property
    def clip(self) -> dict | None:
        if 0 <= self.current < self.total:
            return self.manifest[self.current]
        return None

    @property
    def approved_clips(self) -> list[dict]:
        return [self.manifest[i] for i, d in sorted(self.decisions.items())
                if d == "approved"]

    def save(self):
        approved = self.approved_clips
        self.out_path.write_text(json.dumps(approved, indent=2), encoding="utf-8")
        return len(approved)


# ── UI helpers ───────────────────────────────────────────────────────


def _format_info(clip: dict, index: int, total: int,
                 decisions: dict[int, str]) -> str:
    """Format clip metadata as markdown."""
    approved = sum(1 for d in decisions.values() if d == "approved")
    rejected = sum(1 for d in decisions.values() if d == "rejected")
    remaining = total - len(decisions)

    decision = decisions.get(index, "pending")
    badge = {"approved": "APPROVED", "rejected": "REJECTED", "pending": "PENDING"}[decision]

    lines = [
        f"### Clip {index + 1} / {total}  [{badge}]",
        f"**Type:** {clip['type'].replace('_', ' ').title()}",
        f"**Score:** {clip.get('score', 'N/A')}",
        f"**Game time:** {clip.get('timestampSec', 0):.0f}s",
        f"**Clip window:** {clip['clipStartSec']:.1f}s → {clip['clipEndSec']:.1f}s "
        f"({clip.get('durationSec', 0):.1f}s)",
        "",
        f"Approved: {approved} | Rejected: {rejected} | Remaining: {remaining}",
    ]

    if clip.get("multiKillLength", 0) > 1:
        lines.insert(3, f"**Multi-kill:** {clip['multiKillLength']}x")

    return "\n".join(lines)


def _navigate(state: ReviewState, delta: int):
    """Move current index by delta, clamped to bounds."""
    state.current = max(0, min(state.total - 1, state.current + delta))
    clip = state.clip
    return (
        clip["file"] if clip else None,
        _format_info(clip, state.current, state.total, state.decisions) if clip else "",
    )


# ── Build UI ─────────────────────────────────────────────────────────


def build_ui(state: ReviewState) -> gr.Blocks:
    with gr.Blocks(title="LOL Highlights — Clip Review", theme=gr.themes.Soft()) as app:
        gr.Markdown("# LOL Highlights — Clip Review")

        with gr.Row():
            with gr.Column(scale=3):
                video = gr.Video(label="Clip Preview", value=state.clip["file"] if state.clip else None)
            with gr.Column(scale=1):
                info = gr.Markdown(
                    _format_info(state.clip, 0, state.total, state.decisions)
                    if state.clip else "No clips loaded."
                )

        with gr.Row():
            prev_btn = gr.Button("← Previous", size="sm")
            reject_btn = gr.Button("Reject", variant="stop", size="sm")
            skip_btn = gr.Button("Skip →", size="sm")
            approve_btn = gr.Button("Approve", variant="primary", size="sm")

        with gr.Row():
            save_btn = gr.Button("Save & Finish", variant="primary")
            status = gr.Markdown("")

        # ── Actions ──────────────────────────────────────────────

        def approve():
            state.decisions[state.current] = "approved"
            if state.current < state.total - 1:
                state.current += 1
            clip = state.clip
            return clip["file"], _format_info(clip, state.current, state.total, state.decisions)

        def reject():
            state.decisions[state.current] = "rejected"
            if state.current < state.total - 1:
                state.current += 1
            clip = state.clip
            return clip["file"], _format_info(clip, state.current, state.total, state.decisions)

        def skip():
            v, i = _navigate(state, 1)
            return v, i

        def prev():
            v, i = _navigate(state, -1)
            return v, i

        def save():
            count = state.save()
            return f"**Saved {count} approved clips** → `{state.out_path}`"

        approve_btn.click(approve, outputs=[video, info])
        reject_btn.click(reject, outputs=[video, info])
        skip_btn.click(skip, outputs=[video, info])
        prev_btn.click(prev, outputs=[video, info])
        save_btn.click(save, outputs=[status])

    return app


# ── Main ─────────────────────────────────────────────────────────────


def run(manifest_path: Path, out_path: Path | None = None) -> gr.Blocks:
    """Load manifest and launch the review UI."""
    with open(manifest_path, encoding="utf-8") as f:
        manifest = json.load(f)

    if not manifest:
        print("No clips to review.", file=sys.stderr)
        sys.exit(1)

    if out_path is None:
        out_path = manifest_path.parent / "approved.json"

    # Pre-approve clips above threshold, pre-reject those below
    for i, clip in enumerate(manifest):
        pass  # all start as pending — let the user decide

    state = ReviewState(manifest, out_path)
    app = build_ui(state)
    return app


def main():
    parser = argparse.ArgumentParser(description="Review and approve clips via Gradio UI")
    parser.add_argument("manifest", type=Path, help="Scored manifest JSON")
    parser.add_argument("--out", "-o", type=Path, help="Output approved.json path")
    parser.add_argument("--port", type=int, default=7860, help="Gradio server port")
    args = parser.parse_args()

    app = run(args.manifest, args.out)
    app.launch(server_port=args.port, inbrowser=True)


if __name__ == "__main__":
    main()
