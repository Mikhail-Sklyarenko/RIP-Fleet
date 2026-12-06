"""Print whether the PC-04 agent config is complete. Never print the token."""
from __future__ import annotations

import sys
from pathlib import Path


def load(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, value = line.split(":", 1)
        found[key.strip()] = value.strip().strip('"').strip("'")
    return found


def main() -> int:
    if len(sys.argv) != 2:
        print("config: path required")
        return 2
    path = Path(sys.argv[1])
    if not path.is_file():
        print("config: missing")
        return 2
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        print("bom: present")
        print("ready: no")
        return 2
    print("bom: absent")
    cfg = load(raw.decode("utf-8"))
    token = cfg.get("wingman_fleet_token", "")
    ca = cfg.get("wingman_fleet_tls_ca", "")
    cert = cfg.get("wingman_fleet_tls_cert", "")
    key = cfg.get("wingman_fleet_tls_key", "")
    print("role: " + cfg.get("wingman_fleet_role", ""))
    print("transport: " + cfg.get("wingman_fleet_transport", ""))
    print("url: " + cfg.get("wingman_fleet_url", ""))
    print("port: " + cfg.get("wingman_fleet_port", ""))
    print("agent_id: " + cfg.get("wingman_fleet_agent_id", ""))
    print("autostart: " + cfg.get("wingman_fleet_autostart", ""))
    print("token: " + ("set" if token else "missing"))
    print("ca_file: " + ("present" if ca and Path(ca).is_file() else "missing"))
    print("server_cert: " + ("forbidden" if cert else "empty"))
    print("server_key: " + ("forbidden" if key else "empty"))
    ok = (
        cfg.get("wingman_fleet_role") == "agent"
        and cfg.get("wingman_fleet_transport") == "secure_lan"
        and cfg.get("wingman_fleet_url") == "https://192.0.2.10:8790"
        and cfg.get("wingman_fleet_port") == "8790"
        and cfg.get("wingman_fleet_agent_id") == "pc4"
        and cfg.get("wingman_fleet_autostart") == "false"
        and bool(token)
        and bool(ca) and Path(ca).is_file()
        and not cert and not key
    )
    print("ready: " + ("yes" if ok else "no"))
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
