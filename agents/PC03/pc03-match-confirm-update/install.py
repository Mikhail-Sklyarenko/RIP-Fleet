"""Install the PC-03 match-confirm detector. Does not start the agent.

Replacements come from the PC-02 installer, update_match_confirm.py.
Only its three existing anchors are edited. Any other text is left as it is.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

APP = Path(r"C:\CS2_Agent_PC03")
HERE = Path(__file__).resolve().parent
BACKUP_PREFIX = "backup-match-confirm-"


def _load():
    spec = importlib.util.spec_from_file_location(
        "pc03_match_confirm", HERE / "update_match_confirm.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PATCH = _load()


def _root(argv: list[str]) -> tuple[Path, bool]:
    rollback = False
    root = APP
    index = 0
    while index < len(argv):
        item = argv[index]
        if item == "--rollback":
            rollback = True
        elif item == "--root":
            index += 1
            if index >= len(argv):
                raise SystemExit("usage: install.py [--rollback] [--root APP]")
            root = Path(argv[index])
        else:
            raise SystemExit("usage: install.py [--rollback] [--root APP]")
        index += 1
    return root, rollback


def _latest_backup(root: Path) -> Path | None:
    found = [path for path in root.glob(BACKUP_PREFIX + "*") if path.is_dir()]
    return max(found, key=lambda path: path.name) if found else None


def _already(root: Path) -> bool:
    seen = False
    for relative, edits, _is_python in PATCH.FILES:
        target = root / relative
        if not target.is_file():
            return False
        data = target.read_bytes()
        newline = b"\r\n" if b"\r\n" in data else b"\n"
        seen = True
        for _name, old_text, new_text in edits:
            if data.count(PATCH._block(old_text, newline)) != 0:
                return False
            if data.count(PATCH._block(new_text, newline)) != 1:
                return False
    return seen


def _install(root: Path) -> int:
    if _already(root):
        print("ALREADY_PATCHED_PC03_MATCH_CONFIRM")
        return 0
    sys.argv = [str(HERE / "update_match_confirm.py"), str(root)]
    code = PATCH.main()
    if code == 0:
        print("PATCH_OK_PC03_MATCH_CONFIRM")
    return code


def _rollback(root: Path) -> int:
    backup = _latest_backup(root)
    if backup is None:
        print("MISSING backup-match-confirm")
        return 1
    prepared = PATCH._prepare(backup)
    if prepared is None:
        return 1
    live = []
    for relative, _target, original, updated in prepared:
        current = root / relative
        if not current.is_file():
            print(f"MISSING {current}")
            return 1
        if current.read_bytes() != updated:
            print(f"MISMATCH {relative.as_posix()} changed after install")
            return 1
        live.append((current, original))
    for current, original in live:
        temporary = current.with_name(current.name + ".updating")
        temporary.write_bytes(original)
        temporary.replace(current)
    menu = root / PATCH.MENU
    try:
        compile(menu.read_text(encoding="utf-8"), str(menu), "exec")
    except (OSError, SyntaxError, UnicodeDecodeError) as exc:
        print(f"SYNTAX {exc}")
        return 1
    print(f"RESTORED {backup}")
    print("ROLLBACK_OK_PC03_MATCH_CONFIRM")
    return 0


def main() -> int:
    root, rollback = _root(sys.argv[1:])
    if rollback:
        return _rollback(root)
    return _install(root)


if __name__ == "__main__":
    sys.exit(main())
