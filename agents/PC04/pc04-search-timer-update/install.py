"""Install the PC-04 search-timer files. Does not start the agent."""
from __future__ import annotations

import hashlib
import shutil
import sys
from datetime import datetime
from pathlib import Path

APP = Path(r"C:\CS2_Agent_PC04")
HERE = Path(__file__).resolve().parent
EXPECTED = {
    "core/wingman_fleet/models.py":
        "3548765d258f78471744a679e7cddd92313544a1afc55d8acaec2e5a7bd7ae8b",
    "modules/fleet_agent/live.py":
        "89a28b4a3f8d7e907cacef22b3de57e3bc6ce8d7f49970d132b53a606c635338",
}
PAYLOAD = {
    "core/wingman_fleet/models.py": HERE / "payload" / "models.py",
    "modules/fleet_agent/live.py": HERE / "payload" / "live.py",
    "modules/fleet_agent/search_timer.py": HERE / "payload" / "search_timer.py",
}
NEW_FILE = "modules/fleet_agent/search_timer.py"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _syntax(path: Path) -> str:
    try:
        compile(path.read_text(encoding="utf-8"), str(path), "exec")
    except SyntaxError as exc:
        return f"{path.name}:{exc.lineno}: {exc.msg}"
    return ""


def _diff(expected: Path, actual: Path) -> str:
    import difflib
    left = expected.read_text(encoding="utf-8").splitlines()
    right = actual.read_text(encoding="utf-8").splitlines()
    lines = list(difflib.unified_diff(
        left, right, fromfile="attached " + expected.name, tofile="working " + actual.name, lineterm="", n=2,
    ))
    if len(lines) > 80:
        lines = lines[:80] + ["... diff truncated ..."]
    return "\n".join(lines)


def _problems() -> list[str]:
    found = []
    for relative, digest in EXPECTED.items():
        path = APP / relative
        baseline = HERE / "baseline" / Path(relative).name
        if not path.is_file():
            found.append(f"MISSING {path}")
            continue
        actual = _sha256(path)
        if actual != digest:
            found.append(
                f"MISMATCH {path}\nexpected_sha256 {digest}\nactual_sha256   {actual}\n{_diff(baseline, path)}"
            )
    new_path = APP / NEW_FILE
    if new_path.exists():
        found.append(
            f"MISMATCH {new_path}\nexpected absent\nactual_sha256 {_sha256(new_path)}"
        )
    for relative, payload in PAYLOAD.items():
        if not payload.is_file():
            found.append(f"MISSING package file {payload}")
            continue
        error = _syntax(payload)
        if error:
            found.append(f"SYNTAX {relative} {error}")
    return found


def _restore(backup: Path, created_new: bool) -> None:
    for relative in EXPECTED:
        shutil.copy2(backup / relative, APP / relative)
    if created_new:
        target = APP / NEW_FILE
        if target.exists():
            target.unlink()


def main() -> int:
    problems = _problems()
    if problems:
        print("\n\n".join(problems))
        return 1
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    backup = APP / f"backup-pc04-search-timer-{stamp}"
    for relative in EXPECTED:
        destination = backup / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(APP / relative, destination)
    created_new = False
    try:
        for relative, payload in PAYLOAD.items():
            destination = APP / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(payload, destination)
            if relative == NEW_FILE:
                created_new = True
            error = _syntax(destination)
            if error:
                raise RuntimeError(error)
            if _sha256(destination) != _sha256(payload):
                raise RuntimeError(f"copy mismatch {relative}")
    except Exception as exc:
        _restore(backup, created_new)
        print(f"RESTORED {exc}")
        return 1
    print(f"backup {backup}")
    print("PATCH_OK_PC04_TIMER")
    return 0


if __name__ == "__main__":
    sys.exit(main())
