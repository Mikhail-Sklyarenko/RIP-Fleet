#!/usr/bin/env python3
"""Review a Windows agent archive on PC01 and propose a source-only Git snapshot."""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import tempfile
from zipfile import ZipFile

REMOTE = "https://github.com/Mikhail-Sklyarenko/RIP-Fleet.git"
ROOTS = {"PC02": "app", "PC03": "CS2_Agent_PC03", "PC04": "CS2_Agent_PC04"}
LOCAL_DIRS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache",
              "credentials", "logs", "certs", "mafiles", "fleet_inbox"}
SECRET = re.compile(
    rb"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----|github_pat_[A-Za-z0-9_]{35,}"
    rb"|gh[pousr]_[A-Za-z0-9]{30,}|AKIA[A-Z0-9]{16}|[0-9]{7,12}:[A-Za-z0-9_-]{33,}"
    rb"|eyJ[A-Za-z0-9_-]{14,}\.[A-Za-z0-9_-]{14,}\.[A-Za-z0-9_-]{14,}", re.I
)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def archive_path(name):
    parts = name.split("/")
    return all(part not in ("", ".", "..") and not part.endswith((".", " "))
               and not Path(part).is_reserved()
               and not re.search(r'[<>:"|?*\\\x00-\x1f]', part) for part in parts)


def destination(member, pc):
    root = ROOTS[pc] + "/"
    if member.startswith(root):
        return member[len(root):]
    outer_marker = "CS2_Agent_PC02/app/"
    if pc == "PC02" and member.startswith(outer_marker):
        return member[len(outer_marker):]
    if pc == "PC02":
        return "_parent/" + member.removeprefix("CS2_Agent_PC02/")
    raise ValueError(f"{member!r} is outside the expected {root} directory")


def prohibited(path, sample):
    parts = PurePosixPath(path.lower()).parts
    if LOCAL_DIRS.intersection(parts):
        return True
    if not sample and (parts[0] == "data" or parts[-1] in {"ca.pem", "logpass.txt", "vault.enc"}):
        return True
    if "node_modules" in parts and parts[:-1] != ("vendor", "looter", "node_modules", "steam-totp"):
        return True
    return path.lower().endswith((".zip", ".rar", ".7z", ".tar", ".gz", ".log", ".pfx", ".sqlite", ".db", ".key", ".enc"))


def approved_files(zipped, pc, selection, sanitized, *, seal=False):
    names = {entry.filename: entry for entry in zipped.infolist() if not entry.is_dir()}
    if len(names) != sum(not entry.is_dir() for entry in zipped.infolist()):
        raise ValueError("Duplicate archive member")
    if len(selection) != len(names) or selection.keys() != names.keys():
        raise ValueError("Review must account for every archive file")
    files = []
    destinations = set()
    required = {"main.py", "modules/fleet_agent/service.py"}
    for member, decision in sorted(selection.items()):
        status = decision["status"]
        if status in {"excluded", "duplicate", "service"}:
            if not decision.get("reason"):
                raise ValueError(f"Provide an exclusion reason for {member!r}")
            continue
        if status not in {"unchanged", "redacted"}:
            raise ValueError(f"Unknown disposition for {member!r}")
        entry = names[member]
        if not archive_path(member) or stat.S_ISLNK(entry.external_attr >> 16):
            raise ValueError(f"Unsafe archive member: {member!r}")
        path = destination(member, pc)
        if path.casefold() in destinations or prohibited(path, status == "redacted"):
            raise ValueError(f"Unexpected or duplicate destination: {path!r}")
        if entry.file_size >= 100_000_000:
            raise ValueError(f"File too large for this snapshot workflow: {path!r}")
        old = zipped.read(entry)
        if status == "redacted":
            if sanitized is None or not decision.get("reason"):
                raise ValueError(f"Redaction directory or reason missing for {path!r}")
            override = sanitized / path
            if override.resolve() != override.absolute() or not override.is_file():
                raise ValueError(f"Unsafe or missing redaction: {path!r}")
            data = override.read_bytes()
            if data == old:
                raise ValueError(f"Redaction leaves original bytes unchanged: {path!r}")
        else:
            data = old
        if SECRET.search(data) or data.startswith((b"SQLite format 3", b"Rar!\x1a\x07", b"PK\x03\x04")):
            # Standard ZIP-based PyTorch weights require an explicit SHA-256 pin.
            if not (path.endswith(".pt") and decision.get("sha256") == digest(data)
                    and data.startswith(b"PK\x03\x04") and not SECRET.search(data)):
                raise ValueError(f"Restricted content detected: {path!r}")
        actual = digest(data)
        if seal:
            decision["sha256"] = actual
        if decision["sha256"] != actual:
            raise ValueError(f"Reviewed bytes changed: {path!r}")
        destinations.add(path.casefold())
        required.discard(path)
        files.append((path, member, entry, decision))
    if required:
        raise ValueError(f"Missing files in the active app root: {sorted(required)}")
    return sorted(files)


def git(repo, *args, data=None):
    run = subprocess.run(["git", "-c", "credential.interactive=never", "-C", str(repo), *args],
                         input=data, capture_output=True, check=False)
    if run.returncode:
        raise ValueError(run.stderr.decode("utf-8", errors="replace").strip())
    return run.stdout.decode("utf-8").strip()


def constant(source, name):
    if source is not None:
        for node in ast.parse(source).body:
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and any(
                isinstance(target, ast.Name) and target.id == name for target in node.targets
            ):
                return node.value.value
    return None


def propose(zipped, reviewed, decisions, args):
    with tempfile.TemporaryDirectory(prefix="rip-review-") as directory:
        repo = Path(directory)
        git(repo, "init", "--bare", "--object-format=sha1")
        git(repo, "remote", "add", "fleet", REMOTE)
        git(repo, "config", "remote.fleet.promisor", "true")
        git(repo, "config", "remote.fleet.partialclonefilter", "blob:none")
        git(repo, "fetch", "--no-tags", "--filter=blob:none", "fleet",
            "refs/heads/main:refs/remotes/fleet/main")
        base = git(repo, "rev-parse", "refs/remotes/fleet/main")
        git(repo, "read-tree", base)
        scope = f"agents/{args.pc}"
        manifest_path = f"manifests/{args.pc}.json"
        staged = [f"0 {'0'*40}\t{p}" for p in git(repo, "ls-files", "-z", "--", scope).split("\0") if p]
        entries, redacted, versions = [], [], {}
        for path, member, entry, decision in reviewed:
            if decision["status"] == "redacted":
                data = (args.redacted / path).read_bytes()
                redacted.append(path)
            else:
                data = zipped.read(entry)
            checksum = digest(data)
            if checksum != decision["sha256"]:
                raise ValueError(f"Approved bytes changed during staging: {path}")
            if path in {"core/startup_checks.py", "core/wingman_fleet/__init__.py"}:
                versions[path] = data
            blob = git(repo, "hash-object", "-w", "--stdin", data=data)
            staged.append(f"100644 {blob}\t{scope}/{path}")
            entries.append({"path": path, "sha256": checksum, "bytes": len(data)})
        manifest = {
            "schema": 1, "pc_id": args.pc, "scope": scope, "status": "captured",
            "source_layout": ROOTS[args.pc], "inventory_files": len(decisions),
            "inventory_counts": {status: sum(d["status"] == status for d in decisions.values())
                                 for status in ("unchanged", "redacted", "excluded", "duplicate", "service")},
            "app_version": constant(versions.get("core/startup_checks.py"), "APP_VERSION"),
            "protocol_version": constant(versions.get("core/wingman_fleet/__init__.py"), "PROTOCOL_VERSION"),
            "sanitized_paths": redacted, "snapshot_sha256": digest(json_bytes(entries)), "files": entries,
        }
        blob = git(repo, "hash-object", "-w", "--stdin", data=json_bytes(manifest))
        staged.append(f"100644 {blob}\t{manifest_path}")
        git(repo, "update-index", "-z", "--index-info", data=("\0".join(staged) + "\0").encode())
        tree = git(repo, "write-tree", "--missing-ok")
        changed = git(repo, "diff-tree", "-r", "--no-commit-id", "--name-only", "-z", base, tree)
        if not changed:
            print("This snapshot is already on main.")
            return
        if any(p != manifest_path and not p.startswith(scope + "/") for p in changed.strip("\0").split("\0")):
            raise ValueError("Staging modified another PC's paths")
        print(f"{len(entries)} files reviewed. Snapshot SHA-256 {manifest['snapshot_sha256']}")
        if not args.push:
            return
        commit = git(repo, "commit-tree", tree, "-p", base, "-m",
                     f"chore: import {args.pc} current agent snapshot")
        branch = f"snapshot/{args.pc.lower()}/{base[:8]}-{manifest['snapshot_sha256'][:12]}"
        ref = f"refs/heads/{branch}"
        if git(repo, "ls-remote", "--refs", "fleet", ref):
            raise ValueError(f"Review the existing branch: {branch}")
        git(repo, "push", "fleet", f"{commit}:{ref}")
        if git(repo, "ls-remote", "--refs", "fleet", ref) != f"{commit}\t{ref}":
            raise ValueError("Could not verify the new branch")
        print(f"https://github.com/Mikhail-Sklyarenko/RIP-Fleet/compare/main...{branch}?expand=1")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="ZIP preserving the directory app or CS2_Agent_PCxx")
    parser.add_argument("--pc", choices=ROOTS, required=True)
    parser.add_argument("--review", type=Path, required=True, help="Local per-member disposition and SHA-256 JSON")
    parser.add_argument("--redacted", type=Path, help="Directory holding the sanitized copies")
    parser.add_argument("--list", action="store_true", help="Create a new review document with every archive member")
    parser.add_argument("--seal", type=Path, help="Write a new immutable review with SHA-256 values")
    parser.add_argument("--push", action="store_true", help="Publish the reviewed snapshot to a proposal branch")
    args = parser.parse_args()
    with ZipFile(args.archive) as zipped:
        if args.list:
            if args.push or args.seal:
                parser.error("--list cannot be combined with --seal or --push")
            items = [entry for entry in zipped.infolist() if not entry.is_dir()]
            if len({entry.filename for entry in items}) != len(items):
                raise ValueError("Duplicate archive member")
            rows = {entry.filename: {"status": "review", "reason": "", "sha256": ""}
                    for entry in items}
            with args.review.open("xb") as review:
                review.write(json_bytes(rows))
            return
        review = json.loads(args.review.read_text(encoding="utf-8-sig"))
        if args.seal and args.push:
            parser.error("--seal cannot be combined with --push")
        reviewed = approved_files(zipped, args.pc, review, args.redacted, seal=bool(args.seal))
        if args.seal:
            with args.seal.open("xb") as sealed:
                sealed.write(json_bytes(review))
            return
        propose(zipped, reviewed, review, args)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as error:
        raise SystemExit(str(error))

