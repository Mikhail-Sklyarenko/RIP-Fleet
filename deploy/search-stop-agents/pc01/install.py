# Install this computer's prepared files. Does not start an agent or Coordinator.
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

APP = Path(r"C:\Users\Operator\Downloads\R.I.P.-Panel")
PC = "PC01"
MARKER = "PATCH_OK_PC01_SEARCH_STOP"
HERE = Path(__file__).resolve().parent


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _newline_problem(path: Path) -> str:
    raw = path.read_bytes()
    crlf = raw.count(b"\r\n")
    if raw.count(b"\r") != crlf or raw.count(b"\n") != crlf or crlf == 0:
        return "newline must stay CRLF without lone LF or CR"
    return ""


def _syntax(path: Path) -> str:
    try:
        source = path.read_bytes().replace(b"\r\n", b"\n").decode("utf-8")
        compile(source, str(path), "exec")
    except (SyntaxError, UnicodeDecodeError) as exc:
        return str(exc)
    return ""


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_bytes().replace(b"\r\n", b"\n").decode("utf-8"))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.append(node.module)
    return found


def _missing_modules(root: Path, path: Path) -> list[str]:
    missing = []
    for name in _imports(path):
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
    path = HERE / "manifest.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("computer") != PC:
        raise SystemExit("MISMATCH manifest computer")
    return data


def _package_problems(manifest: dict) -> list[str]:
    found = []
    for spec in manifest["files"]:
        for variant in spec["variants"]:
            payload = HERE / variant["payload"]
            baseline = HERE / variant["baseline"]
            if not payload.is_file() or not baseline.is_file():
                found.append("MISSING package file for " + variant["name"])
                continue
            if _sha256(payload) != variant["result_sha256"]:
                found.append("PACKAGE hash " + variant["name"] + " " + _sha256(payload))
            if _sha256(baseline) != variant["source_sha256"]:
                found.append("BASELINE hash " + variant["name"] + " " + _sha256(baseline))
            for label, file in (("payload", payload), ("baseline", baseline)):
                error = _syntax(file) or _newline_problem(file)
                if error:
                    found.append(label + " " + variant["name"] + " " + error)
            text = payload.read_text(encoding="utf-8")
            for piece in variant.get("must_contain", []):
                if piece not in text:
                    found.append("PACKAGE missing text " + variant["name"])
            for piece in variant.get("must_not_contain", []):
                if piece in text:
                    found.append("PACKAGE forbidden text " + variant["name"] + " " + piece)
    return found


def _plan(root: Path, manifest: dict) -> tuple[list[dict], list[str]]:
    planned, problems = [], []
    for spec in manifest["files"]:
        path = root / spec["relative"]
        if not path.is_file():
            problems.append("MISSING " + str(path))
            continue
        actual = _sha256(path)
        by_result = {item["result_sha256"]: item for item in spec["variants"]}
        by_source = {item["source_sha256"]: item for item in spec["variants"]}
        refused = spec.get("refused", {})
        if actual in by_result:
            planned.append({"path": path, "action": "current", "spec": spec})
        elif actual in refused:
            problems.append(
                "MISMATCH " + str(path)
                + "\n" + refused[actual]
                + "\nactual_sha256 " + actual
            )
        elif actual in by_source:
            variant = by_source[actual]
            payload = HERE / variant["payload"]
            missing = _missing_modules(root, payload)
            if missing:
                problems.append(
                    "MISMATCH missing modules for " + str(path) + "\n" + "\n".join(missing)
                )
                continue
            planned.append({
                "path": path, "action": "update", "spec": spec,
                "variant": variant, "payload": payload,
            })
        else:
            known = []
            for item in spec["variants"]:
                known.append("source " + item["name"] + " " + item["source_sha256"])
                known.append("result " + item["name"] + " " + item["result_sha256"])
            problems.append(
                "MISMATCH " + str(path)
                + "\nactual_sha256 " + actual
                + "\n" + "\n".join(known)
            )
    return planned, problems


def _restore(backup: Path, root: Path) -> None:
    for stored in backup.rglob("*.py"):
        relative = stored.relative_to(backup)
        destination = root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(stored, destination)


def _latest_backup(root: Path) -> Path | None:
    found = [path for path in root.glob("backup-" + PC.lower() + "-search-stop-*") if path.is_dir()]
    return max(found, key=lambda path: path.name) if found else None


def _args(argv: list[str]) -> tuple[Path, bool]:
    root, rollback, index = APP, False, 0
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
    root, rollback = _args(sys.argv[1:])
    if rollback:
        backup = _latest_backup(root)
        if backup is None:
            print("MISSING backup under " + str(root))
            return 1
        _restore(backup, root)
        print("RESTORED " + str(backup))
        return 0
    manifest = _manifest()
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
        print("ALREADY")
        print(MARKER)
        return 0
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    backup = root / ("backup-" + PC.lower() + "-search-stop-" + stamp)
    for item in updates:
        destination = backup / item["spec"]["relative"]
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item["path"], destination)
    try:
        for item in updates:
            shutil.copy2(item["payload"], item["path"])
            error = _syntax(item["path"]) or _newline_problem(item["path"])
            if error:
                raise RuntimeError(error)
            if _sha256(item["path"]) != item["variant"]["result_sha256"]:
                raise RuntimeError("copy mismatch " + item["spec"]["relative"])
            missing = _missing_modules(root, item["path"])
            if missing:
                raise RuntimeError("missing modules " + ", ".join(missing))
    except Exception as exc:
        _restore(backup, root)
        print("RESTORED " + str(exc))
        return 1
    print("backup " + str(backup))
    print(MARKER)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
