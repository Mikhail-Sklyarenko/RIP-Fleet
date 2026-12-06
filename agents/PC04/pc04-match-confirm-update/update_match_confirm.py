"""Replace only the match-found confirm detector in three existing files."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

MENU = Path("modules") / "ui_nav" / "menu_labels.py"
FLEET = Path("resources") / "ui_nav" / "wingman_fleet.yaml"
COORDS = Path("resources") / "ui_nav" / "coords_1280x720.yaml"

OLD_ACCEPT = """\
    'result':(540,200,740,280),'lobby':(40,80,240,200),
}


def _ink(image,threshold=140):
"""

NEW_ACCEPT = """\
    'result':(540,200,740,280),'lobby':(40,80,240,200),
}
# Green «ПРИНЯТЬ» plate on the live match-found dialog. The light-ink confirm box
# misses that plate and also catches lettering on the Wingman map grid.
ACCEPT_BUTTON=(572,271,705,326)


def _ink(image,threshold=140):
"""

OLD_PRESENT = """\
def wingman_label_present(frame,name,min_ratio=0.08):
    if name not in WINGMAN_BOXES:
        return False
    return wingman_ink(frame,name)>=min_ratio
"""

NEW_PRESENT = '''\
def match_accept_button(frame,min_ratio=0.45):
    """True when the green accept plate fills the measured button."""
    image=_normalized(frame).convert('RGB').crop(ACCEPT_BUTTON)
    pixels=_flat(image)
    if not pixels:
        return False
    green=0
    for red,g,blue in (pixel[:3] for pixel in pixels):
        if g>150 and g>red+40 and g>blue+15:
            green+=1
    return green/len(pixels)>=min_ratio


def wingman_label_present(frame,name,min_ratio=0.08):
    if name not in WINGMAN_BOXES:
        return False
    if name=='confirm':
        return match_accept_button(frame)
    return wingman_ink(frame,name)>=min_ratio
'''

OLD_FLEET = """\
  searching: {box: [560, 240, 720, 290]}
  confirm: {box: [500, 330, 780, 380]}
  invite: {box: [520, 300, 760, 360]}
"""

NEW_FLEET = """\
  searching: {box: [560, 240, 720, 290]}
  confirm: {box: [572, 271, 705, 326]}
  invite: {box: [520, 300, 760, 360]}
"""

OLD_COORDS = """\
  wingman_confirm:
    - {x: 640, y: 340, rgb: [255, 255, 255], tolerance: 40}
  wingman_result:
"""

NEW_COORDS = """\
  wingman_confirm:
    - {x: 640, y: 340, rgb: [255, 255, 255], tolerance: 40}
    - {x: 640, y: 284, rgb: [58, 184, 85], tolerance: 40}
  wingman_result:
"""

FILES = (
    (MENU, (("accept_button", OLD_ACCEPT, NEW_ACCEPT), ("label_present", OLD_PRESENT, NEW_PRESENT)), True),
    (FLEET, (("confirm_box", OLD_FLEET, NEW_FLEET),), False),
    (COORDS, (("confirm_probe", OLD_COORDS, NEW_COORDS),), False),
)


def _block(text: str, newline: bytes) -> bytes:
    return text.replace("\n", newline.decode("ascii")).encode("utf-8")


def _prepare(root: Path):
    prepared = []
    for relative, edits, is_python in FILES:
        target = root / relative
        if not target.is_file():
            print(f"MISSING {target}")
            return None
        original = target.read_bytes()
        newline = b"\r\n" if b"\r\n" in original else b"\n"
        updated = original
        for name, old_text, new_text in edits:
            old = _block(old_text, newline)
            found = updated.count(old)
            if found != 1:
                print(f"MISMATCH {relative.as_posix()} {name} count={found}")
                return None
            updated = updated.replace(old, _block(new_text, newline), 1)
        try:
            text = updated.decode("utf-8")
            if is_python:
                compile(text, str(target), "exec")
        except (SyntaxError, UnicodeDecodeError) as exc:
            print(f"SYNTAX {exc}")
            return None
        prepared.append((relative, target, original, updated))
    return prepared


def _restore(done) -> None:
    for target, backup, temporary in reversed(done):
        if backup.is_file():
            target.write_bytes(backup.read_bytes())
        if temporary.exists():
            temporary.unlink()


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: update_match_confirm.py <working-folder>", file=sys.stderr)
        return 2
    prepared = _prepare(Path(sys.argv[1]))
    if prepared is None:
        return 1
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_root = Path(sys.argv[1]) / f"backup-match-confirm-{stamp}"
    done = []
    current_temp = None
    try:
        backup_root.mkdir(parents=True, exist_ok=False)
        for relative, target, original, updated in prepared:
            backup = backup_root / relative
            temporary = target.with_name(target.name + ".updating")
            backup.parent.mkdir(parents=True, exist_ok=True)
            backup.write_bytes(original)
            current_temp = temporary
            temporary.write_bytes(updated)
            temporary.replace(target)
            current_temp = None
            done.append((target, backup, temporary))
    except Exception as exc:
        if current_temp is not None and current_temp.exists():
            current_temp.unlink()
        _restore(done)
        print(f"WRITE {exc}")
        return 1
    for target, backup, _temporary in done:
        print(f"backup {backup}")
    print("PATCH_OK_MATCH_CONFIRM")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
