"""Run one lobby capture against an installed agent tree without replacing it.

The new evidence modules are loaded from this folder. Capture and Steam identity
come from the existing agent tree. The running AgentService is not restarted.
"""
from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load(qualified: str, path: Path):
    spec = importlib.util.spec_from_file_location(qualified, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[qualified] = module
    spec.loader.exec_module(module)
    return module


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--agent-root", type=Path, required=True)
    args, rest = parser.parse_known_args(argv)
    root = args.agent_root.resolve()
    if not (root / "modules" / "fleet_agent" / "invite_capture.py").is_file():
        print("в каталоге агента нет захвата клиентской области")
        return 2
    sys.path.insert(0, str(root))
    import core.wingman_fleet  # noqa: F401
    import modules.fleet_agent  # noqa: F401
    _load("core.wingman_fleet.lobby_evidence", HERE / "lobby_evidence.py")
    diag = _load("modules.fleet_agent.lobby_diag", HERE / "lobby_diag.py")
    return int(diag.main(rest))


if __name__ == "__main__":
    raise SystemExit(main())
