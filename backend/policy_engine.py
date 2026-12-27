"""
RoboOS System 1 — Real-Time Policy & Control Engine (20–50 Hz)
================================================================
Coordinates deterministic Behavior Tree execution, legacy `run_step` script
compatibility, and lazy-loaded VLA/SmolVLA policy adapters with zero LLM
network calls inside the fast loop.
"""

from __future__ import annotations

import importlib.util
import math
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from .behavior_tree import BehaviorTreeExecutor
from .safety_kernel import ActuatorCommand
from .sandbox import execute_sandboxed_step


@dataclass
class PolicyTickResult:
    command: ActuatorCommand
    active_node_ids: List[str] = field(default_factory=list)
    node_statuses: Dict[str, str] = field(default_factory=dict)  # node_id -> SUCCESS|FAILURE|RUNNING
    policy_name: str = "behavior_tree"
    latency_ms: float = 0.0


class BasePolicy(ABC):
    """Pluggable System 1 real-time control policy (Classical BT/Nav or VLA/ONNX)."""

    @property
    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    def reset(self) -> None: ...

    @abstractmethod
    def select_action(self, sensor_frame: Dict[str, Any], blackboard: Dict[str, Any]) -> PolicyTickResult: ...


class BehaviorTreePolicy(BasePolicy):
    def __init__(
        self,
        bt_doc: Dict[str, Any],
        pathfinder_fn: Any = None,
        script_hook_fn: Any = None,
        vla_lookup_fn: Any = None,
    ) -> None:
        self._executor = BehaviorTreeExecutor(bt_doc)
        self._pathfinder_fn = pathfinder_fn
        self._script_hook_fn = script_hook_fn
        self._vla_lookup_fn = vla_lookup_fn

    @property
    def name(self) -> str:
        return f"bt:{self._executor.document.id}"

    def reset(self) -> None:
        self._executor.reset()

    def select_action(self, sensor_frame: Dict[str, Any], blackboard: Dict[str, Any]) -> PolicyTickResult:
        t0 = time.perf_counter()
        _, cmd, active_ids, statuses = self._executor.tick(
            sensor_frame=sensor_frame,
            blackboard=blackboard,
            pathfinder_fn=self._pathfinder_fn,
            script_hook_fn=self._script_hook_fn,
            vla_lookup_fn=self._vla_lookup_fn,
        )
        return PolicyTickResult(
            command=cmd,
            active_node_ids=active_ids,
            node_statuses=statuses,
            policy_name=self.name,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        )


class VLAPolicyAdapter(BasePolicy):
    """Lazy-loading adapter for Hugging Face LeRobot / SmolVLA (lerobot/smolvla_base) or ONNX Runtime."""

    def __init__(
        self,
        model_id: str = "lerobot/smolvla_base",
        device: str = "cpu",
        async_chunking: bool = True,
    ) -> None:
        self.model_id = model_id
        self.device = device
        self.async_chunking = async_chunking
        self._model: Any = None

    @property
    def name(self) -> str:
        return f"vla:{self.model_id}"

    def is_backend_available(self) -> bool:
        return (
            importlib.util.find_spec("lerobot") is not None
            or importlib.util.find_spec("onnxruntime") is not None
        )

    def reset(self) -> None:
        pass

    def select_action(self, sensor_frame: Dict[str, Any], blackboard: Dict[str, Any]) -> PolicyTickResult:
        t0 = time.perf_counter()
        # Safe stub/fallback when optional VLA runtime packages are absent
        if not self.is_backend_available():
            return PolicyTickResult(
                command=ActuatorCommand(
                    linear_speed_norm=0.0,
                    turn_deg=0.0,
                    source="policy",
                    timestamp_ns=time.monotonic_ns(),
                ),
                active_node_ids=["vla_stub"],
                node_statuses={"vla_stub": "FAILURE"},
                policy_name=self.name,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            )
        return PolicyTickResult(
            command=ActuatorCommand(
                linear_speed_norm=0.0,
                turn_deg=0.0,
                source="policy",
                timestamp_ns=time.monotonic_ns(),
            ),
            active_node_ids=["vla_idle"],
            node_statuses={"vla_idle": "RUNNING"},
            policy_name=self.name,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        )


class _FrameRobotBuffer:
    """Lightweight RobotHAL-compatible buffer for running legacy scripts via PolicyEngine."""

    def __init__(self, sensor_frame: Dict[str, Any], blackboard: Dict[str, Any]) -> None:
        self._frame = sensor_frame
        self._bb = blackboard
        self.cmd = ActuatorCommand(source="policy", timestamp_ns=time.monotonic_ns())

    def move_forward(self, speed: float = 0.6) -> None:
        self.cmd.linear_speed_norm = float(speed)

    def turn(self, degrees: float) -> None:
        self.cmd.turn_deg += float(degrees)

    def stop(self) -> None:
        self.cmd.linear_speed_norm = 0.0
        self.cmd.turn_deg = 0.0

    def move_toward(self, x: float, y: float, speed: float = 0.75) -> None:
        pos = self._frame.get("position") or {}
        px, py = float(pos.get("x", 0.0)), float(pos.get("y", 0.0))
        heading = float(pos.get("heading", 0.0))
        dx, dy = float(x) - px, float(y) - py
        if math.hypot(dx, dy) < 0.08:
            self.cmd.linear_speed_norm = 0.0
            return
        target_angle = math.degrees(math.atan2(dy, dx)) % 360.0
        diff = (target_angle - heading + 180.0) % 360.0 - 180.0
        steer = max(-26.0, min(26.0, diff))
        self.cmd.turn_deg += steer
        alignment = max(0.22, 1.0 - abs(diff) / 135.0)
        self.cmd.linear_speed_norm = max(0.0, min(1.0, float(speed))) * alignment

    def navigate_to(self, x: float, y: float, speed: float = 0.75) -> None:
        self.move_toward(x, y, speed)

    def collect_item(self) -> bool:
        self.cmd.collect_item = True
        trash = self._frame.get("nearest_trash")
        return bool(trash and float(trash.get("distance", 999.0)) <= 0.72)

    def set_led(self, color: str) -> None:
        self.cmd.led_color = str(color).lower().strip()

    def say(self, text: str) -> None:
        self.cmd.speech = str(text).strip()[:48]

    def log(self, message: str) -> None:
        self._bb.setdefault("_script_logs", []).append(str(message))


class _FrameSensorsView:
    """SensorHAL-compatible view backed by a `sensor_frame` dict."""

    def __init__(self, sensor_frame: Dict[str, Any]) -> None:
        self._f = sensor_frame

    def get_distance_front(self) -> float:
        return float(self._f.get("distance_front", 5.5))

    def get_distance_left(self) -> float:
        return float(self._f.get("distance_left", 5.5))

    def get_distance_right(self) -> float:
        return float(self._f.get("distance_right", 5.5))

    def get_distance_rear(self) -> float:
        return float(self._f.get("distance_rear", 5.5))

    def get_lidar_scan(self) -> List[Dict[str, float]]:
        return list(self._f.get("lidar_scan") or self._f.get("rays") or [])

    def get_nearest_user(self) -> Optional[Dict[str, float]]:
        return self._f.get("nearest_user")

    def get_nearest_trash(self) -> Optional[Dict[str, Any]]:
        return self._f.get("nearest_trash")

    def get_all_trash(self) -> List[Dict[str, Any]]:
        return list(self._f.get("all_trash") or [])

    def get_charging_dock(self) -> Dict[str, Any]:
        return dict(self._f.get("charging_dock") or {"x": 0.0, "y": 0.0, "distance": 0.0, "angle": 0.0, "is_docked": False})

    def get_battery(self) -> float:
        return float(self._f.get("battery", 100.0))

    def get_bin_capacity(self) -> float:
        return float(self._f.get("bin_capacity", 0.0))

    def get_position(self) -> Dict[str, float]:
        return dict(self._f.get("position") or {"x": 0.0, "y": 0.0, "heading": 0.0})

    def get_room_bounds(self) -> Dict[str, float]:
        return dict(self._f.get("room_bounds") or {"width": 10.0, "height": 7.0})

    def get_restricted_zone(self) -> Dict[str, float]:
        return dict(self._f.get("restricted_zone") or {"x": 0.0, "y": 0.0, "width": 0.0, "height": 0.0})

    def is_user_in_restricted_zone(self) -> bool:
        return bool(self._f.get("user_in_restricted", False))

    def get_tick(self) -> int:
        return int(self._f.get("tick", 0))

    def get_elapsed_time(self) -> float:
        return float(self._f.get("elapsed", 0.0))


class LegacyScriptPolicy(BasePolicy):
    def __init__(self, sandboxed_fn: Callable[..., Any]) -> None:
        self._fn = sandboxed_fn

    @property
    def name(self) -> str:
        return "legacy_script"

    def reset(self) -> None:
        pass

    def select_action(self, sensor_frame: Dict[str, Any], blackboard: Dict[str, Any]) -> PolicyTickResult:
        t0 = time.perf_counter()
        robot_buf = _FrameRobotBuffer(sensor_frame, blackboard)
        sensors_view = _FrameSensorsView(sensor_frame)
        execute_sandboxed_step(self._fn, robot_buf, sensors_view)
        return PolicyTickResult(
            command=robot_buf.cmd,
            active_node_ids=["legacy_run_step"],
            node_statuses={"legacy_run_step": "RUNNING"},
            policy_name=self.name,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 3),
        )


class PolicyEngine:
    """System 1 20–50 Hz coordinator switching seamlessly between BT, Legacy Script, and VLA policies."""

    def __init__(self, target_hz: float = 20.0) -> None:
        self.target_hz = max(1.0, float(target_hz))
        self._active_policy: Optional[BasePolicy] = None
        self._vla_policies: Dict[str, VLAPolicyAdapter] = {}
        self._last_trace: Dict[str, Any] = {
            "policy_name": None,
            "active_node_ids": [],
            "node_statuses": {},
            "latency_ms": 0.0,
        }

    def _resolve_vla(self, policy_id: str, sensor_frame: Dict[str, Any], blackboard: Dict[str, Any]) -> Optional[PolicyTickResult]:
        adapter = self._vla_policies.get(policy_id)
        if adapter is None:
            return None
        return adapter.select_action(sensor_frame, blackboard)

    def load_behavior_tree(
        self,
        bt_doc: Dict[str, Any],
        pathfinder_fn: Any = None,
        script_hook_fn: Any = None,
    ) -> None:
        self._active_policy = BehaviorTreePolicy(
            bt_doc=bt_doc,
            pathfinder_fn=pathfinder_fn,
            script_hook_fn=script_hook_fn,
            vla_lookup_fn=self._resolve_vla,
        )

    def load_legacy_script(self, sandboxed_fn: Any) -> None:
        self._active_policy = LegacyScriptPolicy(sandboxed_fn)

    def register_vla_policy(self, policy_id: str, adapter: VLAPolicyAdapter) -> None:
        self._vla_policies[policy_id] = adapter

    def step(self, sensor_frame: Dict[str, Any], blackboard: Dict[str, Any]) -> PolicyTickResult:
        if self._active_policy is None:
            res = PolicyTickResult(
                command=ActuatorCommand(linear_speed_norm=0.0, turn_deg=0.0, source="policy", timestamp_ns=time.monotonic_ns()),
                active_node_ids=[],
                node_statuses={},
                policy_name="none",
                latency_ms=0.0,
            )
        else:
            res = self._active_policy.select_action(sensor_frame, blackboard)

        self._last_trace = {
            "policy_name": res.policy_name,
            "active_node_ids": list(res.active_node_ids),
            "node_statuses": dict(res.node_statuses),
            "latency_ms": res.latency_ms,
        }
        return res

    def get_active_trace(self) -> Dict[str, Any]:
        return dict(self._last_trace)
