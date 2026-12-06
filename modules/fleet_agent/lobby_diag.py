"""One explicit lobby diagnostic capture. Ordinary AgentService does not call this.

The record stores the capture label, process identity, local SteamID64, and the
evidence level. It does not store tokens, passwords, certificates, or clipboard text.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from core.wingman_fleet.lobby_evidence import analyze_lobby_frame

LABELS = {
    "A": "main_menu",
    "B": "leader_alone",
    "C": "invite_not_accepted",
    "D": "invite_accepted",
    "E": "same_lobby_visual",
    "F": "member_left",
    "G": "lobby_closed",
    "H": "window_covered",
    "I": "cs2_restarted",
    "J": "play_page",
    "K": "wingman_selected",
    "L": "lobby_one_go",
}
_FORBIDDEN = ("agent_token", "fleet_token", "password", "clipboard", "begin private", "private_key")


def collect_diagnostic(*, label: str, grab, identity, steam, window_reason: str = "") -> tuple[dict, object]:
    code = label.strip().upper()
    if code not in LABELS:
        raise ValueError("unknown lobby diagnostic state")
    shot = grab()
    image = getattr(shot, "image", None)
    reason = window_reason or str(getattr(shot, "reason", "") or "")
    width = int(getattr(shot, "width", 0) or 0)
    height = int(getattr(shot, "height", 0) or 0)
    who = identity()
    local = steam()
    token = str(getattr(who, "token", "") or "")
    evidence = analyze_lobby_frame(
        image, process_token=token, local_steam_id64=str(getattr(local, "steam_id64", "") or ""),
        window_reason=reason, width=width, height=height,
    )
    record = {
        "schema": "lobby-observe-1",
        "label": code,
        "situation": LABELS[code],
        "captured_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "process_token": token,
        "cs2_running": bool(getattr(who, "running", False)),
        "window_reason": reason,
        "width": width,
        "height": height,
        "local_steam_id64": evidence.local_steam_id64,
        "identity": str(getattr(local, "identity", "") or ""),
        "evidence": {
            "level": evidence.level,
            "reason": evidence.reason,
            "capture_usable": evidence.capture_usable,
        },
    }
    _require_public(record)
    return record, image


def save_diagnostic(directory: Path, record: dict, image) -> Path:
    """Write one JSON record and, only when a frame was captured, one PNG."""
    _require_public(record)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = str(record.get("captured_at") or "capture").replace(":", "").replace("-", "")
    stem = f"{record['label']}_{stamp}"
    if image is not None:
        image.save(directory / f"{stem}.png")
        record = {**record, "frame_file": f"{stem}.png"}
    path = directory / f"{stem}.json"
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _require_public(record: dict) -> None:
    text = json.dumps(record, ensure_ascii=False).casefold()
    if any(word in text for word in _FORBIDDEN):
        raise ValueError("diagnostic record contains forbidden material")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Capture one passive CS2 lobby diagnostic.")
    parser.add_argument("--state", required=True, choices=sorted(LABELS))
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    from modules.fleet_agent.identity import IdentityProbe
    from modules.fleet_agent.invite_capture import capture_cs2_client, read_cs2_identity

    record, image = collect_diagnostic(
        label=args.state, grab=capture_cs2_client, identity=read_cs2_identity, steam=IdentityProbe().probe,
    )
    path = save_diagnostic(args.out, record, image)
    print(f"label={record['label']} level={record['evidence']['level']} reason={record['evidence']['reason']}")
    print(f"record={path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
