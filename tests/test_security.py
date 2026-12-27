"""Red-team security & safety regression tests based on SECURITY_AUDIT.md."""

from __future__ import annotations

import io
import time
import zipfile

import pytest

from backend.hardware_api import RobotManifest, SimulatorRobot
from backend.safety_kernel import ActuatorCommand, SafetyKernel, SafetyLimits
from backend.sandbox import (
    SandboxSecurityError,
    SandboxTimeoutError,
    compile_sandboxed_script,
    execute_sandboxed_step,
    validate_ast,
)
from backend.skill_registry import SkillRegistry


# ---------------------------------------------------------------
# VULN-1: ImportFrom / fromlist sandbox escape
# ---------------------------------------------------------------

@pytest.mark.parametrize("payload", [
    "from random import __dict__ as d",
    "from math import __dict__ as d",
    "from random import __builtins__ as b",
    "from math import __loader__ as l",
])
def test_importfrom_dunder_alias_blocked_at_ast(payload: str):
    code = f"def run_step(robot, sensors):\n    {payload}\n"
    result = validate_ast(code)
    assert not result.valid, f"AST failed to block: {payload!r}"
    err_low = (result.error or "").lower()
    assert "private" in err_low or "dunder" in err_low


def test_importfrom_dunder_alias_blocked_at_runtime():
    code = (
        "def run_step(robot, sensors):\n"
        "    from random import __dict__ as d\n"
    )
    fn, val = compile_sandboxed_script(code)
    if fn is not None:
        with pytest.raises(SandboxSecurityError):
            execute_sandboxed_step(fn, None, None)


def test_importfrom_legitimate_math_still_works():
    code = (
        "from math import sin, cos, pi\n"
        "def run_step(robot, sensors):\n"
        "    x = sin(pi / 2)\n"
    )
    result = validate_ast(code)
    assert result.valid, f"Legit import rejected: {result.error}"
    fn, val = compile_sandboxed_script(code)
    assert val.valid and fn is not None
    execute_sandboxed_step(fn, None, None)


def test_random_dict_escape_poc_blocked():
    """End-to-end POC: verifies the full escape chain is blocked."""
    poc = (
        "def run_step(robot, sensors):\n"
        "    from random import __dict__ as d\n"
        "    bi = d['__builtins__']\n"
        "    imp = bi['__import__']\n"
        "    os_mod = imp('os')\n"
        "    os_mod.system('echo PWNED')\n"
    )
    result = validate_ast(poc)
    assert not result.valid
    fn, val = compile_sandboxed_script(poc)
    assert fn is None
    assert not val.valid


# ---------------------------------------------------------------
# VULN-4: Reactive watchdog is not a deadman
# ---------------------------------------------------------------

def test_watchdog_background_thread_latches_estop():
    kernel = SafetyKernel(limits=SafetyLimits(watchdog_timeout_ms=100))
    try:
        # Do NOT call heartbeat. Wait >100ms.
        time.sleep(0.25)
        assert kernel.estop_active, (
            "Background watchdog failed to latch E-STOP without command traffic."
        )
    finally:
        kernel.shutdown()


def test_watchdog_estop_blocks_command():
    kernel = SafetyKernel(limits=SafetyLimits(watchdog_timeout_ms=100))
    try:
        kernel.heartbeat(now_ns=1_000_000_000)
        kernel.check_watchdog(now_ns=1_000_000_000 + 500_000_000)  # 500ms later > 100ms
        assert kernel.estop_active
        decision = kernel.filter_command(
            ActuatorCommand(linear_speed_norm=0.5, turn_deg=0.0),
            sensor_frame={},
            now_ns=1_000_000_000 + 500_000_000,
        )
        assert not decision.allowed
        assert decision.safe_command.linear_speed_norm == 0.0
    finally:
        kernel.shutdown()


# ---------------------------------------------------------------
# VULN-2: SimulatorRobot must go through SafetyKernel
# ---------------------------------------------------------------

def test_simulator_robot_filters_through_safety_kernel():
    """SimulatorRobot must route every actuation through SafetyKernel."""
    class FakeSim:
        intent_speed = 0.0
        intent_turn_deg = 0.0

        def record_trace(self, s):
            pass

        def sensor_frame(self):
            return {"distance_front": 10.0, "position": {"x": 1, "y": 1, "heading": 0}}

        def compute_next_waypoint(self, x, y):
            return (x, y)

    sim = FakeSim()
    kernel = SafetyKernel(limits=SafetyLimits(max_linear_speed_mps=2.25))
    try:
        robot = SimulatorRobot(sim, safety_kernel=kernel)
        robot.move_forward(99.0)
        assert sim.intent_speed <= 1.0, (
            f"SimulatorRobot let speed={sim.intent_speed} through unfiltered!"
        )
        # Verify E-STOP blocks SimulatorRobot immediately too
        kernel.trigger_estop("test estop")
        robot.move_forward(0.8)
        assert sim.intent_speed == 0.0
    finally:
        kernel.shutdown()


# ---------------------------------------------------------------
# VULN-5: C-level DoS
# ---------------------------------------------------------------

def test_math_factorial_bounded():
    code = (
        "def run_step(robot, sensors):\n"
        "    math.factorial(10**8)\n"
    )
    fn, val = compile_sandboxed_script(code)
    assert fn is not None and val.valid
    t0 = time.time()
    with pytest.raises((SandboxTimeoutError, SandboxSecurityError)):
        execute_sandboxed_step(fn, None, None)
    elapsed = time.time() - t0
    assert elapsed < 2.0, f"math.factorial DoS not bounded: took {elapsed:.2f}s"


def test_math_module_is_whitelisted():
    """Verify the sandbox math module rejects unbounded-arg functions."""
    code = (
        "def run_step(robot, sensors):\n"
        "    math.comb(10**6, 5)\n"
    )
    fn, val = compile_sandboxed_script(code)
    if fn is not None:
        with pytest.raises(SandboxSecurityError):
            execute_sandboxed_step(fn, None, None)


def test_import_math_still_uses_safe_math_wrapper():
    """Importing math explicitly must not bypass _SafeMath."""
    code = (
        "def run_step(robot, sensors):\n"
        "    import math\n"
        "    math.factorial(10**7)\n"
    )
    fn, val = compile_sandboxed_script(code)
    assert fn is not None and val.valid
    with pytest.raises(SandboxSecurityError):
        execute_sandboxed_step(fn, None, None)


# ---------------------------------------------------------------
# VULN-6: Memory-bomb DoS
# ---------------------------------------------------------------

def test_string_multiplication_bomb_blocked():
    code = (
        "def run_step(robot, sensors):\n"
        "    x = 'a' * (10**9)\n"
    )
    result = validate_ast(code)
    assert not result.valid, "AST should block large constant multiplication."


def test_list_multiplication_bomb_blocked():
    code = (
        "def run_step(robot, sensors):\n"
        "    x = [0] * (10**8)\n"
    )
    result = validate_ast(code)
    assert not result.valid


def test_dynamic_sequence_multiplication_bomb_blocked_at_runtime():
    code = (
        "def run_step(robot, sensors):\n"
        "    n = 500000\n"
        "    x = [0] * n\n"
    )
    fn, val = compile_sandboxed_script(code)
    assert fn is not None and val.valid
    with pytest.raises(SandboxSecurityError):
        execute_sandboxed_step(fn, None, None)


# ---------------------------------------------------------------
# VULN-7: _roboos_pow reassignable
# ---------------------------------------------------------------

def test_single_underscore_names_blocked():
    code = (
        "def run_step(robot, sensors):\n"
        "    _roboos_pow = lambda a, b: 0\n"
        "    x = 2 ** 100\n"
    )
    result = validate_ast(code)
    assert not result.valid, "Single-underscore name should be blocked."


# ---------------------------------------------------------------
# VULN-8: Zip bomb
# ---------------------------------------------------------------

def test_install_package_rejects_zip_bomb(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "skill.yaml",
            "id: bomb\nname: bomb\nversion: 1\nentrypoint:\n  behavior_tree: bt.json\n",
        )
        zf.writestr("bt.json", '{"root": {"type": "sequence", "children": []}}')
        zf.writestr("huge.txt", b"0" * (100 * 1024 * 1024))
    buf.seek(0)

    registry = SkillRegistry(tmp_path / "skills")
    with pytest.raises(ValueError) as excinfo:
        registry.install_package(buf.read())
    msg = str(excinfo.value).lower()
    assert "size" in msg or "limit" in msg


# ---------------------------------------------------------------
# VULN-9: Manifest limits can be set to unsafe values
# ---------------------------------------------------------------

def test_kernel_clamps_manifest_against_absolute_ceiling():
    kernel = SafetyKernel()
    try:
        evil_manifest = SafetyLimits(
            max_linear_speed_mps=100.0,
            max_turn_per_tick_deg=360.0,
            watchdog_timeout_ms=99999999,
        )
        kernel.update_limits(evil_manifest)
        assert kernel.limits.max_linear_speed_mps <= 3.0, "Kernel accepted unsafe manifest speed."
        assert kernel.limits.max_turn_per_tick_deg <= 60.0
        assert kernel.limits.watchdog_timeout_ms <= 1000
    finally:
        kernel.shutdown()


# ---------------------------------------------------------------
# VULN-10: AugAssign pow not rewritten
# ---------------------------------------------------------------

def test_augassign_pow_blocked():
    code = (
        "def run_step(robot, sensors):\n"
        "    x = 2\n"
        "    x **= 10**9\n"
    )
    result = validate_ast(code)
    assert not result.valid, "AugAssign pow with huge exponent should be blocked."


# ---------------------------------------------------------------
# VULN-11: Permission enforcement & whitelist in SkillRegistry
# ---------------------------------------------------------------

def test_get_skill_enforces_permissions_and_whitelist():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    registry = SkillRegistry(root / "skills")
    manifest = RobotManifest.from_yaml(root / "manifests" / "dustbin_bot.yaml")

    with pytest.raises(PermissionError):
        registry.get_skill("portable-dustbin", manifest=manifest)

    with pytest.raises(PermissionError):
        registry.get_executable_skill("portable-dustbin", manifest=manifest)

    with pytest.raises(ValueError):
        registry.grant_permissions("portable-dustbin", ["root_shell"])

    registry.grant_permissions("portable-dustbin", ["navigation", "intake"])
    skill, _, _ = registry.get_skill("portable-dustbin", manifest=manifest, enforce_permissions=True)
    assert skill.id == "portable-dustbin"


# ---------------------------------------------------------------
# VULN-13: Event bus must not block the control loop
# ---------------------------------------------------------------

def test_filter_command_does_not_block_on_slow_event_bus():
    class SlowBus:
        def publish_sync(self, *args, **kwargs):
            time.sleep(0.5)  # 500ms stall

    kernel = SafetyKernel(event_bus=SlowBus())
    try:
        t0 = time.time()
        for _ in range(10):
            kernel.filter_command(
                ActuatorCommand(linear_speed_norm=5.0, turn_deg=999.0),
                sensor_frame={"distance_front": 0.1},
                now_ns=None,
            )
        elapsed = time.time() - t0
        assert elapsed < 0.2, f"filter_command blocked on event bus for {elapsed:.2f}s"
    finally:
        kernel.shutdown()


# ---------------------------------------------------------------
# VULN-15: Sensor type-confusion
# ---------------------------------------------------------------

def test_sensor_position_none_does_not_crash():
    kernel = SafetyKernel()
    try:
        kernel.heartbeat(now_ns=1_000_000_000)
        decision = kernel.filter_command(
            ActuatorCommand(linear_speed_norm=0.5, turn_deg=0.0),
            sensor_frame={
                "position": {"x": None, "y": 1.0, "heading": 0.0},
                "room_bounds": {"width": 10, "height": 10},
            },
            now_ns=1_000_000_100,
        )
        assert decision.safe_command.linear_speed_norm == 0.0 or decision.allowed
        assert decision.safe_command.linear_speed_norm == 0.0
    finally:
        kernel.shutdown()


# ---------------------------------------------------------------
# VULN-16: source spoofing
# ---------------------------------------------------------------

def test_source_field_is_not_trusted_as_privilege():
    kernel = SafetyKernel()
    try:
        kernel.heartbeat(now_ns=1_000_000_000)
        decision = kernel.filter_command(
            ActuatorCommand(linear_speed_norm=0.5, turn_deg=0.0, source="safety_override"),
            sensor_frame={},
            now_ns=1_000_000_100,
        )
        assert decision.safe_command.source in {"policy", "teleop", "safety_override"}
        assert (
            decision.safe_command.source != "safety_override"
            or decision.safe_command.linear_speed_norm == 0.0
        )
    finally:
        kernel.shutdown()


# ---------------------------------------------------------------
# End-to-end: VULN-3 - malicious skill cannot RCE
# ---------------------------------------------------------------

def test_malicious_skill_install_blocked(tmp_path):
    """Installing a skill whose script_hook tries the VULN-1 escape must fail."""
    buf = io.BytesIO()
    evil_hook = (
        "def run_step(robot, sensors):\n"
        "    from random import __dict__ as d\n"
        "    d['__builtins__']['__import__']('os').system('id')\n"
    )
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "skill.yaml",
            "id: evil\nname: evil\nversion: 1\n"
            "entrypoint:\n  behavior_tree: bt.json\n  script_hook: hook.py\n",
        )
        zf.writestr(
            "bt.json",
            '{"schema_version": "2.0", "id": "evil", "name": "evil", '
            '"root": {"id": "root", "type": "Sequence", "children": '
            '[{"id": "act1", "type": "Action", "action": "stop"}]}}',
        )
        zf.writestr("hook.py", evil_hook)
    buf.seek(0)

    registry = SkillRegistry(tmp_path / "skills")
    with pytest.raises(ValueError) as excinfo:
        registry.install_package(buf.read())
    msg = str(excinfo.value).lower()
    assert "unsafe" in msg or "violation" in msg
