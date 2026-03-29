"""Phase 1 — Parse .rofl replay files and extract game events with timestamps.

Reads the binary .rofl format (both ROFL and ROFL2), extracts metadata,
then fetches the match timeline from the Riot API to get individual
kill/death/objective events with timestamps.

Usage:
    python parse_replay.py <file.rofl> [--player NAME] [--out events.json]
"""

import argparse
import json
import os
import re
import struct
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import config


# ── .rofl binary parsing ─────────────────────────────────────────────


def _decode_metadata(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def _read_rofl_v1(data: bytes) -> tuple[dict, dict]:
    """Parse legacy ROFL format (pre-patch 14.9)."""
    # Header: 6B signature + 256B replay signature + 26B length fields
    if len(data) < 288:
        raise ValueError("File too small for ROFL v1 header")

    header_len = struct.unpack_from("<H", data, 262)[0]
    file_len = struct.unpack_from("<I", data, 264)[0]
    meta_offset = struct.unpack_from("<I", data, 268)[0]
    meta_len = struct.unpack_from("<I", data, 272)[0]
    ph_offset = struct.unpack_from("<I", data, 276)[0]
    ph_len = struct.unpack_from("<I", data, 280)[0]
    payload_offset = struct.unpack_from("<I", data, 284)[0]

    metadata_raw = data[meta_offset : meta_offset + meta_len]
    metadata = json.loads(_decode_metadata(metadata_raw))

    # Payload header — binary, not JSON
    payload_header = _parse_payload_header(data, ph_offset, ph_len)

    return metadata, payload_header


def _read_rofl_v2(data: bytes) -> tuple[dict, dict]:
    """Parse ROFL2 format (patch 14.11+). Metadata is at the end of file."""
    # Last 4 bytes = metadata length; metadata sits immediately before them
    meta_len = struct.unpack_from("<I", data, len(data) - 4)[0]
    meta_end = len(data) - 4
    meta_start = meta_end - meta_len
    if meta_start < 0:
        raise ValueError("ROFL2 metadata offset is negative — corrupt file?")

    metadata_raw = data[meta_start:meta_end]
    metadata = json.loads(_decode_metadata(metadata_raw))

    # ROFL2 payload header structure is not publicly documented yet
    payload_header = {}

    return metadata, payload_header


def _parse_payload_header(data: bytes, offset: int, length: int) -> dict:
    """Parse the binary payload header from a ROFL v1 file."""
    if length < 34:
        return {}
    game_id = struct.unpack_from("<Q", data, offset)[0]
    game_length = struct.unpack_from("<I", data, offset + 8)[0]
    keyframe_count = struct.unpack_from("<I", data, offset + 12)[0]
    chunk_count = struct.unpack_from("<I", data, offset + 16)[0]
    end_startup_chunk = struct.unpack_from("<I", data, offset + 20)[0]
    start_game_chunk = struct.unpack_from("<I", data, offset + 24)[0]
    keyframe_interval = struct.unpack_from("<I", data, offset + 28)[0]
    enc_key_len = struct.unpack_from("<H", data, offset + 32)[0]
    enc_key = data[offset + 34 : offset + 34 + enc_key_len].decode("ascii", errors="replace")

    return {
        "gameId": game_id,
        "gameLengthMs": game_length,
        "keyframeCount": keyframe_count,
        "chunkCount": chunk_count,
        "endStartupChunkId": end_startup_chunk,
        "startGameChunkId": start_game_chunk,
        "keyframeIntervalMs": keyframe_interval,
        "encryptionKey": enc_key,
    }


def parse_rofl(path: Path) -> tuple[dict, dict]:
    """Read a .rofl file and return (metadata, payload_header)."""
    data = path.read_bytes()
    if len(data) < 6:
        raise ValueError("File too small to be a valid .rofl")

    magic = data[:4]
    if magic != b"RIOT":
        raise ValueError(f"Bad magic bytes: expected RIOT, got {magic!r}")

    version_byte = data[4]
    if version_byte == 0x00:
        return _read_rofl_v1(data)
    elif version_byte == 0x02:
        return _read_rofl_v2(data)
    else:
        raise ValueError(f"Unknown ROFL version byte: 0x{version_byte:02x}")


# ── Metadata → player stats ─────────────────────────────────────────


def extract_players(metadata: dict) -> list[dict]:
    """Parse statsJson from metadata into structured player dicts."""
    stats_raw = metadata.get("statsJson", "[]")
    stats = json.loads(stats_raw) if isinstance(stats_raw, str) else stats_raw

    players = []
    for p in stats:
        players.append({
            "name": p.get("RIOT_ID_GAME_NAME") or p.get("NAME", ""),
            "tagLine": p.get("RIOT_ID_TAG_LINE", ""),
            "champion": p.get("SKIN", ""),
            "team": "blue" if p.get("TEAM") == "100" else "red",
            "kills": int(p.get("CHAMPIONS_KILLED", 0)),
            "deaths": int(p.get("NUM_DEATHS", 0)),
            "assists": int(p.get("ASSISTS", 0)),
            "doubleKills": int(p.get("DOUBLE_KILLS", 0)),
            "tripleKills": int(p.get("TRIPLE_KILLS", 0)),
            "quadraKills": int(p.get("QUADRA_KILLS", 0)),
            "pentaKills": int(p.get("PENTA_KILLS", 0)),
            "baronKills": int(p.get("BARON_KILLS", 0)),
            "dragonKills": int(p.get("DRAGON_KILLS", 0)),
            "heraldKills": int(p.get("RIFT_HERALD_KILLS", 0)),
            "turretsKilled": int(p.get("TURRETS_KILLED", 0)),
            "win": p.get("WIN") == "Win",
        })
    return players


def find_player(players: list[dict], name: str | None) -> dict | None:
    """Find the target player by name (case-insensitive partial match).

    Strips Riot ID tagline (e.g. '#NA1') if present.
    """
    if not name:
        return None
    name_lower = name.split("#")[0].strip().lower()
    for p in players:
        if name_lower in p["name"].lower():
            return p
    return None


# ── Riot API timeline fetching ───────────────────────────────────────


def _get_api_key() -> str:
    key = config.RIOT_API_KEY or os.environ.get("RIOT_API_KEY")
    if not key:
        raise RuntimeError(
            "Riot API key required for event timestamps. "
            "Set RIOT_API_KEY env var or config.RIOT_API_KEY."
        )
    return key


def _match_id_from_game_id(game_id: int, platform: str = "NA1") -> str:
    """Convert numeric game ID to Riot match ID format (e.g. NA1_12345)."""
    return f"{platform}_{game_id}"


def fetch_timeline(match_id: str) -> dict:
    """Fetch match timeline from Riot API."""
    api_key = _get_api_key()
    region = config.RIOT_REGION
    url = f"https://{region}.api.riotgames.com/lol/match/v5/matches/{match_id}/timeline"
    req = Request(url, headers={"X-Riot-Token": api_key, "User-Agent": "Mozilla/5.0"})
    try:
        with urlopen(req, timeout=15) as resp:
            return json.loads(resp.read())
    except HTTPError as e:
        if e.code == 403:
            raise RuntimeError("Riot API key is invalid or expired") from e
        if e.code == 404:
            raise RuntimeError(f"Match {match_id} not found in Riot API") from e
        raise


# ── Timeline → events ───────────────────────────────────────────────

# Riot API event types we care about
_KILL_TYPE = "CHAMPION_KILL"


def _classify_kill(event: dict, target_participant: int | None) -> dict | None:
    """Turn a CHAMPION_KILL event into our event format."""
    killer_id = event.get("killerId", 0)
    victim_id = event.get("victimId", 0)
    assisting = event.get("assistingParticipantIds", [])
    timestamp_ms = event["timestamp"]
    timestamp_s = timestamp_ms / 1000.0

    multi = event.get("multiKillLength", 1)

    # Only capture events where the player gets the kill
    if target_participant is not None:
        is_player_kill = killer_id == target_participant
    else:
        is_player_kill = True

    if not is_player_kill:
        return []

    if multi >= 5:
        etype = "penta_kill"
    elif multi >= 4:
        etype = "quadra_kill"
    elif multi >= 3:
        etype = "triple_kill"
    elif multi >= 2:
        etype = "double_kill"
    else:
        etype = "kill"

    return [{
        "type": etype,
        "timestampMs": timestamp_ms,
        "timestampSec": round(timestamp_s, 2),
        "killerId": killer_id,
        "victimId": victim_id,
        "multiKillLength": multi,
        "assistCount": len(assisting),
        "shutdownBounty": event.get("shutdownBounty", 0),
    }]


def extract_events(timeline: dict, target_participant: int | None = None) -> list[dict]:
    """Extract highlight-worthy events from a Riot API timeline response."""
    events = []

    frames = timeline.get("info", {}).get("frames", [])
    for frame in frames:
        for event in frame.get("events", []):
            etype = event.get("type")

            if etype == _KILL_TYPE:
                classified = _classify_kill(event, target_participant)
                if classified:
                    events.extend(classified)

    events.sort(key=lambda e: e["timestampMs"])
    return events


def resolve_participant_id(timeline: dict, player_name: str) -> int | None:
    """Find a player's participantId from the timeline metadata.

    Strips Riot ID tagline (e.g. '#NA1') if present.
    """
    participants = timeline.get("info", {}).get("participants", [])
    name_lower = player_name.split("#")[0].strip().lower()
    for p in participants:
        pname = p.get("riotIdGameName", "") or p.get("summonerName", "")
        if name_lower in pname.lower():
            return p.get("participantId")
    return None



# ── Assign timing windows ───────────────────────────────────────────

_WINDOW_MAP = {
    "kill": config.KILL_WINDOW,
    "double_kill": config.MULTIKILL_WINDOW,
    "triple_kill": config.MULTIKILL_WINDOW,
    "quadra_kill": config.MULTIKILL_WINDOW,
    "penta_kill": config.MULTIKILL_WINDOW,
}


def assign_windows(events: list[dict]) -> list[dict]:
    """Add clip start/end times based on event type timing windows."""
    for event in events:
        window = _WINDOW_MAP.get(event["type"], config.KILL_WINDOW)
        event["clipStartSec"] = round(max(0, event["timestampSec"] + window[0]), 2)
        event["clipEndSec"] = round(event["timestampSec"] + window[1], 2)
    return events


# ── Deduplication ────────────────────────────────────────────────────

def deduplicate(events: list[dict]) -> list[dict]:
    """Remove events whose clip windows overlap within DEDUP_WINDOW_SECONDS."""
    if not events:
        return events

    deduped = [events[0]]
    for event in events[1:]:
        prev = deduped[-1]
        gap = event["clipStartSec"] - prev["clipEndSec"]
        if gap >= -config.DEDUP_WINDOW_SECONDS:
            deduped.append(event)
        else:
            # Keep the higher-priority event (multi-kills > kills)
            priority = {"penta_kill": 10, "quadra_kill": 9, "triple_kill": 8,
                        "double_kill": 7, "kill": 5}
            if priority.get(event["type"], 0) > priority.get(prev["type"], 0):
                deduped[-1] = event
    return deduped


# ── Main ─────────────────────────────────────────────────────────────


def run(rofl_path: Path, player_name: str | None = None,
        platform: str = "NA1") -> dict:
    """Full Phase 1 pipeline: parse .rofl → fetch timeline → output events."""
    # 1. Parse .rofl binary
    metadata, payload_header = parse_rofl(rofl_path)
    players = extract_players(metadata)
    game_length_ms = metadata.get("gameLength", 0)

    # 2. Determine game ID for API lookup
    game_id = payload_header.get("gameId")
    if not game_id and metadata.get("gameId"):
        game_id = metadata["gameId"]
    if not game_id:
        m = re.search(r'([A-Z0-9]+)-(\d+)\.rofl$', rofl_path.name, re.IGNORECASE)
        if m:
            platform = m.group(1).upper()
            game_id = int(m.group(2))

    result = {
        "source": str(rofl_path),
        "gameVersion": metadata.get("gameVersion", ""),
        "gameLengthMs": game_length_ms,
        "gameLengthSec": round(game_length_ms / 1000.0, 1),
        "players": players,
        "events": [],
    }

    if game_id:
        result["gameId"] = game_id
        result["matchId"] = _match_id_from_game_id(game_id, platform)

    # 3. Fetch timeline and extract events
    target = find_player(players, player_name)
    if target:
        result["targetPlayer"] = target["name"]

    try:
        match_id = result.get("matchId")
        if not match_id:
            print("Warning: no game ID found — cannot fetch timeline", file=sys.stderr)
            return result

        timeline = fetch_timeline(match_id)
        target_pid = None
        if player_name:
            target_pid = resolve_participant_id(timeline, player_name)
            if target_pid is None and target:
                target_pid = resolve_participant_id(timeline, target["name"])

        events = extract_events(timeline, target_pid)
        events = assign_windows(events)
        events = deduplicate(events)
        result["events"] = events

    except RuntimeError as e:
        print(f"Warning: {e}", file=sys.stderr)
        print("Outputting metadata without event timestamps.", file=sys.stderr)

    return result


def main():
    parser = argparse.ArgumentParser(description="Parse .rofl replay → event JSON")
    parser.add_argument("rofl", type=Path, help="Path to .rofl replay file")
    parser.add_argument("--player", "-p", help="Player name to focus on")
    parser.add_argument("--platform", default="NA1",
                        help="Platform code for match ID (default: NA1)")
    parser.add_argument("--out", "-o", type=Path, help="Output JSON path (default: stdout)")
    args = parser.parse_args()

    if not args.rofl.exists():
        print(f"Error: {args.rofl} not found", file=sys.stderr)
        sys.exit(1)

    result = run(args.rofl, player_name=args.player, platform=args.platform)

    output = json.dumps(result, indent=2)
    if args.out:
        args.out.write_text(output, encoding="utf-8")
        print(f"Wrote {len(result['events'])} events to {args.out}")
    else:
        print(output)


if __name__ == "__main__":
    main()
