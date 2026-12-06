# Install one prepared stage. Does not start an agent or Coordinator.
# Install: py -3 install.py
# Rollback: py -3 install.py --rollback
from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _text(data: bytes) -> str:
    return data.replace(b"\r\n", b"\n").decode("utf-8")


def _crlf(text: str) -> bytes:
    return text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")


def _newline_problem(data: bytes) -> str:
    crlf = data.count(b"\r\n")
    if data.count(b"\r") != crlf or data.count(b"\n") != crlf or crlf == 0:
        return "newline must stay CRLF without lone LF or CR"
    return ""


def _syntax(path: Path, data: bytes) -> str:
    try:
        compile(_text(data), str(path), "exec")
    except (SyntaxError, UnicodeDecodeError) as exc:
        return str(exc)
    return ""


def _imports(data: bytes) -> list[str]:
    tree = ast.parse(_text(data))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.append(node.module)
    return found


def _missing_modules(root: Path, data: bytes) -> list[str]:
    missing = []
    for name in _imports(data):
        top = name.split(".")[0]
        if top == "__future__" or top in sys.stdlib_module_names:
            continue
        if top in {"modules", "core"}:
            parts = name.split(".")
            module_file = root.joinpath(*parts).with_suffix(".py")
            package_file = root.joinpath(*parts, "__init__.py")
            if not module_file.is_file() and not package_file.is_file():
                missing.append(name)
            continue
        if importlib.util.find_spec(top) is None:
            missing.append(name)
    return missing


def _manifest() -> dict:
    data = json.loads((HERE / "manifest.json").read_text(encoding="utf-8"))
    if not data.get("computer") or not data.get("marker") or not data.get("app"):
        raise SystemExit("MISMATCH manifest")
    return data


def _package_problems(manifest: dict) -> list[str]:
    found = []
    for spec in manifest["files"]:
        if spec.get("mode") == "splice":
            for piece in spec.get("replacements", []):
                if not piece.get("old") or piece.get("old") == piece.get("new"):
                    found.append("PACKAGE empty splice " + spec["relative"])
            continue
        for variant in spec.get("variants", []):
            payload = HERE / variant["payload"]
            if not payload.is_file():
                found.append("MISSING package file " + variant["name"])
                continue
            if _sha256(payload) != variant["result_sha256"]:
                found.append("PACKAGE hash " + variant["name"] + " " + _sha256(payload))
            error = _syntax(payload, payload.read_bytes()) or _newline_problem(payload.read_bytes())
            if error:
                found.append("payload " + variant["name"] + " " + error)
            text = _text(payload.read_bytes())
            for piece in variant.get("must_contain", []):
                if piece not in text:
                    found.append("PACKAGE missing text " + variant["name"])
            for piece in variant.get("must_not_contain", []):
                if piece in text:
                    found.append("PACKAGE forbidden text " + variant["name"] + " " + piece)
    return found


def _backup_matches(root: Path, spec: dict) -> bool:
    gate = spec.get("after_backup")
    if not gate:
        return False
    found = [path for path in root.glob(gate["backup_prefix"] + "*") if path.is_dir()]
    if not found:
        return False
    newest = max(found, key=lambda path: path.name)
    backed = newest / spec["relative"]
    return backed.is_file() and _sha256(backed) == gate["source_sha256"]


def _apply_splice(text: str, replacements: list[dict]) -> str | None:
    updated = text
    for piece in replacements:
        old, new = piece["old"], piece["new"]
        if updated.count(old) != 1:
            return None
        updated = updated.replace(old, new, 1)
    return updated


def _plan(root: Path, manifest: dict) -> tuple[list[dict], list[str]]:
    planned, problems = [], []
    for spec in manifest["files"]:
        path = root / spec["relative"]
        if not path.is_file():
            problems.append("MISSING " + str(path))
            continue
        raw = path.read_bytes()
        actual = _sha_bytes(raw)
        text = _text(raw)
        refused = spec.get("refused", {})
        if actual in refused:
            problems.append("MISMATCH " + str(path) + "\n" + refused[actual] + "\nactual_sha256 " + actual)
            continue
        if spec.get("mode") == "splice":
            planned_one, problem = _plan_splice(root, spec, path, actual, text)
        else:
            planned_one, problem = _plan_copy(root, spec, path, actual)
        if problem:
            problems.append(problem)
        elif planned_one:
            planned.append(planned_one)
    return planned, problems


def _plan_copy(root: Path, spec: dict, path: Path, actual: str) -> tuple[dict | None, str]:
    by_result = {item["result_sha256"]: item for item in spec["variants"]}
    by_source = {item["source_sha256"]: item for item in spec["variants"]}
    later = set(spec.get("later", []))
    if actual in by_result:
        return {"path": path, "action": "current", "spec": spec}, ""
    if actual in later:
        return {"path": path, "action": "later", "spec": spec}, ""
    if actual not in by_source:
        known = []
        for item in spec["variants"]:
            known.append("source " + item["name"] + " " + item["source_sha256"])
            known.append("result " + item["name"] + " " + item["result_sha256"])
        return None, "MISMATCH " + str(path) + "\nactual_sha256 " + actual + "\n" + "\n".join(known)
    variant = by_source[actual]
    payload = HERE / variant["payload"]
    missing = _missing_modules(root, payload.read_bytes())
    if missing:
        return None, "MISMATCH missing modules for " + str(path) + "\n" + "\n".join(missing)
    return {
        "path": path, "action": "update", "spec": spec, "variant": variant,
        "payload": payload, "data": payload.read_bytes(),
    }, ""


def _plan_splice(root: Path, spec: dict, path: Path, actual: str, text: str) -> tuple[dict | None, str]:
    for piece in spec.get("require_contains", []):
        if piece not in text:
            return None, "MISMATCH " + str(path) + "\nmissing " + piece + "\nactual_sha256 " + actual
    sources = set(spec.get("sources", []))
    allowed = actual in sources or _backup_matches(root, spec)
    already = all(piece in text for piece in spec.get("already_contains", []))
    later = all(piece in text for piece in spec.get("later_contains", [])) if spec.get("later_contains") else False
    if later and allowed:
        return {"path": path, "action": "later", "spec": spec}, ""
    if already and allowed and not later:
        old_present = any(text.count(piece["old"]) == 1 for piece in spec.get("replacements", []))
        if not old_present:
            return {"path": path, "action": "current", "spec": spec}, ""
    if not allowed:
        return None, (
            "MISMATCH " + str(path)
            + "\nstage source is not confirmed\nactual_sha256 " + actual
            + "\nsource " + " ".join(spec.get("sources", []))
        )
    updated = _apply_splice(text, spec.get("replacements", []))
    if updated is None:
        return None, "MISMATCH " + str(path) + "\nsplice anchor differs\nactual_sha256 " + actual
    for piece in spec.get("result_contains", []):
        if piece not in updated:
            return None, "MISMATCH splice result missing " + piece
    for piece in spec.get("result_absent", []):
        if piece in updated:
            return None, "MISMATCH splice result contains " + piece
    data = _crlf(updated)
    error = _syntax(path, data) or _newline_problem(data)
    if error:
        return None, "MISMATCH splice " + error
    missing = _missing_modules(root, data)
    if missing:
        return None, "MISMATCH missing modules for " + str(path) + "\n" + "\n".join(missing)
    return {"path": path, "action": "update", "spec": spec, "data": data}, ""


def _restore(backup: Path, root: Path) -> None:
    for stored in backup.rglob("*.py"):
        relative = stored.relative_to(backup)
        destination = root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(stored, destination)


def _latest_backup(root: Path, prefix: str) -> Path | None:
    found = [path for path in root.glob(prefix + "*") if path.is_dir()]
    return max(found, key=lambda path: path.name) if found else None


def _args(argv: list[str]) -> tuple[Path, bool]:
    manifest = _manifest()
    root, rollback, index = Path(manifest["app"]), False, 0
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


def main() -> int:
    if sys.version_info < (3, 10):
        print("MISMATCH python " + sys.version)
        return 1
    manifest = _manifest()
    root, rollback = _args(sys.argv[1:])
    prefix = manifest["backup_prefix"]
    if rollback:
        backup = _latest_backup(root, prefix)
        if backup is None:
            print("MISSING backup under " + str(root))
            return 1
        _restore(backup, root)
        print("RESTORED " + str(backup))
        return 0
    problems = _package_problems(manifest)
    if problems:
        print("\n\n".join(problems))
        return 1
    planned, problems = _plan(root, manifest)
    if problems:
        print("\n\n".join(problems))
        return 1
    updates = [item for item in planned if item["action"] == "update"]
    if not updates:
        if any(item["action"] == "later" for item in planned):
            print("ALREADY_LATER")
        else:
            print("ALREADY")
        print(manifest["marker"])
        return 0
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    backup = root / (prefix + stamp)
    for item in updates:
        destination = backup / item["spec"]["relative"]
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item["path"], destination)
    try:
        for item in updates:
            item["path"].write_bytes(item["data"])
            written = item["path"].read_bytes()
            error = _syntax(item["path"], written) or _newline_problem(written)
            if error:
                raise RuntimeError(error)
            if item.get("variant") and _sha_bytes(written) != item["variant"]["result_sha256"]:
                raise RuntimeError("copy mismatch " + item["spec"]["relative"])
            original = (backup / item["spec"]["relative"]).read_bytes()
            if b"class _LeaderSearchCancel" in original and b"class _LeaderSearchCancel" not in written:
                raise RuntimeError("lost _LeaderSearchCancel")
            missing = _missing_modules(root, written)
            if missing:
                raise RuntimeError("missing modules " + ", ".join(missing))
            print("result_sha256 " + item["spec"]["relative"] + " " + _sha_bytes(written))
    except Exception as exc:
        _restore(backup, root)
        print("RESTORED " + str(exc))
        return 1
    print("backup " + str(backup))
    print(manifest["marker"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
