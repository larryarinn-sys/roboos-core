"""
RoboOS 2D Physics & Room Simulation Engine
==========================================
Simulates a 10m x 7m robotics environment at 20 Hz (scalable 0.25x-4x) with:
- Multi-map support (Studio Lab, Smart Home, Warehouse, Open Arena)
- Circle-vs-AABB collision physics & smooth wall sliding
- 37-ray 270-degree scanning LiDAR + rear proximity sensor
- Cached real-time A* path planning (`planned_path` streamed to UI)
- Layer 0 SafetyKernel supervision + System 1 PolicyEngine (BT & Legacy scripts)
- Async Event Bus telemetry/safety emission
"""

from __future__ import annotations

import math
import random
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from .event_bus import (
    TOPIC_CONTROL_CMD_RAW,
    TOPIC_CONTROL_CMD_SAFE,
    TOPIC_SENSORS_STATE,
    EventBus,
    event_bus as default_event_bus,
)
from .hardware_api import RobotManifest, SafeRobotProxy, SimulatorSensors
from .maps import MAPS
from .pathfinder import GridPathfinder
from .policy_engine import PolicyEngine
from .safety_kernel import ActuatorCommand, SafetyDecision, SafetyKernel, SafetyLimits
from .sandbox import SandboxTimeoutError, execute_sandboxed_step


@dataclass
class TrashItem:
    id: str
    x: float
    y: float
    kind: str = "paper"


class RoomSimulator:
    """Core 2D room simulation state and physics stepper."""

    BASE_HZ = 20.0
    MAX_LINEAR_SPEED = 2.25  # meters / second at speed=1.0
    ROBOT_RADIUS = 0.28      # meters
    MAX_SENSOR_RANGE = 5.5   # meters
    PICKUP_RADIUS = 0.72     # meters
    BIN_ITEM_WEIGHT = 12.5   # % capacity per item (8 items = 100%)

    def __init__(
        self,
        map_id: str = "studio_lab",
        event_bus: Optional[EventBus] = None,
        safety_limits: Optional[SafetyLimits] = None,
        manifest: Optional[RobotManifest] = None,
        map_config: Optional[Dict[str, Any]] = None,
        telemetry_recorder: Optional[Any] = None,
    ) -> None:
        self.map_id: str = map_id if map_id in MAPS else "studio_lab"
        self.room_width: float = 10.0
        self.room_height: float = 7.0
        self.obstacles: List[Dict[str, Any]] = []
        self.charging_dock: Dict[str, Any] = {}
        self.restricted_zone: Dict[str, Any] = {}
        self._custom_obs_seq: int = 1
        self._obstacles_version: int = 0
        self._custom_map_config: Optional[Dict[str, Any]] = map_config
        self.telemetry_recorder: Optional[Any] = telemetry_recorder
        self.last_interventions: List[Dict[str, Any]] = []

        if manifest is None:
            default_manifest_path = Path(__file__).resolve().parent.parent / "manifests" / "dustbin_bot.yaml"
            if default_manifest_path.exists():
                manifest = RobotManifest.from_yaml(default_manifest_path)
            else:
                manifest = RobotManifest(
                    robot_id="dustbin-bot-v1",
                    name="RoboOS Portable Dustbin",
                    description="Default indoor differential-drive robot",
                    kinematics_type="differential_drive",
                    footprint_radius_m=self.ROBOT_RADIUS,
                    max_climb_height_m=0.015,
                    capabilities=[
                        "planar_navigation",
                        "obstacle_avoidance",
                        "item_collection",
                        "user_tracking",
                        "auto_docking",
                        "status_led",
                        "speech_bubble",
                    ],
                    sensors=[],
                    actuators=[],
                    safety_limits=safety_limits or SafetyLimits(),
                )
        self.manifest: RobotManifest = manifest
        effective_limits = safety_limits or manifest.safety_limits

        # OS Kernel Subsystems
        self.event_bus: EventBus = event_bus or default_event_bus
        self.auto_heartbeat: bool = True
        self.state: str = "IDLE"  # IDLE | RUNNING | PAUSED | STOPPED | ERROR
        self.safety_kernel: SafetyKernel = SafetyKernel(
            limits=effective_limits,
            control_hz=self.BASE_HZ,
            event_bus=self.event_bus,
            idle_guard=lambda: self.state != "RUNNING" and self.auto_heartbeat,
        )
        self.policy_engine: PolicyEngine = PolicyEngine(target_hz=self.BASE_HZ)
        self.blackboard: Dict[str, Any] = {}

        # State
        self.sim_speed: float = 1.0
        self.sim_speed: float = 1.0
        self.tick_count: int = 0
        self.last_error: Optional[str] = None
        self.last_step_ms: float = 0.0

        # Robot Pose & Telemetry
        self.robot_x: float = 1.8
        self.robot_y: float = 3.5
        self.robot_heading: float = 0.0
        self.battery: float = 100.0
        self.bin_capacity: float = 0.0
        self.collected_count: int = 0
        self.is_docked: bool = False
        self._full_charge_logged: bool = False

        # Visual Chassis Indicators
        self.led_color: str = "cyan"
        self.led_overridden: bool = False
        self.speech_bubble: Optional[str] = None
        self.speech_ttl: int = 0
        self.last_collect_tick: int = -100

        # Actuation intents & Kinematics
        self.intent_speed: float = 0.0
        self.intent_turn_deg: float = 0.0
        self.linear_vel_mps: float = 0.0
        self.wheel_left: float = 0.0
        self.wheel_right: float = 0.0

        # Sensor readings
        self.distance_front: float = self.MAX_SENSOR_RANGE
        self.distance_left: float = self.MAX_SENSOR_RANGE
        self.distance_right: float = self.MAX_SENSOR_RANGE
        self.distance_rear: float = self.MAX_SENSOR_RANGE
        self.sensor_rays: List[Dict[str, float]] = []

        # Pathfinding & Cache (BUG-07)
        self.pathfinder: Optional[GridPathfinder] = None
        self.planned_path: List[Tuple[float, float]] = []
        self._cached_path_goal: Optional[Tuple[float, float]] = None
        self._cached_path_obs_ver: int = -1
        self._cached_waypoints: List[Tuple[float, float]] = []
        self._nav_called_this_tick: bool = False
        self.last_trace: List[str] = []
        self._tick_trace: List[str] = []
        self.last_bt_trace: Dict[str, Any] = {}

        # Dynamic Entities
        self.user_x: float = 7.4
        self.user_y: float = 2.1
        self.trash_items: List[TrashItem] = []
        self._trash_seq: int = 1
        self.trail: Deque[Tuple[float, float]] = deque(maxlen=110)

        # Console logs
        self.logs: Deque[Dict[str, Any]] = deque(maxlen=180)
        self._log_seq: int = 1

        # Active control callback (legacy/script) or Behavior Tree
        self.active_fn: Optional[Callable[..., Any]] = None
        self._bound_fn: Optional[Callable[..., Any]] = None
        self.active_code: str = ""
        self.active_apis: List[str] = []
        self.active_bt: Optional[Dict[str, Any]] = None
        self._active_mode: str = "script"

        # Restricted HAL instances (SafeRobotProxy hides _sim internals)
        self.robot_hal = SafeRobotProxy(
            log_cb=lambda msg: self.add_log("SCRIPT", msg),
            nav_cb=self.compute_next_waypoint,
            collect_cb=self.try_collect_nearest_trash,
            pos_cb=lambda: {
                "x": self.robot_x,
                "y": self.robot_y,
                "heading": self.robot_heading,
            },
            trace_cb=self.record_trace,
        )
        self.sensors_hal = SimulatorSensors(self)

        self._apply_map(self.map_id, log_msg=False, cfg_override=self._custom_map_config)
        self.apply_manifest(self.manifest, log_msg=False)
        self.add_log(
            "SYS",
            f"RoboOS Core Simulator ready ({self.room_width:.0f}m x {self.room_height:.0f}m — {MAPS.get(self.map_id, {}).get('name', self.map_id)}).",
        )

    def apply_manifest(self, manifest: RobotManifest, log_msg: bool = True) -> None:
        """Hot-swap robot embodiment manifest, footprint, and Layer 0 safety limits."""
        self.manifest = manifest
        self.ROBOT_RADIUS = float(manifest.footprint_radius_m)
        self.MAX_LINEAR_SPEED = float(manifest.safety_limits.max_linear_speed_mps)
        for act in manifest.actuators:
            if act.get("type") == "intake" and act.get("pickup_radius_m") is not None:
                self.PICKUP_RADIUS = float(act["pickup_radius_m"])
        self.safety_kernel.update_limits(manifest.safety_limits)
        self._rebuild_pathfinder()
        self._update_sensors()
        if log_msg:
            self.add_log(
                "SYS",
                f"Swapped robot manifest to {manifest.name} ({manifest.robot_id}).",
            )

    # ------------------------------------------------------------------
    # Behavior Tree / Script Loading & E-STOP Controls
    # ------------------------------------------------------------------

    def load_behavior_tree(
        self, bt_doc: Dict[str, Any], preview_code: Optional[str] = None
    ) -> None:
        self.policy_engine.load_behavior_tree(
            bt_doc, pathfinder_fn=self.compute_next_waypoint
        )
        self.blackboard = {}
        self.active_bt = bt_doc
        self._active_mode = "behavior_tree"
        self.last_error = None
        if preview_code is not None:
            self.active_code = preview_code
        self._bound_fn = self.active_fn

    def load_script_fn(
        self, fn: Callable[..., Any], code: str, apis: List[str]
    ) -> None:
        self.active_fn = fn
        self._bound_fn = fn
        self.active_code = code
        self.active_apis = apis
        self._active_mode = "script"
        self.policy_engine.load_legacy_script(fn)
        self.last_error = None

    def emergency_stop(self, reason: str = "Operator E-STOP triggered") -> None:
        self.safety_kernel.trigger_estop(reason)
        self.intent_speed = 0.0
        self.intent_turn_deg = 0.0
        self.linear_vel_mps = 0.0
        self.wheel_left = 0.0
        self.wheel_right = 0.0
        self.led_color = "red"
        if self.state == "RUNNING":
            self.state = "STOPPED"
        self.add_log("WARN", f"E-STOP ACTIVE: {reason}")

    def clear_emergency_stop(self, operator_confirm: bool = False) -> bool:
        ok = self.safety_kernel.clear_estop(operator_confirm=operator_confirm)
        if ok:
            self.led_color = "cyan"
            self.last_error = None
            if self.state == "STOPPED":
                self.state = "IDLE"
            self.add_log("SYS", "E-STOP latch cleared by operator confirmation.")
        else:
            self.add_log("WARN", "E-STOP clear rejected: operator_confirm=True required.")
        return ok

    # ------------------------------------------------------------------
    # Map & Obstacle Management
    # ------------------------------------------------------------------

    def _invalidate_path_cache(self) -> None:
        self._obstacles_version += 1
        self._cached_path_goal = None
        self._cached_waypoints = []

    def _rebuild_pathfinder(self) -> None:
        self.pathfinder = GridPathfinder(
            self.room_width, self.room_height, self.obstacles, self.ROBOT_RADIUS
        )
        self._invalidate_path_cache()

    def apply_map_config(self, cfg: Dict[str, Any], log_msg: bool = True) -> None:
        """Apply a procedural or custom floorplan configuration dict."""
        self._custom_map_config = dict(cfg)
        self.state = "IDLE"
        self._apply_map(cfg.get("id", self.map_id), log_msg=log_msg, cfg_override=self._custom_map_config)

    def _apply_map(
        self,
        map_id: str,
        log_msg: bool = True,
        cfg_override: Optional[Dict[str, Any]] = None,
    ) -> None:
        cfg = cfg_override if cfg_override is not None else MAPS.get(map_id, MAPS["studio_lab"])
        self.map_id = str(cfg["id"])
        self.room_width = float(cfg["room_width"])
        self.room_height = float(cfg["room_height"])
        self.obstacles = [dict(o) for o in cfg["obstacles"]]
        self.charging_dock = dict(cfg["charging_dock"])
        self.restricted_zone = dict(cfg["restricted_zone"])

        self.robot_x = float(cfg["robot_start"]["x"])
        self.robot_y = float(cfg["robot_start"]["y"])
        self.robot_heading = float(cfg["robot_start"]["heading"])
        self.user_x = float(cfg["user_start"]["x"])
        self.user_y = float(cfg["user_start"]["y"])

        self.battery = float(cfg.get("starting_battery", 100.0))
        self.bin_capacity = 0.0
        self.collected_count = 0
        self.tick_count = 0
        self.intent_speed = 0.0
        self.intent_turn_deg = 0.0
        self.linear_vel_mps = 0.0
        self.wheel_left = 0.0
        self.wheel_right = 0.0
        self.last_error = None
        self.led_color = "cyan"
        self.led_overridden = False
        self.speech_bubble = None
        self.speech_ttl = 0
        self.planned_path = []
        self.last_trace = []
        self.last_bt_trace = {}
        self.blackboard = {}
        self.trail.clear()

        self.trash_items = []
        self._trash_seq = 1
        for x, y, kind in cfg["trash"]:
            self.trash_items.append(TrashItem(id=f"T-{self._trash_seq}", x=x, y=y, kind=kind))
            self._trash_seq += 1

        self._rebuild_pathfinder()
        self._update_sensors()
        if log_msg:
            self.add_log("ENV", f"Loaded floorplan: {cfg['name']}.")

    def switch_map(self, map_id: str) -> None:
        if map_id not in MAPS:
            return
        self._custom_map_config = None
        self.state = "IDLE"
        self._apply_map(map_id, log_msg=True)

    def add_obstacle(self, x: float, y: float, width: float = 0.8, height: float = 0.8) -> Optional[Dict[str, Any]]:
        ox = round(max(0.2, min(self.room_width - width - 0.2, float(x) - width / 2)), 2)
        oy = round(max(0.2, min(self.room_height - height - 0.2, float(y) - height / 2)), 2)
        if (
            ox - self.ROBOT_RADIUS <= self.robot_x <= ox + width + self.ROBOT_RADIUS
            and oy - self.ROBOT_RADIUS <= self.robot_y <= oy + height + self.ROBOT_RADIUS
        ):
            self.add_log("WARN", "Cannot place obstacle directly on top of the robot.")
            return None

        obs = {
            "id": f"custom_obs_{self._custom_obs_seq}",
            "label": f"Block {self._custom_obs_seq}",
            "x": ox,
            "y": oy,
            "width": width,
            "height": height,
            "custom": True,
        }
        self._custom_obs_seq += 1
        self.obstacles.append(obs)
        self._rebuild_pathfinder()
        self._update_sensors()
        self.add_log("ENV", f"Placed custom obstacle '{obs['label']}' at ({ox:.1f}m, {oy:.1f}m).")
        return obs

    def remove_obstacle_at(self, x: float, y: float) -> bool:
        for i in range(len(self.obstacles) - 1, -1, -1):
            o = self.obstacles[i]
            if o["x"] <= x <= o["x"] + o["width"] and o["y"] <= y <= o["y"] + o["height"]:
                removed = self.obstacles.pop(i)
                self._rebuild_pathfinder()
                self._update_sensors()
                self.add_log("ENV", f"Removed obstacle '{removed['label']}'.")
                return True
        return False

    def clear_custom_obstacles(self) -> None:
        before = len(self.obstacles)
        self.obstacles = [o for o in self.obstacles if not o.get("custom")]
        if len(self.obstacles) != before:
            self._rebuild_pathfinder()
            self._update_sensors()
            self.add_log("ENV", "Cleared all custom obstacles.")

    # ------------------------------------------------------------------
    # Logging & Entity Helpers
    # ------------------------------------------------------------------

    def add_log(self, level: str, message: str) -> None:
        self.logs.append(
            {
                "id": self._log_seq,
                "ts": time.strftime("%H:%M:%S"),
                "tick": self.tick_count,
                "level": level.upper(),
                "message": message,
            }
        )
        self._log_seq += 1

    def record_trace(self, call: str) -> None:
        if len(self._tick_trace) < 16:
            self._tick_trace.append(call)

    def set_speech(self, text: str) -> None:
        self.speech_bubble = text
        self.speech_ttl = 30

    def _is_point_free(self, x: float, y: float, margin: float = 0.35) -> bool:
        if x < margin or x > self.room_width - margin or y < margin or y > self.room_height - margin:
            return False
        for obs in self.obstacles:
            if (
                obs["x"] - margin <= x <= obs["x"] + obs["width"] + margin
                and obs["y"] - margin <= y <= obs["y"] + obs["height"] + margin
            ):
                return False
        return True

    def add_trash(self, x: Optional[float] = None, y: Optional[float] = None) -> Optional[TrashItem]:
        if x is not None and y is not None:
            cx = max(0.35, min(self.room_width - 0.35, float(x)))
            cy = max(0.35, min(self.room_height - 0.35, float(y)))
            if not self._is_point_free(cx, cy, margin=0.2):
                self.add_log("WARN", f"Cannot drop trash inside obstacle at ({cx:.1f}, {cy:.1f}).")
                return None
            item = TrashItem(
                id=f"T-{self._trash_seq}",
                x=round(cx, 2),
                y=round(cy, 2),
                kind=random.choice(["paper", "can", "cup", "wrapper"]),
            )
            self._trash_seq += 1
            self.trash_items.append(item)
            self.add_log("ENV", f"Dropped trash {item.id} ({item.kind}) at ({item.x:.1f}m, {item.y:.1f}m).")
            return item

        for _ in range(45):
            rx = round(random.uniform(0.6, self.room_width - 0.6), 2)
            ry = round(random.uniform(0.6, self.room_height - 0.6), 2)
            if self._is_point_free(rx, ry, margin=0.4) and math.hypot(rx - self.robot_x, ry - self.robot_y) > 0.9:
                item = TrashItem(
                    id=f"T-{self._trash_seq}",
                    x=rx,
                    y=ry,
                    kind=random.choice(["paper", "can", "cup", "wrapper"]),
                )
                self._trash_seq += 1
                self.trash_items.append(item)
                self.add_log("ENV", f"Spawned trash {item.id} ({item.kind}) at ({item.x:.1f}m, {item.y:.1f}m).")
                return item
        return None

    def move_user(self, x: float, y: float) -> None:
        self.user_x = round(max(0.3, min(self.room_width - 0.3, float(x))), 3)
        self.user_y = round(max(0.3, min(self.room_height - 0.3, float(y))), 3)

    def move_robot(self, x: float, y: float) -> None:
        nx = max(self.ROBOT_RADIUS, min(self.room_width - self.ROBOT_RADIUS, float(x)))
        ny = max(self.ROBOT_RADIUS, min(self.room_height - self.ROBOT_RADIUS, float(y)))
        nx, ny, _ = self._resolve_collisions(nx, ny)
        self.robot_x = round(nx, 3)
        self.robot_y = round(ny, 3)
        self.trail.clear()
        self.planned_path = []
        self._invalidate_path_cache()
        self._update_sensors()

    def empty_bin(self) -> None:
        self.bin_capacity = 0.0
        self.add_log("SYS", "Dustbin emptied (capacity 0%).")

    def recharge_battery(self) -> None:
        self.battery = 100.0
        self.add_log("SYS", "Battery recharged to 100%.")

    def drain_battery_test(self) -> None:
        self.battery = 18.0
        self._full_charge_logged = False
        self.add_log("ENV", "Battery test trigger: set battery to 18% (low battery).")

    def reset_room(self, keep_code: bool = True) -> None:
        self.safety_kernel.clear_estop(operator_confirm=True)
        self._apply_map(self.map_id, log_msg=False)
        self.state = "IDLE" if keep_code else "STOPPED"
        self.add_log("SYS", f"Room & robot pose reset ({MAPS[self.map_id]['name']}).")

    # ------------------------------------------------------------------
    # Manual Teleop Drive (Filtered by Layer 0 SafetyKernel)
    # ------------------------------------------------------------------

    def manual_drive(self, throttle: float, steer_deg: float) -> None:
        """Direct keyboard/D-pad teleop step routed through Layer 0 SafetyKernel."""
        if self.auto_heartbeat and not self.safety_kernel.estop_active:
            self.safety_kernel.heartbeat()

        sensor_frame = self.get_sensor_frame()
        raw_cmd = ActuatorCommand(
            linear_speed_norm=float(throttle),
            turn_deg=float(steer_deg),
            source="teleop",
            timestamp_ns=time.monotonic_ns(),
        )
        decision = self.safety_kernel.filter_command(raw_cmd, sensor_frame)
        safe_cmd = decision.safe_command

        dt = 1.0 / self.BASE_HZ
        self.tick_count += 1
        self._tick_trace = [
            f"teleop(throttle={safe_cmd.linear_speed_norm:+.2f}, steer={safe_cmd.turn_deg:+.1f}°)"
        ]
        self.last_trace = list(self._tick_trace)

        if not decision.allowed:
            self.linear_vel_mps = 0.0
            self.wheel_left = 0.0
            self.wheel_right = 0.0
            self.led_color = "red"
            self._update_sensors()
            return

        self.robot_heading = (self.robot_heading + safe_cmd.turn_deg) % 360.0
        spd = safe_cmd.linear_speed_norm
        if abs(spd) > 1e-3:
            rad = math.radians(self.robot_heading)
            nx = self.robot_x + math.cos(rad) * spd * self.MAX_LINEAR_SPEED * dt
            ny = self.robot_y + math.sin(rad) * spd * self.MAX_LINEAR_SPEED * dt
            nx, ny, _ = self._resolve_collisions(nx, ny)
            self.robot_x = nx
            self.robot_y = ny
            self.linear_vel_mps = round(spd * self.MAX_LINEAR_SPEED, 2)
        else:
            self.linear_vel_mps = 0.0

        turn_norm = max(-1.0, min(1.0, safe_cmd.turn_deg / 25.0))
        self.wheel_left = round(max(-1.0, min(1.0, spd + turn_norm * 0.5)), 2)
        self.wheel_right = round(max(-1.0, min(1.0, spd - turn_norm * 0.5)), 2)
        self.trail.append((round(self.robot_x, 3), round(self.robot_y, 3)))
        self._update_dock_charging()
        self._update_sensors()
        self.last_interventions = [
            {"code": i.code, "detail": i.detail, "timestamp_ns": i.timestamp_ns}
            for i in decision.interventions
        ]
        if self.telemetry_recorder is not None:
            if self.telemetry_recorder.active_episode_id is None:
                self.telemetry_recorder.start_episode(
                    robot_id=self.manifest.robot_id,
                    skill_id="teleop",
                    prompt="manual_teleop",
                    map_id=self.map_id,
                )
            self.telemetry_recorder.record_tick(
                sensor_frame=sensor_frame,
                bt_trace={"policy_name": "teleop", "active_node_ids": ["teleop"], "node_statuses": {"teleop": "RUNNING"}},
                raw_cmd=raw_cmd,
                safe_decision=decision,
                human_override=True,
            )

    # ------------------------------------------------------------------
    # HAL Helper Queries & Cached Pathfinding (BUG-07)
    # ------------------------------------------------------------------

    def compute_next_waypoint(self, goal_x: float, goal_y: float) -> Tuple[float, float]:
        self._nav_called_this_tick = True
        if self.pathfinder is None:
            self._rebuild_pathfinder()
        assert self.pathfinder is not None

        gx, gy = float(goal_x), float(goal_y)
        use_cache = (
            self._cached_path_obs_ver == self._obstacles_version
            and self._cached_path_goal is not None
            and math.hypot(gx - self._cached_path_goal[0], gy - self._cached_path_goal[1]) <= 0.20
            and len(self._cached_waypoints) > 0
        )

        if use_cache:
            waypoints = self._cached_waypoints
            while len(waypoints) > 1 and math.hypot(waypoints[0][0] - self.robot_x, waypoints[0][1] - self.robot_y) <= 0.24:
                waypoints.pop(0)
            # Invalidate if robot drifted far from cached next waypoint or path blocked
            if math.hypot(waypoints[0][0] - self.robot_x, waypoints[0][1] - self.robot_y) > 2.2 and not self.pathfinder._line_of_sight((self.robot_x, self.robot_y), waypoints[0]):
                use_cache = False

        if not use_cache:
            waypoints = self.pathfinder.find_path(self.robot_x, self.robot_y, gx, gy)
            self._cached_path_goal = (gx, gy)
            self._cached_path_obs_ver = self._obstacles_version
            self._cached_waypoints = list(waypoints)

        self.planned_path = [(round(self.robot_x, 3), round(self.robot_y, 3))] + waypoints
        for wx, wy in waypoints:
            if math.hypot(wx - self.robot_x, wy - self.robot_y) > 0.24:
                return wx, wy
        return waypoints[-1] if waypoints else (gx, gy)

    def try_collect_nearest_trash(self) -> bool:
        if self.safety_kernel.estop_active or self.bin_capacity >= 100.0:
            return False
        nearest = None
        nearest_dist = float("inf")
        for item in self.trash_items:
            d = math.hypot(item.x - self.robot_x, item.y - self.robot_y)
            if d < nearest_dist:
                nearest_dist = d
                nearest = item
        if nearest is not None and nearest_dist <= self.PICKUP_RADIUS:
            self.trash_items.remove(nearest)
            self.collected_count += 1
            self.bin_capacity = min(100.0, self.bin_capacity + self.BIN_ITEM_WEIGHT)
            self.last_collect_tick = self.tick_count
            return True
        return False

    def get_user_reading(self) -> Dict[str, float]:
        dx = self.user_x - self.robot_x
        dy = self.user_y - self.robot_y
        dist = math.hypot(dx, dy)
        world_deg = math.degrees(math.atan2(dy, dx))
        rel_angle = (world_deg - self.robot_heading + 180.0) % 360.0 - 180.0
        return {
            "x": round(self.user_x, 3),
            "y": round(self.user_y, 3),
            "distance": round(dist, 3),
            "angle": round(rel_angle, 2),
        }

    def get_all_trash_readings(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for item in self.trash_items:
            dx = item.x - self.robot_x
            dy = item.y - self.robot_y
            dist = math.hypot(dx, dy)
            world_deg = math.degrees(math.atan2(dy, dx))
            rel_angle = (world_deg - self.robot_heading + 180.0) % 360.0 - 180.0
            out.append(
                {
                    "id": item.id,
                    "x": item.x,
                    "y": item.y,
                    "kind": item.kind,
                    "distance": round(dist, 3),
                    "angle": round(rel_angle, 2),
                }
            )
        out.sort(key=lambda t: t["distance"])
        return out

    def get_nearest_trash_reading(self) -> Optional[Dict[str, Any]]:
        all_trash = self.get_all_trash_readings()
        return all_trash[0] if all_trash else None

    def get_charging_dock_reading(self) -> Dict[str, Any]:
        dx = self.charging_dock["x"] - self.robot_x
        dy = self.charging_dock["y"] - self.robot_y
        dist = math.hypot(dx, dy)
        world_deg = math.degrees(math.atan2(dy, dx))
        rel_angle = (world_deg - self.robot_heading + 180.0) % 360.0 - 180.0
        return {
            "x": self.charging_dock["x"],
            "y": self.charging_dock["y"],
            "distance": round(dist, 3),
            "angle": round(rel_angle, 2),
            "is_docked": dist <= (self.charging_dock["radius"] + 0.14),
        }

    def is_user_in_restricted_zone(self) -> bool:
        rz = self.restricted_zone
        return (
            rz["x"] <= self.user_x <= rz["x"] + rz["width"]
            and rz["y"] <= self.user_y <= rz["y"] + rz["height"]
        )

    def get_sensor_frame(self) -> Dict[str, Any]:
        return {
            "tick": self.tick_count,
            "elapsed": round(self.tick_count / self.BASE_HZ, 2),
            "distance_front": round(self.distance_front, 3),
            "distance_left": round(self.distance_left, 3),
            "distance_right": round(self.distance_right, 3),
            "distance_rear": round(self.distance_rear, 3),
            "lidar_scan": [
                {"angle": r["offset"], "distance": r["distance"]} for r in self.sensor_rays
            ],
            "nearest_user": self.get_user_reading(),
            "nearest_trash": self.get_nearest_trash_reading(),
            "all_trash": self.get_all_trash_readings(),
            "charging_dock": self.get_charging_dock_reading(),
            "battery": round(self.battery, 2),
            "bin_capacity": round(self.bin_capacity, 1),
            "position": {
                "x": round(self.robot_x, 3),
                "y": round(self.robot_y, 3),
                "heading": round(self.robot_heading, 2),
            },
            "room_bounds": {"width": self.room_width, "height": self.room_height},
            "restricted_zone": dict(self.restricted_zone),
            "user_in_restricted": self.is_user_in_restricted_zone(),
        }

    # ------------------------------------------------------------------
    # Raycasting & Collision Physics
    # ------------------------------------------------------------------

    def _raycast_aabb(
        self, ox: float, oy: float, dx: float, dy: float, minx: float, miny: float, maxx: float, maxy: float
    ) -> Optional[float]:
        tmin = 0.0
        tmax = self.MAX_SENSOR_RANGE

        for origin, direction, bmin, bmax in (
            (ox, dx, minx, maxx),
            (oy, dy, miny, maxy),
        ):
            if abs(direction) < 1e-9:
                if origin < bmin or origin > bmax:
                    return None
            else:
                inv = 1.0 / direction
                t1 = (bmin - origin) * inv
                t2 = (bmax - origin) * inv
                if t1 > t2:
                    t1, t2 = t2, t1
                tmin = max(tmin, t1)
                tmax = min(tmax, t2)
                if tmin > tmax:
                    return None
        return tmin if tmin >= 0.0 else None

    def _cast_ray(self, angle_deg: float) -> Tuple[float, float, float]:
        rad = math.radians(angle_deg)
        dx = math.cos(rad)
        dy = math.sin(rad)
        best_t = self.MAX_SENSOR_RANGE

        if dx > 1e-9:
            best_t = min(best_t, (self.room_width - self.robot_x) / dx)
        elif dx < -1e-9:
            best_t = min(best_t, (0.0 - self.robot_x) / dx)

        if dy > 1e-9:
            best_t = min(best_t, (self.room_height - self.robot_y) / dy)
        elif dy < -1e-9:
            best_t = min(best_t, (0.0 - self.robot_y) / dy)

        for obs in self.obstacles:
            t = self._raycast_aabb(
                self.robot_x,
                self.robot_y,
                dx,
                dy,
                obs["x"],
                obs["y"],
                obs["x"] + obs["width"],
                obs["y"] + obs["height"],
            )
            if t is not None and t < best_t:
                best_t = t

        best_t = max(0.0, min(self.MAX_SENSOR_RANGE, best_t))
        hit_x = self.robot_x + dx * best_t
        hit_y = self.robot_y + dy * best_t
        clearance = max(0.0, best_t - self.ROBOT_RADIUS)
        return clearance, hit_x, hit_y

    def _update_sensors(self) -> None:
        rays: List[Dict[str, float]] = []
        for idx in range(37):
            off = -135.0 + idx * 7.5
            dist, hx, hy = self._cast_ray(self.robot_heading + off)
            rays.append(
                {
                    "offset": off,
                    "distance": round(dist, 3),
                    "hx": round(hx, 3),
                    "hy": round(hy, 3),
                }
            )
            if off == -45.0:
                self.distance_left = dist
            elif off == 0.0:
                self.distance_front = dist
            elif off == 45.0:
                self.distance_right = dist

        rear_dist, _, _ = self._cast_ray(self.robot_heading + 180.0)
        self.distance_rear = rear_dist
        self.sensor_rays = rays
        # Fix BUG-07: keep is_docked synchronized immediately after move_robot/reset
        self.is_docked = self.get_charging_dock_reading()["is_docked"]

    def _resolve_collisions(self, nx: float, ny: float) -> Tuple[float, float, bool]:
        collided = False
        r = self.ROBOT_RADIUS

        if nx < r:
            nx = r
            collided = True
        elif nx > self.room_width - r:
            nx = self.room_width - r
            collided = True

        if ny < r:
            ny = r
            collided = True
        elif ny > self.room_height - r:
            ny = self.room_height - r
            collided = True

        for obs in self.obstacles:
            closest_x = max(obs["x"], min(nx, obs["x"] + obs["width"]))
            closest_y = max(obs["y"], min(ny, obs["y"] + obs["height"]))
            dx = nx - closest_x
            dy = ny - closest_y
            dist_sq = dx * dx + dy * dy
            if dist_sq < r * r:
                collided = True
                dist = math.sqrt(dist_sq)
                if dist > 1e-6:
                    overlap = r - dist
                    nx += (dx / dist) * overlap
                    ny += (dy / dist) * overlap
                else:
                    left_pen = abs(nx - obs["x"])
                    right_pen = abs(obs["x"] + obs["width"] - nx)
                    top_pen = abs(ny - obs["y"])
                    bot_pen = abs(obs["y"] + obs["height"] - ny)
                    m = min(left_pen, right_pen, top_pen, bot_pen)
                    if m == left_pen:
                        nx = obs["x"] - r
                    elif m == right_pen:
                        nx = obs["x"] + obs["width"] + r
                    elif m == top_pen:
                        ny = obs["y"] - r
                    else:
                        ny = obs["y"] + obs["height"] + r

        return nx, ny, collided

    def _update_dock_charging(self) -> None:
        dock = self.get_charging_dock_reading()
        self.is_docked = dock["is_docked"]
        if self.is_docked and self.battery < 100.0:
            self.battery = min(100.0, self.battery + 1.1)
            if self.battery >= 100.0 and not self._full_charge_logged:
                self._full_charge_logged = True
                self.add_log("SYS", "Charging dock: battery replenished to 100%.")
        elif not self.is_docked:
            self._full_charge_logged = False

    # ------------------------------------------------------------------
    # Tick Step (System 1 -> Layer 0 SafetyKernel -> Physics)
    # ------------------------------------------------------------------

    def step(self) -> None:
        """Advance simulation by one control tick through Layer 0 SafetyKernel."""
        if self.state != "RUNNING":
            return

        if self.safety_kernel.estop_active:
            self.intent_speed = 0.0
            self.intent_turn_deg = 0.0
            self.linear_vel_mps = 0.0
            self.wheel_left = 0.0
            self.wheel_right = 0.0
            self.led_color = "red"
            self.state = "STOPPED"
            return

        if self.battery <= 0.0 and not self.is_docked:
            self.battery = 0.0
            self.linear_vel_mps = 0.0
            self.wheel_left = 0.0
            self.wheel_right = 0.0
            self.state = "STOPPED"
            self.add_log("WARN", "Battery depleted (0%). Robot stopped. Recharge or reset to resume.")
            return

        # Detect direct assignment `sim.active_fn = fn` used by legacy callers/tests
        if self.active_fn is not None and self.active_fn is not self._bound_fn:
            self._active_mode = "script"
            self._bound_fn = self.active_fn
            self.policy_engine.load_legacy_script(self.active_fn)

        if self._active_mode == "behavior_tree" and self.active_bt is None:
            self.state = "IDLE"
            return
        if self._active_mode == "script" and self.active_fn is None:
            self.state = "IDLE"
            return

        t0 = time.perf_counter()
        dt = 1.0 / self.BASE_HZ
        self.tick_count += 1
        self.intent_speed = 0.0
        self.intent_turn_deg = 0.0
        self._nav_called_this_tick = False
        self._tick_trace = []
        self.led_overridden = False

        if self.speech_ttl > 0:
            self.speech_ttl -= 1
            if self.speech_ttl == 0:
                self.speech_bubble = None

        if self.auto_heartbeat:
            self.safety_kernel.heartbeat()

        sensor_frame = self.get_sensor_frame()
        raw_cmd = ActuatorCommand(source="policy", timestamp_ns=time.monotonic_ns())

        try:
            if self._active_mode == "behavior_tree" and self.active_bt is not None:
                tick_res = self.policy_engine.step(sensor_frame, self.blackboard)
                raw_cmd = tick_res.command
                self.last_bt_trace = self.policy_engine.get_active_trace()
                if raw_cmd.collect_item:
                    self.try_collect_nearest_trash()
                if raw_cmd.speech:
                    self.set_speech(raw_cmd.speech)
                for msg in self.blackboard.pop("_bt_logs", []):
                    self.add_log("BT", str(msg))
                if tick_res.active_node_ids:
                    self._tick_trace.append(f"bt:{tick_res.active_node_ids[0]}")
            else:
                assert self.active_fn is not None
                execute_sandboxed_step(self.active_fn, self.robot_hal, self.sensors_hal)
                raw_cmd = self.robot_hal.flush_command()
                if raw_cmd.speech:
                    self.set_speech(raw_cmd.speech)
                self.last_bt_trace = {
                    "policy_name": "legacy_script",
                    "active_node_ids": ["run_step"],
                    "node_statuses": {"run_step": "RUNNING"},
                    "latency_ms": 0.0,
                }
        except SandboxTimeoutError as exc:
            self.last_error = str(exc)
            self.state = "ERROR"
            self.add_log("ERROR", self.last_error)
            return
        except Exception as exc:
            self.last_error = f"Runtime Error: {type(exc).__name__}: {exc}"
            self.state = "ERROR"
            self.add_log("ERROR", self.last_error)
            return

        # Layer 0 SafetyKernel supervision (non-bypassable)
        decision: SafetyDecision = self.safety_kernel.filter_command(raw_cmd, sensor_frame)

        # Handle critical battery dock override target safely
        if decision.override_target is not None and not self.safety_kernel.estop_active:
            wx, wy = self.compute_next_waypoint(*decision.override_target)
            dx = wx - self.robot_x
            dy = wy - self.robot_y
            dist = math.hypot(dx, dy)
            if dist >= 0.08:
                target_angle = math.degrees(math.atan2(dy, dx)) % 360.0
                diff = (target_angle - self.robot_heading + 180.0) % 360.0 - 180.0
                steer = max(-26.0, min(26.0, diff))
                align = max(0.22, 1.0 - abs(diff) / 135.0)
                override_cmd = ActuatorCommand(
                    linear_speed_norm=0.85 * align,
                    turn_deg=steer,
                    led_color="blue",
                    source="safety_override",
                    timestamp_ns=time.monotonic_ns(),
                )
                decision = self.safety_kernel.filter_command(override_cmd, sensor_frame)

        safe_cmd = decision.safe_command
        self.intent_speed = safe_cmd.linear_speed_norm
        self.intent_turn_deg = safe_cmd.turn_deg
        self.last_interventions = [
            {"code": i.code, "detail": i.detail, "timestamp_ns": i.timestamp_ns}
            for i in decision.interventions
        ]
        if self.telemetry_recorder is not None:
            if self.telemetry_recorder.active_episode_id is None:
                skill_name = (self.active_bt or {}).get("id") or "custom_script"
                self.telemetry_recorder.start_episode(
                    robot_id=self.manifest.robot_id,
                    skill_id=str(skill_name),
                    prompt=str((self.active_bt or {}).get("description", "")),
                    map_id=self.map_id,
                )
            self.telemetry_recorder.record_tick(
                sensor_frame=sensor_frame,
                bt_trace=self.last_bt_trace,
                raw_cmd=raw_cmd,
                safe_decision=decision,
                human_override=False,
            )

        if safe_cmd.led_color:
            self.led_color = safe_cmd.led_color
            self.led_overridden = True

        if decision.interventions:
            for item in decision.interventions:
                if item.code in ("NAN_REJECTED", "WATCHDOG_ESTOP", "ESTOP_LATCHED"):
                    self.last_error = item.detail
                    self.add_log("WARN", f"SafetyKernel [{item.code}]: {item.detail}")
                elif item.code == "BATTERY_DOCK_OVERRIDE" and self.tick_count % 20 == 1:
                    self.add_log("WARN", f"SafetyKernel [{item.code}]: {item.detail}")
                elif self.tick_count % 25 == 1:
                    self.add_log("WARN", f"SafetyKernel [{item.code}]: {item.detail}")

        if self.safety_kernel.estop_active:
            self.intent_speed = 0.0
            self.intent_turn_deg = 0.0
            self.linear_vel_mps = 0.0
            self.wheel_left = 0.0
            self.wheel_right = 0.0
            self.led_color = "red"
            self.state = "STOPPED"
            return

        if not self._nav_called_this_tick:
            self.planned_path = []

        if not self.led_overridden:
            if self.is_docked and self.battery < 99.5:
                self.led_color = "blue"
            elif abs(self.intent_speed) > 0.05:
                self.led_color = "green"
            else:
                self.led_color = "cyan"

        # Apply safe turn & translation
        if abs(self.intent_turn_deg) > 1e-4:
            self.robot_heading = (self.robot_heading + self.intent_turn_deg) % 360.0

        if abs(self.intent_speed) > 1e-4:
            rad = math.radians(self.robot_heading)
            step_dist = self.intent_speed * self.MAX_LINEAR_SPEED * dt
            nx = self.robot_x + math.cos(rad) * step_dist
            ny = self.robot_y + math.sin(rad) * step_dist
            nx, ny, collided = self._resolve_collisions(nx, ny)
            self.robot_x = nx
            self.robot_y = ny
            self.linear_vel_mps = round(self.intent_speed * self.MAX_LINEAR_SPEED, 2)
            if collided and self.tick_count % 18 == 0:
                self.add_log("WARN", "Obstacle/wall contact detected — sliding along boundary.")
            if not self.is_docked:
                self.battery = max(0.0, self.battery - 0.028 * abs(self.intent_speed))
        else:
            self.linear_vel_mps = 0.0
            if not self.is_docked:
                self.battery = max(0.0, self.battery - 0.004)

        turn_norm = max(-1.0, min(1.0, self.intent_turn_deg / 25.0))
        self.wheel_left = round(max(-1.0, min(1.0, self.intent_speed + turn_norm * 0.45)), 2)
        self.wheel_right = round(max(-1.0, min(1.0, self.intent_speed - turn_norm * 0.45)), 2)

        if self.tick_count % 2 == 0:
            self.trail.append((round(self.robot_x, 3), round(self.robot_y, 3)))

        self._update_dock_charging()
        self._update_sensors()
        self.last_trace = list(self._tick_trace)
        self.last_step_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        # Publish periodic event bus telemetry when listeners exist
        if self.event_bus._subscribers:
            self.event_bus.publish_sync(
                TOPIC_CONTROL_CMD_RAW,
                {
                    "linear_speed_norm": raw_cmd.linear_speed_norm,
                    "turn_deg": raw_cmd.turn_deg,
                    "source": raw_cmd.source,
                },
                source="policy",
            )
            self.event_bus.publish_sync(
                TOPIC_CONTROL_CMD_SAFE,
                {
                    "linear_speed_norm": safe_cmd.linear_speed_norm,
                    "turn_deg": safe_cmd.turn_deg,
                    "source": safe_cmd.source,
                },
                source="safety_kernel",
            )
            if self.tick_count % 2 == 0:
                self.event_bus.publish_sync(
                    TOPIC_SENSORS_STATE,
                    {
                        "tick": self.tick_count,
                        "position": sensor_frame["position"],
                        "distance_front": sensor_frame["distance_front"],
                        "battery": sensor_frame["battery"],
                    },
                    source="driver",
                )

    def get_snapshot(self) -> Dict[str, Any]:
        """Serialize complete telemetry snapshot for WebSocket broadcast."""
        user = self.get_user_reading()
        trash = self.get_nearest_trash_reading()
        dock = self.get_charging_dock_reading()
        return {
            "type": "telemetry",
            "map_id": self.map_id,
            "state": self.state,
            "sim_speed": self.sim_speed,
            "tick": self.tick_count,
            "elapsed": round(self.tick_count / self.BASE_HZ, 1),
            "step_ms": self.last_step_ms,
            "last_error": self.last_error,
            "safety_status": self.safety_kernel.get_status(),
            "bt_trace": self.last_bt_trace,
            "active_mode": self._active_mode,
            "manifest": self.manifest.to_dict(),
            "room": {
                "width": self.room_width,
                "height": self.room_height,
                "obstacles": self.obstacles,
                "charging_dock": self.charging_dock,
                "restricted_zone": self.restricted_zone,
            },
            "robot": {
                "x": round(self.robot_x, 3),
                "y": round(self.robot_y, 3),
                "heading": round(self.robot_heading, 2),
                "radius": self.ROBOT_RADIUS,
                "speed": round(self.intent_speed, 2),
                "vel_mps": self.linear_vel_mps,
                "wheel_left": self.wheel_left,
                "wheel_right": self.wheel_right,
                "battery": round(self.battery, 1),
                "is_docked": self.is_docked,
                "bin_capacity": round(self.bin_capacity, 1),
                "collected_count": self.collected_count,
                "led_color": self.led_color,
                "speech": self.speech_bubble,
                "just_collected": (self.tick_count - self.last_collect_tick) <= 6,
                "trail": list(self.trail),
                "planned_path": self.planned_path,
            },
            "sensors": {
                "distance_front": round(self.distance_front, 2),
                "distance_left": round(self.distance_left, 2),
                "distance_right": round(self.distance_right, 2),
                "distance_rear": round(self.distance_rear, 2),
                "nearest_user": user,
                "nearest_trash": trash,
                "charging_dock": dock,
                "user_in_restricted": self.is_user_in_restricted_zone(),
                "rays": self.sensor_rays,
            },
            "entities": {
                "user": {"x": round(self.user_x, 3), "y": round(self.user_y, 3)},
                "trash": [{"id": t.id, "x": t.x, "y": t.y, "kind": t.kind} for t in self.trash_items],
            },
            "trace": self.last_trace,
            "logs": list(self.logs)[-60:],
        }
