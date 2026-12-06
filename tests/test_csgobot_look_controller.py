"""Unit tests for csgobot patrol look (PR-L1)."""

from __future__ import annotations

import random
import sys
from pathlib import Path

_CSGOBOT = Path(__file__).resolve().parents[1] / "vendor" / "csgobot"
if str(_CSGOBOT) not in sys.path:
    sys.path.append( str(_CSGOBOT))

from config import CaptureRegion, FOVConfig, LookConfig  # noqa: E402
from aiming.fov_mouse import FOVMouseMovement  # noqa: E402
from look.easing import smoothstep, smootherstep  # noqa: E402
from look.look_controller import LookController  # noqa: E402


def _fov_mouse() -> FOVMouseMovement:
    return FOVMouseMovement(
        screen=CaptureRegion(width=1280, height=720),
        fov=FOVConfig(horizontal=106.26, vertical=73.74, x360=16364),
    )


def _ctrl(
    *,
    seed: int = 42,
    idle_min: float = 12.0,
    idle_max: float = 15.0,
    sweep_min: float = 0.45,
    sweep_max: float = 0.65,
    max_yaw_deg_per_sec: float = 1000.0,
    max_delta: int = 28,
    substeps_per_tick: int = 12,
    mouse_hz: float = 0.0,
) -> LookController:
    return LookController(
        config=LookConfig(
            enabled=True,
            yaw_deg_min=80.0,
            yaw_deg_max=90.0,
            sweep_sec_min=sweep_min,
            sweep_sec_max=sweep_max,
            idle_sec_min=idle_min,
            idle_sec_max=idle_max,
            max_yaw_deg_per_sec=max_yaw_deg_per_sec,
            sweep_sec_hard_max=10.0,
            max_delta=max_delta,
            substeps_per_tick=substeps_per_tick,
            substep_sleep_sec=0.0,
            mouse_hz=mouse_hz,
        ),
        fov_mouse=_fov_mouse(),
        rng=random.Random(seed),
    )


def _run_full_sweep(ctrl: LookController, start: float = 100.0) -> tuple[list[int], float]:
    """Skip idle by forcing schedule, then advance sweep to completion."""
    ctrl._idle_scheduled = True
    ctrl._idle_until = start
    dx_log: list[int] = []
    t = start
    for _ in range(500):
        dx, dy = ctrl.tick(now=t, active=True)
        assert dy == 0
        if dx:
            dx_log.append(dx)
        t += 1.0 / 120.0
        if ctrl._state.name == "IDLE" and t > start + 0.01 and dx_log:
            break
    return dx_log, t


def test_easing_endpoints() -> None:
    assert smoothstep(0.0) == 0.0
    assert smoothstep(1.0) == 1.0
    assert smootherstep(0.0) == 0.0
    assert smootherstep(1.0) == 1.0
    assert 0.0 < smoothstep(0.5) < 1.0


def test_idle_does_not_move_before_delay() -> None:
    ctrl = _ctrl(seed=1)
    for step in range(50):
        dx, dy = ctrl.tick(now=float(step) * 0.1, active=True)
        assert dx == 0 and dy == 0


def test_tick_inactive_returns_zero() -> None:
    ctrl = _ctrl(idle_min=0.0, idle_max=0.0)
    ctrl._idle_scheduled = True
    ctrl._idle_until = 0.0
    dx, dy = ctrl.tick(now=1.0, active=False)
    assert dx == 0 and dy == 0


def test_full_sweep_reaches_target_counts() -> None:
    ctrl = _ctrl(seed=7, sweep_min=0.5, sweep_max=0.5)
    fov = _fov_mouse()
    rng = random.Random(7)
    yaw = rng.uniform(80.0, 90.0)
    sign = rng.choice((-1, 1))
    expected = fov.angle_to_mouse(sign * yaw, 0.0)[0]

    dx_log, _ = _run_full_sweep(ctrl, start=0.0)
    assert abs(sum(dx_log) - expected) <= 1


def test_fractional_carry_converges_with_tiny_steps() -> None:
    ctrl = _ctrl(seed=3, sweep_min=0.4, sweep_max=0.4)
    ctrl._idle_scheduled = True
    ctrl._idle_until = 0.0
    ctrl.tick(now=0.0, active=True)

    total = ctrl._total_counts
    dx_log: list[int] = []
    t = 0.0
    while ctrl._state.name == "SWEEPING" and t < 2.0:
        dx, _ = ctrl.tick(now=t, active=True)
        if dx:
            dx_log.append(dx)
        t += 1.0 / 1000.0
    assert abs(sum(dx_log) - total) <= 1


def test_direction_alternates() -> None:
    ctrl = _ctrl(seed=99, idle_min=0.0, idle_max=0.0, sweep_min=0.3, sweep_max=0.3)
    signs: list[int] = []
    t = 0.0
    for _ in range(3):
        ctrl._idle_scheduled = True
        ctrl._idle_until = t
        ctrl.tick(now=t, active=True)
        signs.append(1 if ctrl._total_counts > 0 else -1)
        while ctrl._state.name == "SWEEPING":
            t += 1.0 / 120.0
            ctrl.tick(now=t, active=True)
        t += 13.0

    assert signs[0] != signs[1]
    assert signs[1] != signs[2]


def test_abort_mid_sweep_stops_motion_without_return() -> None:
    ctrl = _ctrl(seed=5, sweep_min=1.0, sweep_max=1.0)
    ctrl._idle_scheduled = True
    ctrl._idle_until = 0.0
    ctrl.tick(now=0.0, active=True)

    mid_dx = 0
    for i in range(20):
        dx, _ = ctrl.tick(now=i / 120.0, active=True)
        mid_dx += dx
    ctrl.abort(now=0.2)

    after: list[int] = []
    for i in range(30):
        dx, _ = ctrl.tick(now=0.5 + i / 120.0, active=True)
        after.append(dx)

    assert mid_dx != 0
    assert all(d == 0 for d in after[:5])


def test_combat_abort_preserves_due_does_not_full_reset_idle() -> None:
    """DM: brief combat must not push next look by a full idle interval."""
    ctrl = _ctrl(seed=11, idle_min=10.0, idle_max=10.0, sweep_min=0.5, sweep_max=0.5)
    ctrl._config.abort_cooldown_sec = 1.5

    ctrl._schedule_idle(now=0.0)
    assert ctrl._due_at == 10.0

    # Combat spam while idle — due_at must stay
    for t in (1.0, 2.0, 5.0, 9.0):
        ctrl.abort(now=t)
        assert ctrl._due_at == 10.0

    # Become active after due — should start sweep immediately
    dx, _ = ctrl.tick(now=10.0, active=True)
    assert ctrl._state.name == "SWEEPING"
    assert dx != 0 or ctrl._total_counts != 0


def test_mid_sweep_abort_then_quiet_retries_after_cooldown_not_full_idle() -> None:
    ctrl = _ctrl(seed=5, idle_min=20.0, idle_max=20.0, sweep_min=2.0, sweep_max=2.0)
    ctrl._config.abort_cooldown_sec = 1.0
    ctrl._idle_scheduled = True
    ctrl._idle_until = 0.0
    ctrl.tick(now=0.0, active=True)
    assert ctrl._state.name == "SWEEPING"

    for i in range(10):
        ctrl.tick(now=i / 120.0, active=True)

    ctrl.abort(now=0.5)
    assert ctrl._state.name == "IDLE"
    # Retry soon (cooldown), not +20s idle
    assert 0.5 < ctrl._due_at <= 0.5 + 1.0 + 1e-6

    # Still in "combat" (inactive) past due — no motion, due preserved
    assert ctrl.tick(now=2.0, active=False) == (0, 0)
    assert ctrl._due_at <= 1.5 + 1e-6

    # Quiet again — sweep resumes without waiting full 20s
    ctrl.tick(now=2.0, active=True)
    assert ctrl._state.name == "SWEEPING"


def test_inactive_tick_aborts_sweep_without_full_idle_reset() -> None:
    ctrl = _ctrl(seed=5, idle_min=15.0, idle_max=15.0, sweep_min=2.0, sweep_max=2.0)
    ctrl._config.abort_cooldown_sec = 1.5
    ctrl._idle_scheduled = True
    ctrl._idle_until = 0.0
    ctrl.tick(now=0.0, active=True)
    assert ctrl._state.name == "SWEEPING"

    assert ctrl.tick(now=0.3, active=False) == (0, 0)
    assert ctrl._state.name == "IDLE"
    assert ctrl._due_at <= 0.3 + 1.5 + 1e-6


def test_yaw_and_idle_within_config_bounds() -> None:
    rng = random.Random(123)
    ctrl = LookController(
        config=LookConfig(
            enabled=True,
            yaw_deg_min=80.0,
            yaw_deg_max=90.0,
            sweep_sec_min=0.45,
            sweep_sec_max=0.65,
            idle_sec_min=12.0,
            idle_sec_max=15.0,
            max_yaw_deg_per_sec=1000.0,
            sweep_sec_hard_max=10.0,
            mouse_hz=0.0,
        ),
        fov_mouse=_fov_mouse(),
        rng=rng,
    )
    ctrl._schedule_idle(now=0.0)
    delay = ctrl._idle_until
    assert 12.0 <= delay <= 15.0

    ctrl._begin_sweep(now=delay)
    assert 80.0 <= ctrl._current_yaw_deg <= 90.0
    assert 0.45 <= ctrl._sweep_duration <= 0.65


def test_high_rate_thread_applies_capped_mouse() -> None:
    import time

    pieces: list[int] = []
    ctrl = _ctrl(
        seed=3,
        idle_min=0.0,
        idle_max=0.0,
        sweep_min=0.3,
        sweep_max=0.3,
        max_yaw_deg_per_sec=1000.0,
        max_delta=12,
        mouse_hz=90.0,
    )
    ctrl.tick(
        now=time.monotonic(),
        active=True,
        apply_mouse=lambda dx, dy: pieces.append(dx),
    )
    deadline = time.monotonic() + 1.2
    while time.monotonic() < deadline and ctrl.is_sweeping:
        time.sleep(0.02)
    ctrl.abort(now=time.monotonic())
    assert len(pieces) >= 5
    assert all(abs(p) <= 12 for p in pieces)


def test_yaw_rate_floor_extends_short_sweep() -> None:
    ctrl = _ctrl(
        seed=1,
        sweep_min=0.3,
        sweep_max=0.3,
        max_yaw_deg_per_sec=60.0,
    )
    ctrl._begin_sweep(now=0.0)
    # 80° / 60°/s ≈ 1.33s minimum
    assert ctrl._sweep_duration >= ctrl._current_yaw_deg / 60.0 - 1e-6


def test_apply_mouse_caps_each_substep() -> None:
    ctrl = _ctrl(
        seed=5,
        idle_min=0.0,
        idle_max=0.0,
        sweep_min=0.4,
        sweep_max=0.4,
        max_delta=10,
        substeps_per_tick=5,
    )
    pieces: list[int] = []
    ctrl.tick(now=0.0, active=True)  # begin sweep (elapsed=0 → no mouse yet)
    ctrl.tick(
        now=0.2,
        active=True,
        apply_mouse=lambda dx, dy: pieces.append(dx),
    )
    assert pieces
    assert all(abs(p) <= 10 for p in pieces)
    assert abs(sum(pieces)) <= 10 * 5


def test_is_sweeping_property() -> None:
    ctrl = _ctrl(idle_min=0.0, idle_max=0.0, sweep_min=1.0, sweep_max=1.0)
    assert not ctrl.is_sweeping
    ctrl.tick(now=0.0, active=True)
    assert ctrl.is_sweeping
    ctrl.abort(now=0.1)
    assert not ctrl.is_sweeping


def test_main_py_does_not_null_look_controller_after_create() -> None:
    """Regression: LookController was created then look_controller=None wiped it."""
    import ast

    main_path = _CSGOBOT / "main.py"
    tree = ast.parse(main_path.read_text(encoding="utf-8"))

    def _is_look_none_assign(node: ast.AST) -> bool:
        if isinstance(node, ast.AnnAssign):
            target = node.target
            if not isinstance(target, ast.Name) or target.id != "look_controller":
                return False
            return isinstance(node.value, ast.Constant) and node.value.value is None
        if isinstance(node, ast.Assign):
            if not any(
                isinstance(t, ast.Name) and t.id == "look_controller" for t in node.targets
            ):
                return False
            return isinstance(node.value, ast.Constant) and node.value.value is None
        return False

    def _creates_look_controller(node: ast.AST) -> bool:
        if not isinstance(node, ast.Assign):
            return False
        if not any(isinstance(t, ast.Name) and t.id == "look_controller" for t in node.targets):
            return False
        val = node.value
        return isinstance(val, ast.Call) and (
            (isinstance(val.func, ast.Name) and val.func.id == "LookController")
            or (
                isinstance(val.func, ast.Attribute)
                and val.func.attr == "LookController"
            )
        )

    def _iter_stmts_in_order(stmts: list[ast.stmt]):
        for stmt in stmts:
            yield stmt
            if isinstance(stmt, ast.If):
                yield from _iter_stmts_in_order(stmt.body)
                yield from _iter_stmts_in_order(stmt.orelse)
            elif isinstance(stmt, (ast.For, ast.While, ast.With, ast.AsyncWith)):
                yield from _iter_stmts_in_order(stmt.body)
                if hasattr(stmt, "orelse"):
                    yield from _iter_stmts_in_order(stmt.orelse)
            elif isinstance(stmt, ast.Try):
                yield from _iter_stmts_in_order(stmt.body)
                for handler in stmt.handlers:
                    yield from _iter_stmts_in_order(handler.body)
                yield from _iter_stmts_in_order(stmt.orelse)
                yield from _iter_stmts_in_order(stmt.finalbody)

    for node in tree.body:
        if not isinstance(node, ast.FunctionDef) or node.name != "detection_process":
            continue
        created = False
        for stmt in _iter_stmts_in_order(node.body):
            if _creates_look_controller(stmt):
                created = True
                continue
            if created and _is_look_none_assign(stmt):
                raise AssertionError(
                    "detection_process assigns look_controller=None after "
                    "LookController(...) — patrol look is silently disabled"
                )
        assert created, "detection_process should construct LookController when look enabled"
        return

    raise AssertionError("detection_process not found in vendor/csgobot/main.py")
