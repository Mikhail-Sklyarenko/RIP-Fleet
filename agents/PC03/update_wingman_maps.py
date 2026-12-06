"""Replace only the Wingman MAPS table in modules/fleet_agent/lobby_coords.py."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

RELATIVE = Path("modules") / "fleet_agent" / "lobby_coords.py"

OLD = """\
MAPS = (
    ("Debris", 334, 144),
    ("El Dorado", 472, 144),
    ("Poseidon", 611, 144),
    ("Overpass", 749, 144),
    ("Vertigo", 886, 144),
    ("Nuke", 1027, 144),
    ("Inferno", 1159, 144),
)
"""

NEW = """\
MAPS = (
    ("Cobblestone", 422, 130),
    ("Inferno", 639, 130),
    ("Nuke", 857, 130),
    ("Overpass", 1075, 130),
    ("Vertigo", 422, 399),
    ("Debris", 639, 399),
    ("El Dorado", 857, 399),
    ("Poseidon", 1075, 399),
)
"""


def _block(text: str, newline: bytes) -> bytes:
    return text.replace("\n", newline.decode("ascii")).encode("utf-8")


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: update_wingman_maps.py <working-folder>", file=sys.stderr)
        return 2
    root = Path(sys.argv[1])
    target = root / RELATIVE
    if not target.is_file():
        print(f"MISSING {target}")
        return 1
    data = target.read_bytes()
    newline = b"\r\n" if b"\r\n" in data else b"\n"
    old = _block(OLD, newline)
    new = _block(NEW, newline)
    found = data.count(old)
    if found != 1:
        print(f"MISMATCH {RELATIVE.as_posix()} count={found}")
        return 1
    updated = data.replace(old, new, 1)
    try:
        compile(updated.decode("utf-8"), str(target), "exec")
    except (SyntaxError, UnicodeDecodeError) as exc:
        print(f"SYNTAX {exc}")
        return 1
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = root / f"backup-wingman-maps-{stamp}" / RELATIVE
    temporary = target.with_name("lobby_coords.py.updating")
    try:
        backup.parent.mkdir(parents=True, exist_ok=False)
        backup.write_bytes(data)
        temporary.write_bytes(updated)
        temporary.replace(target)
    except Exception as exc:
        if temporary.exists():
            temporary.unlink()
        print(f"WRITE {exc}")
        return 1
    print(f"backup {backup}")
    print("PATCH_OK_WINGMAN_MAPS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
