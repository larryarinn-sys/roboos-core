"""
RoboOS Hardware Abstraction Layer (HAL)
=======================================

Uniform `RobotHAL` / `SensorHAL` interfaces, URDF-compatible `RobotManifest`,
unified `HardwareDriver` contract behind Layer 0 `SafetyKernel`, and restricted
`SafeRobotProxy` for sandboxed scripts.
"""

from __future__ import annotations

import math
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import yaml

from .safety_kernel import ActuatorCommand, SafetyDecision, SafetyKernel, SafetyLimits


@dataclass
class RobotManifest:
    """URDF-compatible robot embodiment manifest loaded from YAML."""

    robot_id: str
    name: str
    description: str
    kinematics_type: str
    footprint_radius_m: float
    max_climb_height_m: float
    capabilities: List[str]
    sensors: List[Dict[str, Any]]
    actuators: List[Dict[str, Any]]
    safety_limits: SafetyLimits
    urdf_ref: Optional[str] = None
    wheel_base_m: float = 0.34

    @classmethod
    def from_yaml(cls, path: Path) -> "RobotManifest":
        file_path = Path(path)
        raw = yaml.safe_load(file_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"Invalid manifest YAML in {file_path}: expected mapping")

        kin = raw.get("kinematics") or {}
        lim = raw.get("safety_limits") or {}

        limits = SafetyLimits(
            max_linear_speed_mps=float(lim.get("max_linear_speed_mps", 2.25)),
            max_reverse_speed_mps=float(lim.get("max_reverse_speed_mps", 1.0)),
            max_angular_speed_deg_s=float(lim.get("max_angular_speed_deg_s", 180.0)),
            max_turn_per_tick_deg=float(lim.get("max_turn_per_tick_deg", 35.0)),
            min_obstacle_stop_m=float(lim.get("min_obstacle_stop_m", 0.22)),
            watchdog_timeout_ms=int(lim.get("watchdog_timeout_ms", 500)),
            critical_battery_dock_pct=float(lim.get("critical_battery_dock_pct", 10.0)),
            geofence_margin_m=float(lim.get("geofence_margin_m", 0.28)),
        )

        return cls(
            robot_id=str(raw.get("robot_id") or file_path.stem),
            name=str(raw.get("name") or file_path.stem),
            description=str(raw.get("description") or ""),
            kinematics_type=str(kin.get("type", "differential_drive")),
            footprint_radius_m=float(kin.get("footprint_radius_m", 0.28)),
            max_climb_height_m=float(kin.get("max_climb_height_m", 0.015)),
            capabilities=[str(c) for c in (raw.get("capabilities") or [])],
            sensors=[dict(s) for s in (raw.get("sensors") or [])],
            actuators=[dict(a) for a in (raw.get("actuators") or [])],
            safety_limits=limits,
            urdf_ref=raw.get("urdf_ref"),
            wheel_base_m=float(kin.get("wheel_base_m", 0.34)),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": "2.0",
            "robot_id": self.robot_id,
            "name": self.name,
            "description": self.description,
            "urdf_ref": self.urdf_ref,
            "kinematics": {
                "type": self.kinematics_type,
                "footprint_radius_m": self.footprint_radius_m,
                "wheel_base_m": self.wheel_base_m,
                "max_climb_height_m": self.max_climb_height_m,
            },
            "capabilities": list(self.capabilities),
            "sensors": [dict(s) for s in self.sensors],
            "actuators": [dict(a) for a in self.actuators],
            "safety_limits": {
                "max_linear_speed_mps": self.safety_limits.max_linear_speed_mps,
                "max_reverse_speed_mps": self.safety_limits.max_reverse_speed_mps,
                "max_angular_speed_deg_s": self.safety_limits.max_angular_speed_deg_s,
                "max_turn_per_tick_deg": self.safety_limits.max_turn_per_tick_deg,
                "min_obstacle_stop_m": self.safety_limits.min_obstacle_stop_m,
                "watchdog_timeout_ms": self.safety_limits.watchdog_timeout_ms,
                "critical_battery_dock_pct": self.safety_limits.critical_battery_dock_pct,
                "geofence_margin_m": self.safety_limits.geofence_margin_m,
            },
        }

    def to_yaml(self) -> str:
        return yaml.safe_dump(self.to_dict(), sort_keys=False)

    def missing_capabilities(self, required: List[str]) -> List[str]:
        cap_set = set(self.capabilities)
        missing: List[str] = []
        for cap in required:
            if cap not in cap_set and cap not in missing:
                missing.append(cap)
        return missing


def discover_manifests(manifests_dir: Path) -> Dict[str, RobotManifest]:
    """Load all YAML manifests in `manifests_dir` keyed by file stem."""
    found: Dict[str, RobotManifest] = {}
    if not manifests_dir.exists():
        return found
    for path in sorted(manifests_dir.glob("*.yaml")):
        found[path.stem] = RobotManifest.from_yaml(path)
    for path in sorted(manifests_dir.glob("*.yml")):
        if path.stem not in found:
            found[path.stem] = RobotManifest.from_yaml(path)
    return found


class HardwareDriver(ABC):
    """Unified physical or simulated driver contract behind Layer 0 SafetyKernel."""

    @property
    @abstractmethod
    def driver_name(self) -> str: ...

    @abstractmethod
    def connect(self) -> None: ...

    @abstractmethod
    def disconnect(self) -> None: ...

    @abstractmethod
    def read_sensor_frame(self) -> Dict[str, Any]: ...

    @abstractmethod
    def apply_safe_command(self, cmd: ActuatorCommand) -> Dict[str, Any]: ...

    @abstractmethod
    def emergency_stop(self) -> None: ...

    @abstractmethod
    def ping_heartbeat(self) -> float:
        """Returns round-trip heartbeat latency in milliseconds."""


class RobotHAL(ABC):
    """Abstract actuator interface for RoboOS-compatible robots."""

    __slots__ = ()

    @abstractmethod
    def move_forward(self, speed: float = 0.6) -> None:
        """Drive forward at normalized speed in [-1.0, 1.0]."""

    @abstractmethod
    def turn(self, degrees: float) -> None:
        """Rotate heading by `degrees` (+ right / CW, - left / CCW)."""

    @abstractmethod
    def stop(self) -> None:
        """Immediately halt wheel actuation for the current tick."""

    @abstractmethod
    def move_toward(self, x: float, y: float, speed: float = 0.75) -> None:
        """Steer directly toward world coordinates (x, y) in meters."""

    @abstractmethod
    def navigate_to(self, x: float, y: float, speed: float = 0.75) -> None:
        """Plan a collision-free A* path to (x, y) around obstacles and follow it."""

    @abstractmethod
    def collect_item(self) -> bool:
        """Attempt to pick up a nearby item (e.g., trash). Returns True if collected."""

    @abstractmethod
    def set_led(self, color: str) -> None:
        """Set the chassis status LED color ('cyan', 'green', 'amber', 'red', 'blue')."""

    @abstractmethod
    def say(self, text: str) -> None:
        """Display a brief status speech bubble above the robot and log it."""

    @abstractmethod
    def log(self, message: str) -> None:
        """Emit a message to the RoboOS system console."""


class SensorHAL(ABC):
    """Abstract sensor interface for RoboOS-compatible robots."""

    @abstractmethod
    def get_distance_front(self) -> float:
        """Return clearance in meters to nearest obstacle directly ahead (0 deg)."""

    @abstractmethod
    def get_distance_left(self) -> float:
        """Return clearance in meters to nearest obstacle at -45 deg."""

    @abstractmethod
    def get_distance_right(self) -> float:
        """Return clearance in meters to nearest obstacle at +45 deg."""

    @abstractmethod
    def get_distance_rear(self) -> float:
        """Return clearance in meters to nearest obstacle behind (180 deg)."""

    @abstractmethod
    def get_lidar_scan(self) -> List[Dict[str, float]]:
        """Return full 270-degree LiDAR sweep as list of {'angle', 'distance'}."""

    @abstractmethod
    def get_nearest_user(self) -> Optional[Dict[str, float]]:
        """Return {'x', 'y', 'distance', 'angle'} of the User beacon, or None."""

    @abstractmethod
    def get_nearest_trash(self) -> Optional[Dict[str, Any]]:
        """Return {'id', 'x', 'y', 'distance', 'angle'} of nearest trash, or None."""

    @abstractmethod
    def get_all_trash(self) -> List[Dict[str, Any]]:
        """Return list of all remaining trash items sorted by distance."""

    @abstractmethod
    def get_charging_dock(self) -> Dict[str, Any]:
        """Return {'x', 'y', 'distance', 'angle', 'is_docked'} of the charging pad."""

    @abstractmethod
    def get_battery(self) -> float:
        """Return remaining battery percentage in [0.0, 100.0]."""

    @abstractmethod
    def get_bin_capacity(self) -> float:
        """Return dustbin fill percentage in [0.0, 100.0]."""

    @abstractmethod
    def get_position(self) -> Dict[str, float]:
        """Return {'x', 'y', 'heading'} in meters and degrees."""

    @abstractmethod
    def get_room_bounds(self) -> Dict[str, float]:
        """Return {'width', 'height'} of the room in meters."""

    @abstractmethod
    def get_restricted_zone(self) -> Dict[str, float]:
        """Return {'x', 'y', 'width', 'height'} of the restricted area."""

    @abstractmethod
    def is_user_in_restricted_zone(self) -> bool:
        """Return True if the User beacon is inside the restricted zone."""

    @abstractmethod
    def get_tick(self) -> int:
        """Return the monotonically increasing simulation tick counter."""

    @abstractmethod
    def get_elapsed_time(self) -> float:
        """Return elapsed simulation seconds since start/reset."""


class SafeRobotProxy(RobotHAL):
    """
    Restricted proxy passed to legacy/hook `run_step(robot, sensors)` scripts.
    Exposes ONLY public HAL methods; blocks `_sim` or driver reference access,
    and buffers intents into an ActuatorCommand filtered by SafetyKernel.
    """

    __slots__ = ("_buffer", "_log_cb", "_nav_cb", "_collect_cb")

    def __init__(
        self,
        log_cb: Optional[Callable[[str], None]] = None,
        nav_cb: Optional[Callable[[float, float], Tuple[float, float]]] = None,
        collect_cb: Optional[Callable[[], bool]] = None,
        pos_cb: Optional[Callable[[], Dict[str, float]]] = None,
        trace_cb: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._buffer: Dict[str, Any] = {
            "cmd": ActuatorCommand(source="policy", timestamp_ns=time.monotonic_ns()),
            "pos_cb": pos_cb,
            "trace_cb": trace_cb,
        }
        self._log_cb = log_cb
        self._nav_cb = nav_cb
        self._collect_cb = collect_cb

    def _trace(self, call: str) -> None:
        cb = self._buffer.get("trace_cb")
        if cb is not None:
            cb(call)

    def move_forward(self, speed: float = 0.6) -> None:
        val = float(speed)
        self._buffer["cmd"].linear_speed_norm = val
        self._trace(f"robot.move_forward({val:.2f})")

    def turn(self, degrees: float) -> None:
        delta = float(degrees)
        self._buffer["cmd"].turn_deg += delta
        self._trace(f"robot.turn({delta:+.1f}°)")

    def stop(self) -> None:
        cmd: ActuatorCommand = self._buffer["cmd"]
        cmd.linear_speed_norm = 0.0
        cmd.turn_deg = 0.0
        self._trace("robot.stop()")

    def _steer_toward_point(self, tx: float, ty: float, speed: float) -> None:
        fx, fy, fspd = float(tx), float(ty), float(speed)
        cmd: ActuatorCommand = self._buffer["cmd"]
        if any(math.isnan(v) or math.isinf(v) for v in (fx, fy, fspd)):
            cmd.linear_speed_norm = float("nan")
            cmd.turn_deg = float("nan")
            return

        pos_cb = self._buffer.get("pos_cb")
        if pos_cb is None:
            cmd.linear_speed_norm = fspd
            return

        pos = pos_cb()
        px = float(pos.get("x", 0.0))
        py = float(pos.get("y", 0.0))
        heading = float(pos.get("heading", 0.0))

        dx = fx - px
        dy = fy - py
        dist = math.hypot(dx, dy)
        if dist < 0.08:
            cmd.linear_speed_norm = 0.0
            return

        target_angle = math.degrees(math.atan2(dy, dx)) % 360.0
        diff = (target_angle - heading + 180.0) % 360.0 - 180.0

        max_steer = 26.0
        steer = max(-max_steer, min(max_steer, diff))
        cmd.turn_deg += steer

        alignment = max(0.22, 1.0 - abs(diff) / 135.0)
        cmd.linear_speed_norm = max(0.0, fspd) * alignment

    def move_toward(self, x: float, y: float, speed: float = 0.75) -> None:
        self._steer_toward_point(x, y, speed)
        self._trace(f"robot.move_toward({float(x):.2f}, {float(y):.2f}, speed={float(speed):.2f})")

    def navigate_to(self, x: float, y: float, speed: float = 0.75) -> None:
        fx, fy, fspd = float(x), float(y), float(speed)
        if any(math.isnan(v) or math.isinf(v) for v in (fx, fy, fspd)):
            self._buffer["cmd"].linear_speed_norm = float("nan")
            self._buffer["cmd"].turn_deg = float("nan")
            return
        if self._nav_cb is not None:
            wx, wy = self._nav_cb(fx, fy)
        else:
            wx, wy = fx, fy
        self._steer_toward_point(wx, wy, fspd)
        self._trace(f"robot.navigate_to({fx:.2f}, {fy:.2f}) -> wp({wx:.2f}, {wy:.2f})")

    def collect_item(self) -> bool:
        self._buffer["cmd"].collect_item = True
        ok = bool(self._collect_cb()) if self._collect_cb is not None else False
        self._trace(f"robot.collect_item() -> {ok}")
        return ok

    def set_led(self, color: str) -> None:
        allowed = {"cyan", "green", "amber", "red", "blue", "white"}
        c = str(color).lower().strip()
        resolved = c if c in allowed else "cyan"
        self._buffer["cmd"].led_color = resolved
        self._trace(f"robot.set_led('{resolved}')")

    def say(self, text: str) -> None:
        msg = str(text).strip()[:48]
        if msg:
            self._buffer["cmd"].speech = msg
            self._trace(f"robot.say('{msg}')")

    def log(self, message: str) -> None:
        txt = str(message)
        if self._log_cb is not None:
            self._log_cb(txt)
        self._trace(f"robot.log('{txt[:32]}')")

    def flush_command(self) -> ActuatorCommand:
        cmd: ActuatorCommand = self._buffer["cmd"]
        cmd.timestamp_ns = time.monotonic_ns()
        self._buffer["cmd"] = ActuatorCommand(
            source="policy", timestamp_ns=time.monotonic_ns()
        )
        return cmd


class SimulatorRobot(RobotHAL):
    """2D Simulator implementation of `RobotHAL` routed unconditionally through Layer 0 `SafetyKernel`."""

    def __init__(self, sim: Any, safety_kernel: Optional[SafetyKernel] = None) -> None:
        self._sim = sim
        self._safety: SafetyKernel = (
            safety_kernel
            or getattr(sim, "safety_kernel", None)
            or SafetyKernel()
        )
        self._last_tick: Optional[int] = getattr(sim, "tick_count", None)
        self._pending = ActuatorCommand(source="policy", timestamp_ns=time.monotonic_ns())

    def _trace(self, call: str) -> None:
        self._sim.record_trace(call)

    def _sync_tick(self) -> None:
        cur_tick = getattr(self._sim, "tick_count", None)
        if cur_tick is not None and cur_tick != self._last_tick:
            self._last_tick = cur_tick
            self._pending = ActuatorCommand(source="policy", timestamp_ns=time.monotonic_ns())

    def _get_sensor_frame(self) -> Dict[str, Any]:
        if hasattr(self._sim, "get_sensor_frame"):
            return self._sim.get_sensor_frame()
        if hasattr(self._sim, "sensor_frame"):
            return self._sim.sensor_frame()
        return {}

    def _get_pose(self) -> Tuple[float, float, float]:
        if (
            hasattr(self._sim, "robot_x")
            and hasattr(self._sim, "robot_y")
            and hasattr(self._sim, "robot_heading")
        ):
            return (
                float(self._sim.robot_x),
                float(self._sim.robot_y),
                float(self._sim.robot_heading),
            )
        frame = self._get_sensor_frame()
        pos = frame.get("position") or {}
        return (
            float(pos.get("x", 0.0) or 0.0),
            float(pos.get("y", 0.0) or 0.0),
            float(pos.get("heading", 0.0) or 0.0),
        )

    def _flush(self) -> SafetyDecision:
        self._pending.timestamp_ns = time.monotonic_ns()
        frame = self._get_sensor_frame()
        decision: SafetyDecision = self._safety.filter_command(self._pending, frame)
        safe_cmd = decision.safe_command
        self._sim.intent_speed = safe_cmd.linear_speed_norm
        self._sim.intent_turn_deg = safe_cmd.turn_deg
        if safe_cmd.led_color and hasattr(self._sim, "led_color"):
            self._sim.led_color = safe_cmd.led_color
            if hasattr(self._sim, "led_overridden"):
                self._sim.led_overridden = True
        return decision

    def reset_tick(self) -> None:
        self._last_tick = getattr(self._sim, "tick_count", None)
        self._pending = ActuatorCommand(source="policy", timestamp_ns=time.monotonic_ns())

    def move_forward(self, speed: float = 0.6) -> None:
        self._sync_tick()
        val = float(speed)
        self._pending.linear_speed_norm = val
        self._flush()
        self._trace(f"robot.move_forward({val:.2f})")

    def turn(self, degrees: float) -> None:
        self._sync_tick()
        delta = float(degrees)
        self._pending.turn_deg += delta
        self._flush()
        self._trace(f"robot.turn({delta:+.1f}°)")

    def stop(self) -> None:
        self._sync_tick()
        self._pending.linear_speed_norm = 0.0
        self._pending.turn_deg = 0.0
        self._flush()
        self._trace("robot.stop()")

    def _steer_toward_point(self, tx: float, ty: float, speed: float) -> None:
        self._sync_tick()
        fx, fy, fspd = float(tx), float(ty), float(speed)
        if any(math.isnan(v) or math.isinf(v) for v in (fx, fy, fspd)):
            self._pending.linear_speed_norm = float("nan")
            self._pending.turn_deg = float("nan")
            self._flush()
            return

        px, py, heading = self._get_pose()
        dx = fx - px
        dy = fy - py
        dist = math.hypot(dx, dy)
        if dist < 0.08:
            self._pending.linear_speed_norm = 0.0
            self._flush()
            return

        target_angle = math.degrees(math.atan2(dy, dx)) % 360.0
        diff = (target_angle - heading + 180.0) % 360.0 - 180.0

        max_steer = 26.0
        steer = max(-max_steer, min(max_steer, diff))
        self._pending.turn_deg += steer

        alignment = max(0.22, 1.0 - abs(diff) / 135.0)
        self._pending.linear_speed_norm = max(0.0, fspd) * alignment
        self._flush()

    def move_toward(self, x: float, y: float, speed: float = 0.75) -> None:
        self._steer_toward_point(x, y, speed)
        self._trace(f"robot.move_toward({float(x):.2f}, {float(y):.2f}, speed={float(speed):.2f})")

    def navigate_to(self, x: float, y: float, speed: float = 0.75) -> None:
        fx, fy, fspd = float(x), float(y), float(speed)
        if any(math.isnan(v) or math.isinf(v) for v in (fx, fy, fspd)):
            self._steer_toward_point(fx, fy, fspd)
            return
        wx, wy = self._sim.compute_next_waypoint(fx, fy)
        self._steer_toward_point(wx, wy, fspd)
        self._trace(f"robot.navigate_to({fx:.2f}, {fy:.2f}) -> wp({wx:.2f}, {wy:.2f})")

    def collect_item(self) -> bool:
        self._sync_tick()
        if self._safety.estop_active:
            self._flush()
            self._trace("robot.collect_item() -> False (ESTOP)")
            return False
        self._pending.collect_item = True
        decision = self._flush()
        if not decision.allowed:
            return False
        ok = self._sim.try_collect_nearest_trash()
        self._trace(f"robot.collect_item() -> {ok}")
        return ok

    def set_led(self, color: str) -> None:
        self._sync_tick()
        allowed = {"cyan", "green", "amber", "red", "blue", "white"}
        c = str(color).lower().strip()
        resolved = c if c in allowed else "cyan"
        self._pending.led_color = resolved
        decision = self._flush()
        self._trace(f"robot.set_led('{decision.safe_command.led_color or resolved}')")

    def say(self, text: str) -> None:
        self._sync_tick()
        msg = str(text).strip()[:48]
        if msg:
            self._pending.speech = msg
            if hasattr(self._sim, "set_speech"):
                self._sim.set_speech(msg)
            self._trace(f"robot.say('{msg}')")

    def log(self, message: str) -> None:
        txt = str(message)
        if hasattr(self._sim, "add_log"):
            self._sim.add_log("SCRIPT", txt)
        self._trace(f"robot.log('{txt[:32]}')")


class SimulatorSensors(SensorHAL):
    """2D Simulator implementation of `SensorHAL`."""

    def __init__(self, sim: Any) -> None:
        self._sim = sim

    def get_distance_front(self) -> float:
        return round(self._sim.distance_front, 3)

    def get_distance_left(self) -> float:
        return round(self._sim.distance_left, 3)

    def get_distance_right(self) -> float:
        return round(self._sim.distance_right, 3)

    def get_distance_rear(self) -> float:
        return round(self._sim.distance_rear, 3)

    def get_lidar_scan(self) -> List[Dict[str, float]]:
        return [
            {"angle": r["offset"], "distance": r["distance"]}
            for r in self._sim.sensor_rays
        ]

    def get_nearest_user(self) -> Optional[Dict[str, float]]:
        return self._sim.get_user_reading()

    def get_nearest_trash(self) -> Optional[Dict[str, Any]]:
        return self._sim.get_nearest_trash_reading()

    def get_all_trash(self) -> List[Dict[str, Any]]:
        return self._sim.get_all_trash_readings()

    def get_charging_dock(self) -> Dict[str, Any]:
        return self._sim.get_charging_dock_reading()

    def get_battery(self) -> float:
        return round(self._sim.battery, 2)

    def get_bin_capacity(self) -> float:
        return round(self._sim.bin_capacity, 1)

    def get_position(self) -> Dict[str, float]:
        return {
            "x": round(self._sim.robot_x, 3),
            "y": round(self._sim.robot_y, 3),
            "heading": round(self._sim.robot_heading, 2),
        }

    def get_room_bounds(self) -> Dict[str, float]:
        return {"width": self._sim.room_width, "height": self._sim.room_height}

    def get_restricted_zone(self) -> Dict[str, float]:
        rz = self._sim.restricted_zone
        return {
            "x": rz["x"],
            "y": rz["y"],
            "width": rz["width"],
            "height": rz["height"],
        }

    def is_user_in_restricted_zone(self) -> bool:
        return self._sim.is_user_in_restricted_zone()

    def get_tick(self) -> int:
        return self._sim.tick_count

    def get_elapsed_time(self) -> float:
        return round(self._sim.tick_count / self._sim.BASE_HZ, 2)
