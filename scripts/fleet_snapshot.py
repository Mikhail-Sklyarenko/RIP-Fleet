#!/usr/bin/env python3
"""Review and publish the source snapshot of one Windows Fleet agent."""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import socket
import stat
import subprocess
import sys
import tempfile

ROOTS = {
    "PC02": Path(r"C:\CS2_Agent_PC02\app"),
    "PC03": Path(r"C:\CS2_Agent_PC03"),
    "PC04": Path(r"C:\CS2_Agent_PC04"),
}
REMOTE = "https://github.com/Mikhail-Sklyarenko/RIP-Fleet.git"
SOURCE_DIRS = {"config", "core", "modules", "resources", "scripts", "tests", "tools"}
ROOT_FILES = {"main.py", "requirements.txt", "pyproject.toml", "pytest.ini", "README.md"}
TEXT_SUFFIXES = {".py", ".pyw", ".txt", ".json", ".yaml", ".yml", ".toml", ".ini", ".md"}
RESOURCE_SUFFIXES = {".png", ".jpg", ".jpeg", ".ico", ".cfg", ".vcfg"}
EXCLUDED_PARTS = {
    "artifacts", "backup", "backups", "cache", "captures", "certs", "credentials", "data",
    "dist", "evidence", "exports", "fixtures", "logs", "mafiles", "node_modules", "screenshots",
    "secrets", "steam", "userdata", "vault", "venv", "__pycache__",
}
SENSITIVE_NAMES = re.compile(
    r"(?i)(?:^|[_.-])(?:backup|before|accounts?|logpass|secret|credentials?|tokens?|"
    r"passwords?|private|roster|journal|session|receipt)(?:[_.-]|$)"
)
CONTENT_CHECKS = {
    "key or access token": re.compile(
        r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----|github_pat_[A-Za-z0-9_]{35,}"
        r"|gh[pousr]_[A-Za-z0-9]{30,}|AKIA[A-Z0-9]{16}|[0-9]{7,12}:[A-Za-z0-9_-]{33,}"
        r"|eyJ[A-Za-z0-9_-]{14,}\.[A-Za-z0-9_-]{14,}\.[A-Za-z0-9_-]{14,}",
        re.I,
    ),
    "credential literal": re.compile(
        r"""(?im)\b(?:password|passwd|token|api[_-]?key|shared_secret|identity_secret|"""
        r"""operator_token|pair_code|enroll_code|friend_code|secret|chat_id)\b["']?"""
        r"""\s*[:=]\s*["']([^"'\r\n]{4,})["']"""
    ),
    "embedded account or deployment data": re.compile(
        r"(?i)\b7656119[0-9]{10}\b|C:(?:[\\/])+Users(?:[\\/])+[\w.-]+"
        r"|\b(?:192\.168|172\.(?:1[6-9]|2[0-9]|3[01]))\.[0-9]+\.[0-9]+"
        r"|\b10\.(?!255\.255\.255\b)[0-9]+\.[0-9]+\.[0-9]+"
        r"|[\w.+-]+@[\w.-]+\.[a-z]{2,}\b"
    ),
}
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_SNAPSHOT_BYTES = 32 * 1024 * 1024


def allowed(name: str) -> bool:
    path = PurePosixPath(name)
    if path.as_posix() != name or path.is_absolute():
        return False
    if not all(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", part)
               and not part.endswith(".") and not Path(part).is_reserved()
               for part in path.parts):
        return False
    if name in ROOT_FILES:
        return True
    if len(path.parts) < 2 or path.parts[0] not in SOURCE_DIRS:
        return False
    if any(part.lower() in EXCLUDED_PARTS or part.lower().startswith(("backup-", "backup_"))
           for part in path.parts[1:-1]):
        return False
    suffix = path.suffix.lower()
    if path.parts[0] == "config" and suffix not in {".py", ".pyw"}:
        return bool(re.search(r"\.(?:example|sample)\.(?:json|ya?ml|toml)$", name))
    if suffix in {".py", ".pyw"}:
        return not any(marker in path.name.lower() for marker in (".before-", ".backup-"))
    return (not SENSITIVE_NAMES.search(path.name)
            and (suffix in TEXT_SUFFIXES or (
                path.parts[0] == "resources" and suffix in RESOURCE_SUFFIXES)))


def check_path(path: Path) -> os.stat_result:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise ValueError(f"Symbolic link or reparse point: {path.name}")
    return info


def validate_root(root: Path) -> None:
    for part in (*reversed(root.parents), root):
        if not stat.S_ISDIR(check_path(part).st_mode):
            raise ValueError("Source root is not a directory")
    for marker in ("main.py", "modules/fleet_agent/service.py"):
        read_source(root, marker)


def read_source(root: Path, name: str) -> bytes:
    if not allowed(name):
        raise ValueError(f"Source path is outside the publication policy: {name!r}")
    path = root
    for part in PurePosixPath(name).parts:
        path /= part
        info = check_path(path)
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES:
        raise ValueError(f"Unsupported file or size: {name}")
    with path.open("rb") as stream:
        data = stream.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(f"File exceeds the size limit: {name}")
    if path.suffix.lower() not in RESOURCE_SUFFIXES:
        content = data.decode("utf-8-sig")
        if "\0" in content:
            raise ValueError(f"Unexpected binary content: {name}")
        for label, pattern in CONTENT_CHECKS.items():
            match = pattern.search(content)
            if match:
                line = content.count("\n", 0, match.start()) + 1
                raise ValueError(f"Review {name}:{line} ({label})")
    return data


def discover(root: Path) -> list[str]:
    paths = [name for name in ROOT_FILES if (root / name).is_file()]
    for folder in SOURCE_DIRS:
        base = root / folder
        if not base.exists() or not stat.S_ISDIR(check_path(base).st_mode):
            continue
        def fail(error: OSError) -> None:
            raise error
        for current, dirs, names in os.walk(base, onerror=fail):
            parent = Path(current)
            dirs[:] = [
                d for d in dirs if not d.startswith(".") and d.lower() not in EXCLUDED_PARTS
                and not (parent / d).is_symlink()
                and not getattr((parent / d).lstat(), "st_file_attributes", 0) & 0x400
                and not d.lower().startswith(("backup-", "backup_"))
            ]
            paths.extend((parent / name).relative_to(root).as_posix() for name in names)
    return sorted(filter(allowed, paths))


def json_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def declared_version(files: dict[str, bytes], path: str, symbol: str, kind: type) -> object:
    if path in files:
        for node in ast.parse(files[path]).body:
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
                if type(node.value.value) is kind and any(
                    isinstance(target, ast.Name) and target.id == symbol for target in node.targets
                ):
                    return node.value.value
    return None


def collect(root: Path, pc_id: str, names: list[str]) -> tuple[dict, dict[str, bytes]]:
    if len(set(name.casefold() for name in names)) != len(names):
        raise ValueError("The selection contains duplicate paths")
    required = {"main.py", "modules/fleet_agent/service.py"}
    if not required.issubset(names):
        raise ValueError("The selection must include main.py and modules/fleet_agent/service.py")
    files = {}
    total = 0
    for name in sorted(names):
        data = read_source(root, name)
        total += len(data)
        if total > MAX_SNAPSHOT_BYTES:
            raise ValueError("Source selection exceeds 32 MiB")
        files[name] = data
    entries = [{"path": name, "bytes": len(data), "sha256": sha256(data)}
               for name, data in files.items()]
    manifest = {
        "schema": 1, "pc_id": pc_id, "status": "captured", "scope": f"agents/{pc_id}",
        "source_layout": root.name,
        "app_version": declared_version(files, "core/startup_checks.py", "APP_VERSION", str),
        "protocol_version": declared_version(files, "core/wingman_fleet/__init__.py",
                                             "PROTOCOL_VERSION", int),
        "snapshot_sha256": sha256(json_bytes(entries)), "files": entries,
    }
    return manifest, files


def git(repo: Path, *args: str, data: bytes | None = None) -> str:
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    result = subprocess.run(
        ["git", "-c", "credential.interactive=never", "-C", str(repo), *args],
        input=data, capture_output=True, check=False, env=env,
    )
    if result.returncode:
        # Remote URLs contain no credential and subprocess output is never part of a snapshot.
        raise ValueError(result.stderr.decode("utf-8", errors="replace").strip()
                         or f"Git failed ({result.returncode}): {args[0]}")
    return result.stdout.decode("utf-8").strip()


def update_snapshot(repo: Path, pc_id: str, base: str, manifest: dict,
                    files: dict[str, bytes]) -> str:
    scope = f"agents/{pc_id}"
    manifest_path = f"manifests/{pc_id}.json"
    git(repo, "read-tree", base)
    old_paths = git(repo, "-c", "core.quotePath=false", "ls-files", "-z", "--", scope)
    entries = [
        f"0 {'0' * 40}\t{path}" for path in old_paths.split("\0") if path
    ]
    additions = {f"{scope}/{name}": data for name, data in files.items()}
    additions[manifest_path] = json_bytes(manifest)
    for path, data in additions.items():
        blob = git(repo, "hash-object", "-w", "--stdin", data=data)
        entries.append(f"100644 {blob}\t{path}")
    git(repo, "update-index", "-z", "--index-info", data=("\0".join(entries) + "\0").encode())
    tree = git(repo, "write-tree", "--missing-ok")
    changed = git(repo, "diff-tree", "-r", "--no-commit-id", "--name-only", "-z", base, tree)
    paths = [path for path in changed.split("\0") if path]
    if not paths:
        return ""
    if any(path != manifest_path and not path.startswith(scope + "/") for path in paths):
        raise ValueError("The snapshot changed files outside the selected PC")
    return git(repo, "commit-tree", tree, "-p", base, "-m",
               f"chore: import {pc_id} current agent snapshot")


def publish(pc_id: str, manifest: dict, files: dict[str, bytes]) -> None:
    with tempfile.TemporaryDirectory(prefix="rip-fleet-publish-") as directory:
        repo = Path(directory)
        git(repo, "init", "--bare", "--object-format=sha1")
        git(repo, "var", "GIT_AUTHOR_IDENT")
        git(repo, "var", "GIT_COMMITTER_IDENT")
        git(repo, "remote", "add", "fleet", REMOTE)
        git(repo, "config", "remote.fleet.promisor", "true")
        git(repo, "config", "remote.fleet.partialclonefilter", "blob:none")
        git(repo, "fetch", "--no-tags", "--filter=blob:none", "fleet",
            "refs/heads/main:refs/remotes/fleet/main")
        base = git(repo, "rev-parse", "refs/remotes/fleet/main")
        commit = update_snapshot(repo, pc_id, base, manifest, files)
        if not commit:
            print("This snapshot is already on main.")
            return
        branch = f"snapshot/{pc_id.lower()}/{manifest['snapshot_sha256'][:16]}"
        branch_ref = f"refs/heads/{branch}"
        existing = git(repo, "ls-remote", "--refs", "fleet", branch_ref)
        if existing:
            git(repo, "fetch", "--no-tags", "--filter=blob:none", "fleet", branch_ref)
            if git(repo, "rev-parse", "FETCH_HEAD^{tree}") != git(repo, "rev-parse", f"{commit}^{{tree}}"):
                raise ValueError("A proposal for these bytes already exists. Review the existing branch.")
            commit = git(repo, "rev-parse", "FETCH_HEAD")
        else:
            git(repo, "push", "fleet", f"{commit}:{branch_ref}")
        if git(repo, "ls-remote", "--refs", "fleet", branch_ref) != f"{commit}\t{branch_ref}":
            raise ValueError("The remote branch could not be verified")
        print(f"Published {commit} on {branch}")
        print(f"https://github.com/Mikhail-Sklyarenko/RIP-Fleet/compare/main...{branch}?expand=1")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("candidates", "plan", "publish"))
    parser.add_argument("--pc-id", required=True, choices=ROOTS)
    parser.add_argument("--files", type=Path, help="Reviewed UTF-8 list, one relative path per line")
    parser.add_argument("--plan", type=Path, help="Local plan outside all deployed application roots")
    args = parser.parse_args()
    root = ROOTS[args.pc_id]
    validate_root(root)
    if args.action == "candidates":
        print("\n".join(discover(root)))
        return
    if args.plan is None or any(args.plan.resolve().is_relative_to(path.resolve()) for path in ROOTS.values()):
        parser.error("--plan must be outside the deployed application roots")
    machine = socket.gethostname().casefold()
    if args.action == "plan":
        if args.files is None:
            parser.error("plan requires --files")
        names = [line.strip() for line in args.files.read_text(encoding="utf-8-sig").splitlines()
                 if line.strip() and not line.lstrip().startswith("#")]
        manifest, _ = collect(root, args.pc_id, names)
        with args.plan.open("xb") as stream:
            stream.write(json_bytes({"machine": machine, "manifest": manifest}))
        print(f"Prepared {len(names)} files. Snapshot SHA-256 {manifest['snapshot_sha256']}")
        return
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    if plan["machine"] != machine or plan["manifest"]["pc_id"] != args.pc_id:
        raise ValueError("The plan belongs to a different machine or PC ID")
    names = [entry["path"] for entry in plan["manifest"]["files"]]
    manifest, files = collect(root, args.pc_id, names)
    if manifest != plan["manifest"]:
        raise ValueError("The reviewed source changed. Prepare and review a new plan.")
    publish(args.pc_id, manifest, files)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as error:
        sys.exit(str(error))

