#!/usr/bin/env python3
"""Точка входа: UI панели, headless conveyor, vault CLI (frozen exe)."""

from __future__ import annotations

import argparse
import sys


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="FarmPanel",
        description="Farm Panel Prototype — solo DM, 1 acc = 1 CS2",
    )
    parser.add_argument(
        "--test-mode",
        action="store_true",
        help="Включить fake modules (без Steam / реального фарма)",
    )
    parser.add_argument(
        "--conveyor",
        action="store_true",
        help="Headless конвейер (unfarmed acc), без UI",
    )
    parser.add_argument(
        "--conveyor-max",
        type=int,
        default=0,
        help="Лимит acc для --conveyor (0 = все unfarmed)",
    )
    parser.add_argument(
        "--vault-cli",
        nargs=argparse.REMAINDER,
        help="Vault CLI: add|list|import-fsm (после --vault-cli)",
    )
    parser.add_argument(
        "--fleet-coordinator",
        action="store_true",
        help="Запустить координатор флота Напарников (LAN :8790)",
    )
    parser.add_argument(
        "--fleet-agent",
        action="store_true",
        help="Запустить агент флота Напарников (без UI)",
    )
    parser.add_argument(
        "--fleet-enroll",
        action="store_true",
        help="Принять одноразовый код регистрации с клавиатуры, без аргумента командной строки",
    )
    parser.add_argument(
        "--fleet-enroll-clipboard",
        action="store_true",
        help="Принять одноразовый код из буфера обмена Windows, без аргумента командной строки",
    )
    parser.add_argument(
        "--fleet-issue-code",
        action="store_true",
        help="Показать одноразовый код для слота 2. Сам код в аргументы не входит",
    )
    parser.add_argument(
        "--rip-panel",
        action="store_true",
        help="Открыть новую оболочку R.I.P.-Panel. Без флага остаётся прежняя Farm Panel",
    )
    return parser


def _fleet_enrollment(issue: bool, clipboard: bool = False) -> int:
    """Registration without a GUI. The one-time code is never a process argument."""
    import getpass

    from config.loader import ensure_config
    from modules.fleet_agent.enroll_code import EnrollmentCodeError, enroll_from_clipboard, normalize_enrollment_code
    from modules.fleet_agent.host import FleetHost

    if clipboard and issue:
        print("укажите один режим регистрации")
        return 2
    ensure_config()
    host = FleetHost(log=print)
    if issue:
        print(host.issue_enrollment_code(2))
        return 0
    try:
        if clipboard:
            agent_id = enroll_from_clipboard(host)
        else:
            code = getpass.getpass("код регистрации: ")
            if not code.strip():
                print("код пуст")
                return 2
            agent_id = host.claim_agent(normalize_enrollment_code(code))
    except EnrollmentCodeError as exc:
        print(exc)
        return 2
    except Exception:
        print("регистрация отклонена")
        return 1
    print(f"агент {agent_id} зарегистрирован")
    return 0


def _run_vault_cli(argv: list[str]) -> int:
    from modules.vault.cli import main as vault_main

    return int(vault_main(argv))


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.vault_cli is not None:
        cli_args = list(args.vault_cli)
        if cli_args and cli_args[0] == "--":
            cli_args = cli_args[1:]
        return _run_vault_cli(cli_args)

    if args.fleet_enroll or args.fleet_enroll_clipboard or args.fleet_issue_code:
        if args.fleet_enroll and args.fleet_enroll_clipboard:
            print("укажите один режим регистрации")
            return 2
        return _fleet_enrollment(args.fleet_issue_code, args.fleet_enroll_clipboard)

    if args.fleet_coordinator or args.fleet_agent:
        from config.loader import ensure_config
        from modules.fleet_agent.host import FleetHost

        ensure_config()
        host = FleetHost(log=print)
        try:
            if args.fleet_coordinator:
                print(host.start_coordinator())
            if args.fleet_agent:
                print(host.start_agent())
            import time
            while True:
                time.sleep(1.0)
        except KeyboardInterrupt:
            host.stop()
            return 0

    from core.farm_runtime import configure_farm_runtime

    configure_farm_runtime()

    from config.loader import ensure_config, load_config, save_config

    ensure_config()
    cfg = load_config()
    if args.test_mode and not cfg.test_mode:
        cfg = cfg.model_copy(update={"test_mode": True})
        save_config(cfg)
    elif not args.test_mode:
        cfg = load_config()

    if args.conveyor:
        from core.conveyor import run_conveyor, run_night_conveyor

        max_acc = args.conveyor_max if args.conveyor_max > 0 else 9999
        if max_acc >= 9999:
            ok = run_conveyor(test_mode=cfg.test_mode)
        else:
            ok = run_night_conveyor(
                max_accounts=max_acc,
                test_mode=cfg.test_mode,
            )
        return 0 if ok else 1

    from panel.app import run_panel

    run_panel(test_mode=cfg.test_mode, shell="rip" if args.rip_panel else "classic")
    return 0


if __name__ == "__main__":
    sys.exit(main())

