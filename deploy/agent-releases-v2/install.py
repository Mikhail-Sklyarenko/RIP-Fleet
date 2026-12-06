"""Install one prepared agent release, or roll it back.

The gate is the SHA-256 of each file. A later stage also requires the receipt
written by the previous stage. Nothing here starts or stops a process.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path


HERE = Path(__file__).resolve().parent
RECEIPT_DIR = "rip-release"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fail(message: str, code: int = 2) -> None:
    print(f"RESULT MISMATCH {message}")
    raise SystemExit(code)


def crlf_ok(data: bytes) -> bool:
    return b"\n" not in data.replace(b"\r\n", b"")


def load_manifest() -> dict:
    return json.loads((HERE / "manifest.json").read_text(encoding="utf-8"))


def receipt_path(root: Path, name: str) -> Path:
    return root / RECEIPT_DIR / name


def read_receipt(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def valid_hash(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def require_stage1_receipt(root: Path, manifest: dict) -> dict:
    spec = manifest.get("requires_receipt") or {}
    path = receipt_path(root, str(spec.get("name") or "stage1-receipt.json"))
    receipt = read_receipt(path)
    if receipt is None:
        fail(f"stage 1 receipt is missing or unreadable: {path}")
    if receipt.get("computer") != manifest["computer"]:
        fail("stage 1 receipt is for a different computer")
    if receipt.get("release") != spec.get("release"):
        fail("stage 1 receipt is for a different release")
    if int(receipt.get("stage") or 0) != 1:
        fail("stage 1 receipt has the wrong stage")
    listed = receipt.get("files")
    if not isinstance(listed, list):
        fail("stage 1 receipt has no file list")
    by_rel = {}
    for item in listed:
        if not isinstance(item, dict):
            fail("stage 1 receipt file entry is invalid")
        relative = str(item.get("relative") or "")
        if not valid_hash(item.get("source_sha256")) or not valid_hash(item.get("result_sha256")):
            fail(f"stage 1 receipt hash is invalid for {relative}")
        by_rel[relative] = item
    for item in manifest["files"]:
        found = by_rel.get(item["relative"])
        if found is None:
            fail(f"stage 1 receipt does not list {item['relative']}")
        if found["result_sha256"] != item["source_sha256"]:
            fail(f"stage 1 receipt result does not match this stage source for {item['relative']}")
    return receipt


def check_imports(root: Path, relative: str, source: str) -> None:
    tree = ast.parse(source)
    missing = []
    for node in ast.walk(tree):
        module = None
        if isinstance(node, ast.ImportFrom) and node.level == 0:
            module = node.module or ""
        elif isinstance(node, ast.Import):
            module = node.names[0].name
        if not module or not (module.startswith("core.") or module.startswith("modules.")):
            continue
        parts = module.split(".")
        candidate = root.joinpath(*parts)
        if candidate.with_suffix(".py").is_file() or (candidate / "__init__.py").is_file():
            continue
        missing.append(module)
    if missing:
        fail(f"{relative} imports missing modules: {', '.join(sorted(set(missing)))}")


def classify(root: Path, manifest: dict) -> list[str]:
    states = []
    later = set(manifest.get("later") or [])
    for item in manifest["files"]:
        path = root / item["relative"]
        if not path.is_file():
            fail(f"missing {item['relative']}")
        current = sha256(path)
        if current == item["result_sha256"]:
            states.append("result")
        elif current == item["source_sha256"]:
            states.append("source")
        elif current in later:
            states.append("later")
        else:
            fail(
                f"{item['relative']} hash {current} is neither the expected source "
                f"{item['source_sha256']} nor the result {item['result_sha256']}"
            )
    return states


def write_receipt(root: Path, manifest: dict, backup: Path | None) -> None:
    name = manifest["receipt"]
    target = receipt_path(root, name)
    target.parent.mkdir(parents=True, exist_ok=True)
    body = {
        "computer": manifest["computer"],
        "release": manifest["release"],
        "stage": manifest["stage"],
        "backup": "" if backup is None else str(backup),
        "files": [
            {
                "relative": item["relative"],
                "source_sha256": item["source_sha256"],
                "result_sha256": item["result_sha256"],
            }
            for item in manifest["files"]
        ],
    }
    target.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")


def install(root: Path, manifest: dict) -> None:
    if manifest["stage"] == 1:
        other = receipt_path(root, "stage2-receipt.json")
        if other.is_file():
            print("RESULT STAGE2_PRESENT stage 1 is refused while stage 2 is installed")
            raise SystemExit(3)
    if manifest.get("requires_receipt"):
        require_stage1_receipt(root, manifest)
    payloads = []
    for item in manifest["files"]:
        payload = HERE / item["payload"]
        data = payload.read_bytes()
        if not crlf_ok(data):
            fail(f"payload {item['relative']} is not CRLF")
        digest = hashlib.sha256(data).hexdigest()
        if digest != item["result_sha256"]:
            fail(f"payload hash for {item['relative']} does not match the manifest")
        source = data.decode("utf-8")
        ast.parse(source)
        check_imports(root, item["relative"], source)
        payloads.append((item, data))
    states = classify(root, manifest)
    if all(state == "result" for state in states):
        print(f"RESULT ALREADY {manifest['marker']}")
        return
    if all(state == "later" for state in states):
        print(f"RESULT ALREADY_LATER {manifest['marker']}")
        raise SystemExit(0)
    if not all(state == "source" for state in states):
        fail("files are a mix of source, result, and later versions")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    backup = root.parent / f"{manifest['backup_prefix']}{stamp}"
    try:
        for item, _data in payloads:
            relative = item["relative"]
            destination = backup / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / relative, destination)
            if sha256(destination) != item["source_sha256"]:
                raise RuntimeError(f"backup hash mismatch for {relative}")
        for item, data in payloads:
            (root / item["relative"]).write_bytes(data)
        for item, _data in payloads:
            if sha256(root / item["relative"]) != item["result_sha256"]:
                raise RuntimeError(f"result hash mismatch for {item['relative']}")
        write_receipt(root, manifest, backup)
    except Exception as exc:
        for item, _data in payloads:
            saved = backup / item["relative"]
            if saved.is_file():
                shutil.copy2(saved, root / item["relative"])
        print(f"RESULT MISMATCH install failed and the previous files were restored: {exc}")
        raise SystemExit(2) from exc
    print(f"RESULT ACCEPT {manifest['marker']}")


def rollback(root: Path, manifest: dict) -> None:
    if manifest["stage"] == 1 and receipt_path(root, "stage2-receipt.json").is_file():
        print("RESULT ROLLBACK_REFUSED stage 2 is still installed")
        raise SystemExit(3)
    path = receipt_path(root, manifest["receipt"])
    receipt = read_receipt(path)
    if receipt is None:
        print("RESULT ROLLBACK_REFUSED receipt is missing")
        raise SystemExit(3)
    if receipt.get("computer") != manifest["computer"] or receipt.get("release") != manifest["release"]:
        print("RESULT ROLLBACK_REFUSED receipt does not belong to this package")
        raise SystemExit(3)
    backup = Path(str(receipt.get("backup") or ""))
    files = receipt.get("files")
    if not isinstance(files, list) or not backup:
        print("RESULT ROLLBACK_REFUSED receipt has no backup")
        raise SystemExit(3)
    for item in files:
        relative = str(item.get("relative") or "")
        saved = backup / relative
        source = str(item.get("source_sha256") or "")
        if not saved.is_file() or sha256(saved) != source:
            print(f"RESULT ROLLBACK_REFUSED backup hash mismatch for {relative}")
            raise SystemExit(3)
    for item in files:
        relative = str(item["relative"])
        shutil.copy2(backup / relative, root / relative)
        if sha256(root / relative) != item["source_sha256"]:
            print(f"RESULT ROLLBACK_REFUSED restored hash mismatch for {relative}")
            raise SystemExit(3)
    path.unlink()
    print(f"RESULT ROLLED_BACK {manifest['marker']}")


def main() -> None:
    if sys.version_info < (3, 10):
        print("RESULT MISMATCH Python 3.10 or newer is required")
        raise SystemExit(2)
    manifest = load_manifest()
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=manifest["app"])
    parser.add_argument("--rollback", action="store_true")
    args = parser.parse_args()
    root = Path(args.root)
    if not root.is_dir():
        fail(f"application directory does not exist: {root}")
    if args.rollback:
        rollback(root, manifest)
    else:
        install(root, manifest)


if __name__ == "__main__":
    main()
