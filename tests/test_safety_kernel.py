"""Phase 1 Tests: Layer 0 SafetyKernel, AST Sandbox Hardening (BUG-01/02), and Simulator Safety."""

from __future__ import annotations

import math
import time

from backend.safety_kernel import ActuatorCommand, SafetyKernel, SafetyLimits
from backend.sandbox import compile_sandboxed_script, validate_ast
from backend.simulator import RoomSimulator


def test_sandbox_blocks_format_and_private_attr_escape():
    # Format string escape attempts (BUG-01)
    res_fmt = validate_ast('def run_step(r, s): "{0.__class__}".format(r)')
    assert not res_fmt.valid

    res_fmt_map = validate_ast('def run_step(r, s): "{a}".format_map({"a": r})')
    assert not res_fmt_map.valid

    # Leading-underscore private attribute access (BUG-01)
    res_priv = validate_ast("def run_step(r, s): r._sim.battery = 100")
    assert not res_priv.valid

    res_fstr_priv = validate_ast('def run_step(r, s): x = f"{r._sim}"')
    assert not res_fstr_priv.valid

    # Nested run_step must not satisfy top-level entrypoint requirement (BUG-02)
    res_nested = validate_ast("def outer():\n    def run_step(r, s): pass")
    assert not res_nested.valid

    # Blocked classes, async functions, and exponentiation bombs (BUG-02)
    assert not validate_ast("class Evil:\n    pass\ndef run_step(r, s): pass").valid
    assert not validate_ast("async def run_step(r, s): pass").valid
    assert not validate_ast("def run_step(r, s):\n    x = 10**(10**8)").valid
    assert not validate_ast("def run_step(r, s):\n    x = 2**100000").valid

    # Top-level infinite loop aborts cleanly during compile_sandboxed_script without hanging
    t0 = time.perf_counter()
    fn, val = compile_sandboxed_script("while True: pass\ndef run_step(r, s): pass")
    elapsed = time.perf_counter() - t0
    assert fn is None
    assert not val.valid
    assert elapsed < 1.0


def test_safety_kernel_clamps_and_blocks_nan():
    limits = SafetyLimits(max_linear_speed_mps=2.25, max_turn_per_tick_deg=35.0)
    kernel = SafetyKernel(limits=limits, control_hz=20.0)
    frame = {"distance_front": 5.0, "distance_rear": 5.0, "battery": 90.0}

    # Over-speed forward command clamped to <= 1.0
    d_fast = kernel.filter_command(
        ActuatorCommand(linear_speed_norm=999.0, turn_deg=0.0), frame, now_ns=1_000_000_000
    )
    assert d_fast.allowed
    assert d_fast.safe_command.linear_speed_norm <= 1.0
    assert any(i.code == "VEL_CLAMPED" for i in d_fast.interventions)

    # Over-turn command clamped to <= limits.max_turn_per_tick_deg
    kernel.heartbeat(now_ns=1_010_000_000)
    d_turn = kernel.filter_command(
        ActuatorCommand(linear_speed_norm=0.5, turn_deg=500.0), frame, now_ns=1_020_000_000
    )
    assert d_turn.allowed
    assert abs(d_turn.safe_command.turn_deg) <= limits.max_turn_per_tick_deg
    assert any(i.code == "TURN_CLAMPED" for i in d_turn.interventions)

    # NaN rejected completely
    kernel.heartbeat(now_ns=1_030_000_000)
    d_nan = kernel.filter_command(
        ActuatorCommand(linear_speed_norm=float("nan"), turn_deg=0.0), frame, now_ns=1_040_000_000
    )
    assert not d_nan.allowed
    assert d_nan.safe_command.linear_speed_norm == 0.0
    assert any(i.code == "NAN_REJECTED" for i in d_nan.interventions)

    # Inf rejected completely
    kernel.heartbeat(now_ns=1_050_000_000)
    d_inf = kernel.filter_command(
        ActuatorCommand(linear_speed_norm=0.5, turn_deg=float("inf")), frame, now_ns=1_060_000_000
    )
    assert not d_inf.allowed
    assert d_inf.safe_command.turn_deg == 0.0
    assert any(i.code == "NAN_REJECTED" for i in d_inf.interventions)


def test_safety_kernel_obstacle_brake_and_watchdog():
    limits = SafetyLimits(min_obstacle_stop_m=0.22, watchdog_timeout_ms=500, critical_battery_dock_pct=10.0)
    kernel = SafetyKernel(limits=limits, control_hz=20.0)

    # Obstacle emergency brake when front clearance < min_obstacle_stop_m
    kernel.heartbeat(now_ns=1_000_000_000)
    d_obs = kernel.filter_command(
        ActuatorCommand(linear_speed_norm=0.8, turn_deg=0.0),
        {"distance_front": 0.12, "distance_rear": 4.0, "battery": 80.0},
        now_ns=1_050_000_000,
    )
    assert d_obs.safe_command.linear_speed_norm <= 0.0
    assert any(i.code == "OBSTACLE_BRAKE" for i in d_obs.interventions)

    # Critical battery dock override
    kernel.heartbeat(now_ns=1_100_000_000)
    d_batt = kernel.filter_command(
        ActuatorCommand(linear_speed_norm=0.5, turn_deg=0.0),
        {
            "distance_front": 4.0,
            "battery": 8.0,
            "charging_dock": {"x": 0.85, "y": 6.05, "is_docked": False},
        },
        now_ns=1_120_000_000,
    )
    assert d_batt.override_target == (0.85, 6.05)
    assert any(i.code == "BATTERY_DOCK_OVERRIDE" for i in d_batt.interventions)

    # Watchdog timeout (> 500ms without heartbeat) latches E-STOP
    d_wd = kernel.filter_command(
        ActuatorCommand(linear_speed_norm=0.5, turn_deg=0.0),
        {"distance_front": 4.0, "battery": 80.0},
        now_ns=1_700_000_000,  # 600ms after last heartbeat at 1_100ms
    )
    assert not d_wd.allowed
    assert kernel.estop_active
    assert any(i.code == "WATCHDOG_ESTOP" for i in d_wd.interventions)

    # E-STOP requires operator_confirm=True
    assert kernel.clear_estop(operator_confirm=False) is False
    assert kernel.estop_active is True
    assert kernel.clear_estop(operator_confirm=True) is True
    assert kernel.estop_active is False


def test_safety_kernel_tighten_only_and_simulator_nan_guard():
    base = SafetyLimits(max_linear_speed_mps=2.25, min_obstacle_stop_m=0.22)
    kernel = SafetyKernel(limits=base)
    kernel.update_limits(
        base,
        skill_tightening={
            "max_linear_speed_mps": 99.0,  # Attempt to loosen -> ignored/clamped
            "min_obstacle_stop_m": 0.35,   # Tightened -> accepted
        },
    )
    assert kernel.limits.max_linear_speed_mps == 2.25
    assert kernel.limits.min_obstacle_stop_m == 0.35

    # Simulator routes legacy script NaN & multi-turn attacks through SafetyKernel
    sim = RoomSimulator(map_id="studio_lab")
    bad_code = (
        "def run_step(robot, sensors):\n"
        "    robot.turn(180)\n"
        "    robot.turn(180)\n"
        "    robot.move_toward(float('nan'), 2.0, speed=5.0)\n"
    )
    fn, val = compile_sandboxed_script(bad_code)
    assert val.valid and fn is not None
    sim.active_fn = fn
    sim.state = "RUNNING"
    sim.step()
    assert not math.isnan(sim.robot_x)
    assert not math.isnan(sim.robot_y)
    assert not math.isnan(sim.robot_heading)
    assert sim.intent_speed == 0.0

    # BUG-07: move_robot updates is_docked immediately and A* cache stays consistent
    dock = sim.charging_dock
    sim.move_robot(dock["x"], dock["y"])
    assert sim.is_docked is True
    ver_before = sim._obstacles_version
    wp1 = sim.compute_next_waypoint(7.0, 2.0)
    wp2 = sim.compute_next_waypoint(7.0, 2.0)
    assert sim._cached_path_obs_ver == ver_before
    assert wp1 == wp2
