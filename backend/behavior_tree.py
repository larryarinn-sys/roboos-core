"""
RoboOS Behavior Tree Schema, Validator, and 20-50 Hz Tick Engine
=================================================================
Implements Section 4.2 Behavior Tree JSON Schema (v2.0) with Pydantic
validation and a deterministic, zero-network tick executor.
"""

from __future__ import annotations

import math
import random
import time
from typing import Any, Callable, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .safety_kernel import ActuatorCommand

BT_STATUS_SUCCESS = "SUCCESS"
BT_STATUS_FAILURE = "FAILURE"
BT_STATUS_RUNNING = "RUNNING"

BTNodeType = Literal[
    "Selector",
    "Sequence",
    "Parallel",
    "Inverter",
    "Cooldown",
    "Condition",
    "Action",
    "VLAPolicy",
    "ScriptHook",
]

BTConditionType = Literal[
    "battery_below",
    "is_docked",
    "bin_full",
    "trash_detected",
    "trash_within_pickup",
    "user_detected",
    "user_distance_gt",
    "user_distance_lt",
    "user_in_restricted_zone",
    "obstacle_front_lt",
    "at_waypoint",
    "blackboard_flag",
]

BTActionType = Literal[
    "navigate_to_target",
    "navigate_to_dock",
    "navigate_to_waypoint",
    "follow_user",
    "collect_item",
    "stop",
    "move_forward",
    "turn",
    "set_led",
    "say",
    "log",
    "patrol_perimeter",
    "patrol_polygon",
    "explore_avoid",
    "sentry_watch",
]


class BTNodeModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., min_length=1)
    type: BTNodeType
    name: Optional[str] = None
    condition: Optional[BTConditionType] = None
    action: Optional[BTActionType] = None
    params: Dict[str, Any] = Field(default_factory=dict)
    policy_id: Optional[str] = None
    script_ref: Optional[str] = None
    cooldown_s: Optional[float] = Field(default=None, ge=0.0)
    children: List["BTNodeModel"] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_node_fields(self) -> "BTNodeModel":
        if self.type == "Condition" and self.condition is None:
            raise ValueError(f"Condition node '{self.id}' must specify 'condition'.")
        if self.type == "Action" and self.action is None:
            raise ValueError(f"Action node '{self.id}' must specify 'action'.")
        if self.type == "VLAPolicy" and not self.policy_id:
            raise ValueError(f"VLAPolicy node '{self.id}' must specify 'policy_id'.")
        if self.type == "ScriptHook" and not self.script_ref:
            raise ValueError(f"ScriptHook node '{self.id}' must specify 'script_ref'.")
        if self.type == "Inverter" and len(self.children) != 1:
            raise ValueError(f"Inverter node '{self.id}' must have exactly 1 child.")
        if self.type == "Cooldown":
            if self.cooldown_s is None:
                raise ValueError(f"Cooldown node '{self.id}' must specify 'cooldown_s'.")
            if len(self.children) != 1:
                raise ValueError(f"Cooldown node '{self.id}' must have exactly 1 child.")
        return self


BTNodeModel.model_rebuild()


class BehaviorTreeDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["2.0"] = "2.0"
    id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    description: str = ""
    required_capabilities: List[str] = Field(default_factory=list)
    blackboard_defaults: Dict[str, Any] = Field(default_factory=dict)
    root: BTNodeModel


def validate_bt_doc(bt_doc: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Validate a Behavior Tree JSON dict against Section 4.2 schema."""
    try:
        doc = BehaviorTreeDocument.model_validate(bt_doc)
    except ValidationError as exc:
        errors = [
            f"{'.'.join(str(loc) for loc in err['loc'])}: {err['msg']}"
            for err in exc.errors()
        ]
        return False, errors

    # Verify node IDs are unique across the tree
    seen_ids: set[str] = set()

    def _walk(node: BTNodeModel) -> Optional[str]:
        if node.id in seen_ids:
            return f"Duplicate node id '{node.id}'"
        seen_ids.add(node.id)
        for ch in node.children:
            dup = _walk(ch)
            if dup:
                return dup
        return None

    dup_err = _walk(doc.root)
    if dup_err:
        return False, [dup_err]
    return True, []


class BehaviorTreeExecutor:
    """Deterministic zero-network Behavior Tree tick engine."""

    def __init__(self, bt_doc: Dict[str, Any]) -> None:
        self.document = BehaviorTreeDocument.model_validate(bt_doc)
        self._last_cooldown_ts: Dict[str, float] = {}
        self._last_say_ts: Dict[str, float] = {}

    def reset(self) -> None:
        self._last_cooldown_ts.clear()
        self._last_say_ts.clear()

    @staticmethod
    def _steer_toward(
        sensor_frame: Dict[str, Any],
        cmd: ActuatorCommand,
        tx: float,
        ty: float,
        speed: float,
        pathfinder_fn: Optional[Callable[[float, float], Tuple[float, float]]] = None,
        tolerance: float = 0.12,
    ) -> bool:
        pos = sensor_frame.get("position") or {}
        px = float(pos.get("x", 0.0))
        py = float(pos.get("y", 0.0))
        heading = float(pos.get("heading", 0.0))

        if math.hypot(float(tx) - px, float(ty) - py) <= tolerance:
            cmd.linear_speed_norm = 0.0
            return True

        wx, wy = float(tx), float(ty)
        if pathfinder_fn is not None:
            try:
                wx, wy = pathfinder_fn(wx, wy)
            except Exception:
                pass

        dx = wx - px
        dy = wy - py
        dist = math.hypot(dx, dy)
        if dist < 0.08:
            cmd.linear_speed_norm = 0.0
            return True

        target_angle = math.degrees(math.atan2(dy, dx)) % 360.0
        diff = (target_angle - heading + 180.0) % 360.0 - 180.0
        max_steer = 26.0
        steer = max(-max_steer, min(max_steer, diff))
        cmd.turn_deg += steer
        alignment = max(0.22, 1.0 - abs(diff) / 135.0)
        cmd.linear_speed_norm = max(0.0, min(1.0, float(speed))) * alignment
        return False

    def _eval_condition(
        self,
        condition: str,
        params: Dict[str, Any],
        sensor_frame: Dict[str, Any],
        blackboard: Dict[str, Any],
    ) -> bool:
        if condition == "battery_below":
            threshold = float(params.get("threshold", 20.0))
            return float(sensor_frame.get("battery", 100.0)) < threshold

        if condition == "is_docked":
            dock = sensor_frame.get("charging_dock") or {}
            return bool(dock.get("is_docked", False))

        if condition == "bin_full":
            threshold = float(params.get("threshold", 100.0))
            return float(sensor_frame.get("bin_capacity", 0.0)) >= threshold

        if condition == "trash_detected":
            trash = sensor_frame.get("nearest_trash")
            if not trash:
                return False
            max_d = float(params.get("max_distance", 999.0))
            return float(trash.get("distance", 999.0)) <= max_d

        if condition == "trash_within_pickup":
            trash = sensor_frame.get("nearest_trash")
            if not trash:
                return False
            radius = float(params.get("radius", 0.68))
            return float(trash.get("distance", 999.0)) <= radius

        if condition == "user_detected":
            return sensor_frame.get("nearest_user") is not None

        if condition == "user_distance_gt":
            user = sensor_frame.get("nearest_user")
            if not user:
                return False
            return float(user.get("distance", 0.0)) > float(params.get("distance", 1.5))

        if condition == "user_distance_lt":
            user = sensor_frame.get("nearest_user")
            if not user:
                return False
            return float(user.get("distance", 999.0)) < float(params.get("distance", 1.5))

        if condition == "user_in_restricted_zone":
            return bool(sensor_frame.get("user_in_restricted", False))

        if condition == "obstacle_front_lt":
            return float(sensor_frame.get("distance_front", 5.5)) < float(params.get("distance", 0.72))

        if condition == "at_waypoint":
            pos = sensor_frame.get("position") or {}
            px = float(pos.get("x", 0.0))
            py = float(pos.get("y", 0.0))
            wp = blackboard.get("current_waypoint")
            tx = float(params.get("x", wp[0] if wp else px))
            ty = float(params.get("y", wp[1] if wp else py))
            tol = float(params.get("tolerance", 0.55))
            return math.hypot(tx - px, ty - py) <= tol

        if condition == "blackboard_flag":
            key = str(params.get("key", ""))
            expected = params.get("expected", True)
            return blackboard.get(key) == expected

        return False

    def _exec_action(
        self,
        node: BTNodeModel,
        sensor_frame: Dict[str, Any],
        blackboard: Dict[str, Any],
        cmd: ActuatorCommand,
        pathfinder_fn: Optional[Callable[[float, float], Tuple[float, float]]],
        now_s: float,
    ) -> str:
        action = node.action
        params = node.params

        if action == "stop":
            cmd.linear_speed_norm = 0.0
            cmd.turn_deg = 0.0
            return BT_STATUS_SUCCESS

        if action == "move_forward":
            cmd.linear_speed_norm = max(-1.0, min(1.0, float(params.get("speed", 0.6))))
            return BT_STATUS_RUNNING

        if action == "turn":
            mode = params.get("direction")
            deg = float(params.get("degrees", 35.0))
            if mode == "auto_avoid":
                left = float(sensor_frame.get("distance_left", 5.5))
                right = float(sensor_frame.get("distance_right", 5.5))
                deg = -abs(deg) if left >= right else abs(deg)
            cmd.turn_deg += deg
            return BT_STATUS_SUCCESS

        if action == "set_led":
            cmd.led_color = str(params.get("color", "cyan")).lower()
            return BT_STATUS_SUCCESS

        if action == "say":
            every_s = float(params.get("every_s", 0.0))
            last = self._last_say_ts.get(node.id, -1e9)
            if every_s <= 0.0 or (now_s - last) >= every_s:
                cmd.speech = str(params.get("text", "")).strip()[:48]
                self._last_say_ts[node.id] = now_s
            return BT_STATUS_SUCCESS

        if action == "log":
            msg = str(params.get("message", "")).strip()
            if msg:
                blackboard.setdefault("_bt_logs", []).append(msg)
            return BT_STATUS_SUCCESS

        if action == "collect_item":
            trash = sensor_frame.get("nearest_trash")
            bin_pct = float(sensor_frame.get("bin_capacity", 0.0))
            if trash and bin_pct < 100.0 and float(trash.get("distance", 999.0)) <= 0.72:
                cmd.collect_item = True
                return BT_STATUS_SUCCESS
            return BT_STATUS_FAILURE

        if action == "navigate_to_dock":
            dock = sensor_frame.get("charging_dock") or {}
            if dock.get("is_docked", False):
                cmd.linear_speed_norm = 0.0
                return BT_STATUS_SUCCESS
            if "x" not in dock or "y" not in dock:
                return BT_STATUS_FAILURE
            speed = float(params.get("speed", 0.85))
            arrived = self._steer_toward(
                sensor_frame, cmd, dock["x"], dock["y"], speed, pathfinder_fn, tolerance=0.25
            )
            return BT_STATUS_SUCCESS if arrived else BT_STATUS_RUNNING

        if action == "navigate_to_target":
            target_kind = str(params.get("target", "nearest_trash"))
            speed = float(params.get("speed", 0.8))
            tx: Optional[float] = None
            ty: Optional[float] = None
            if target_kind == "nearest_trash":
                tr = sensor_frame.get("nearest_trash")
                if tr:
                    tx, ty = float(tr["x"]), float(tr["y"])
            elif target_kind == "user":
                usr = sensor_frame.get("nearest_user")
                if usr:
                    tx, ty = float(usr["x"]), float(usr["y"])
            elif target_kind == "dock":
                dock = sensor_frame.get("charging_dock") or {}
                if "x" in dock and "y" in dock:
                    tx, ty = float(dock["x"]), float(dock["y"])
            elif "x" in params and "y" in params:
                tx, ty = float(params["x"]), float(params["y"])

            if tx is None or ty is None:
                return BT_STATUS_FAILURE
            arrived = self._steer_toward(
                sensor_frame, cmd, tx, ty, speed, pathfinder_fn, tolerance=0.2
            )
            return BT_STATUS_SUCCESS if arrived else BT_STATUS_RUNNING

        if action == "navigate_to_waypoint":
            if "x" in params and "y" in params:
                tx, ty = float(params["x"]), float(params["y"])
            else:
                wps = blackboard.get("waypoints") or []
                if not wps:
                    return BT_STATUS_FAILURE
                idx = int(blackboard.get("waypoint_index", 0)) % len(wps)
                tx, ty = float(wps[idx][0]), float(wps[idx][1])
            speed = float(params.get("speed", 0.8))
            tol = float(params.get("tolerance", 0.55))
            arrived = self._steer_toward(
                sensor_frame, cmd, tx, ty, speed, pathfinder_fn, tolerance=tol
            )
            if arrived and "waypoints" in blackboard and blackboard["waypoints"]:
                blackboard["waypoint_index"] = (
                    int(blackboard.get("waypoint_index", 0)) + 1
                ) % len(blackboard["waypoints"])
                return BT_STATUS_SUCCESS
            return BT_STATUS_SUCCESS if arrived else BT_STATUS_RUNNING

        if action == "follow_user":
            user = sensor_frame.get("nearest_user")
            if not user:
                cmd.linear_speed_norm = 0.0
                return BT_STATUS_FAILURE
            target_dist = float(params.get("target_distance", 1.5))
            hyst = float(params.get("hysteresis", 0.15))
            speed = float(params.get("speed", 0.78))
            dist = float(user.get("distance", 0.0))
            if dist > target_dist + hyst:
                if params.get("led_move"):
                    cmd.led_color = str(params["led_move"])
                self._steer_toward(
                    sensor_frame, cmd, user["x"], user["y"], speed, pathfinder_fn, tolerance=0.2
                )
                return BT_STATUS_RUNNING
            if dist < max(0.45, target_dist - 0.25):
                cmd.linear_speed_norm = 0.0
                if params.get("led_close"):
                    cmd.led_color = str(params["led_close"])
                return BT_STATUS_RUNNING
            cmd.linear_speed_norm = 0.0
            if params.get("led_hold"):
                cmd.led_color = str(params["led_hold"])
            return BT_STATUS_SUCCESS

        if action == "patrol_perimeter":
            bounds = sensor_frame.get("room_bounds") or {"width": 10.0, "height": 7.0}
            w, h = float(bounds.get("width", 10.0)), float(bounds.get("height", 7.0))
            margin = float(params.get("margin", 0.9))
            waypoints = [
                (margin, margin),
                (max(margin + 0.5, w - margin), margin),
                (max(margin + 0.5, w - margin), max(margin + 0.5, h - margin)),
                (margin, max(margin + 0.5, h - margin)),
            ]
            idx = int(blackboard.get("_perimeter_idx", 0)) % len(waypoints)
            tx, ty = waypoints[idx]
            pos = sensor_frame.get("position") or {}
            if math.hypot(tx - float(pos.get("x", 0.0)), ty - float(pos.get("y", 0.0))) < 0.55:
                idx = (idx + 1) % len(waypoints)
                blackboard["_perimeter_idx"] = idx
                tx, ty = waypoints[idx]
            self._steer_toward(
                sensor_frame,
                cmd,
                tx,
                ty,
                float(params.get("speed", 0.82)),
                pathfinder_fn,
                tolerance=0.2,
            )
            return BT_STATUS_RUNNING

        if action == "patrol_polygon":
            sides = max(3, int(params.get("sides", 4)))
            turn_angle = float(params.get("turn_deg", round(360.0 / sides, 1)))
            side_ticks = max(10, int(params.get("side_ticks", 35)))
            speed = float(params.get("speed", 0.72))
            front = float(sensor_frame.get("distance_front", 5.5))
            left = float(sensor_frame.get("distance_left", 5.5))
            right = float(sensor_frame.get("distance_right", 5.5))
            tick = int(sensor_frame.get("tick", blackboard.get("_poly_tick", 0)))
            blackboard["_poly_tick"] = tick + 1

            if front < float(params.get("avoid_distance", 0.68)):
                cmd.led_color = "amber"
                cmd.linear_speed_norm = 0.0
                cmd.turn_deg = turn_angle if right >= left else -turn_angle
                return BT_STATUS_RUNNING

            if tick > 0 and tick % side_ticks == 0:
                cmd.turn_deg = turn_angle
                cmd.linear_speed_norm = 0.0
            else:
                cmd.linear_speed_norm = speed
            return BT_STATUS_RUNNING

        if action == "explore_avoid":
            front = float(sensor_frame.get("distance_front", 5.5))
            left = float(sensor_frame.get("distance_left", 5.5))
            right = float(sensor_frame.get("distance_right", 5.5))
            speed = float(params.get("speed", 0.75))
            avoid_dist = float(params.get("avoid_distance", 0.78))
            tick = int(sensor_frame.get("tick", 0))

            if front < avoid_dist:
                cmd.led_color = "amber"
                cmd.linear_speed_norm = 0.0
                cmd.turn_deg = -35.0 if left >= right else 35.0
                return BT_STATUS_RUNNING

            if tick > 0 and tick % 40 == 0:
                cmd.turn_deg = float(random.randint(-22, 22))
            cmd.linear_speed_norm = speed
            return BT_STATUS_RUNNING

        if action == "sentry_watch":
            cmd.linear_speed_norm = 0.0
            user = sensor_frame.get("nearest_user")
            if not user:
                cmd.led_color = params.get("led_idle", "cyan")
                return BT_STATUS_RUNNING
            angle = float(user.get("angle", 0.0))
            if abs(angle) > 4.0:
                cmd.turn_deg = max(-18.0, min(18.0, angle * 0.45))
            dist = float(user.get("distance", 99.0))
            warn_dist = float(params.get("alert_distance", 2.0))
            if dist < warn_dist:
                cmd.led_color = "red"
            elif dist < warn_dist + 1.2:
                cmd.led_color = "amber"
            else:
                cmd.led_color = "green"
            return BT_STATUS_RUNNING

        return BT_STATUS_FAILURE

    def tick(
        self,
        sensor_frame: Dict[str, Any],
        blackboard: Dict[str, Any],
        pathfinder_fn: Optional[Callable[[float, float], Tuple[float, float]]] = None,
        script_hook_fn: Optional[Callable[[Dict[str, Any], Dict[str, Any]], Any]] = None,
        vla_lookup_fn: Optional[Callable[[str, Dict[str, Any], Dict[str, Any]], Any]] = None,
    ) -> Tuple[str, ActuatorCommand, List[str], Dict[str, str]]:
        """Execute one deterministic BT tick across the root node."""
        for k, v in self.document.blackboard_defaults.items():
            blackboard.setdefault(k, v)

        cmd = ActuatorCommand(source="policy", timestamp_ns=time.monotonic_ns())
        active_nodes: List[str] = []
        node_statuses: Dict[str, str] = {}
        now_s = float(sensor_frame.get("elapsed", time.monotonic()))

        def _tick_node(node: BTNodeModel) -> str:
            status = BT_STATUS_FAILURE

            if node.type == "Selector":
                for child in node.children:
                    child_status = _tick_node(child)
                    if child_status in (BT_STATUS_SUCCESS, BT_STATUS_RUNNING):
                        status = child_status
                        break
                else:
                    status = BT_STATUS_FAILURE

            elif node.type == "Sequence":
                for child in node.children:
                    child_status = _tick_node(child)
                    if child_status in (BT_STATUS_FAILURE, BT_STATUS_RUNNING):
                        status = child_status
                        break
                else:
                    status = BT_STATUS_SUCCESS

            elif node.type == "Parallel":
                results = [_tick_node(ch) for ch in node.children]
                policy = str(node.params.get("policy", "require_all"))
                if policy == "require_one":
                    if any(r == BT_STATUS_SUCCESS for r in results):
                        status = BT_STATUS_SUCCESS
                    elif any(r == BT_STATUS_RUNNING for r in results):
                        status = BT_STATUS_RUNNING
                    else:
                        status = BT_STATUS_FAILURE
                else:
                    if all(r == BT_STATUS_SUCCESS for r in results):
                        status = BT_STATUS_SUCCESS
                    elif any(r == BT_STATUS_FAILURE for r in results) and not any(
                        r == BT_STATUS_RUNNING for r in results
                    ):
                        status = BT_STATUS_FAILURE
                    elif any(r == BT_STATUS_RUNNING for r in results):
                        status = BT_STATUS_RUNNING
                    else:
                        status = BT_STATUS_FAILURE

            elif node.type == "Inverter":
                child_status = _tick_node(node.children[0])
                if child_status == BT_STATUS_SUCCESS:
                    status = BT_STATUS_FAILURE
                elif child_status == BT_STATUS_FAILURE:
                    status = BT_STATUS_SUCCESS
                else:
                    status = BT_STATUS_RUNNING

            elif node.type == "Cooldown":
                last = self._last_cooldown_ts.get(node.id, -1e9)
                cd = float(node.cooldown_s or 0.0)
                if (now_s - last) < cd:
                    status = BT_STATUS_FAILURE
                else:
                    child_status = _tick_node(node.children[0])
                    if child_status == BT_STATUS_SUCCESS:
                        self._last_cooldown_ts[node.id] = now_s
                    status = child_status

            elif node.type == "Condition":
                ok = self._eval_condition(
                    node.condition or "", node.params, sensor_frame, blackboard
                )
                status = BT_STATUS_SUCCESS if ok else BT_STATUS_FAILURE

            elif node.type == "Action":
                status = self._exec_action(
                    node, sensor_frame, blackboard, cmd, pathfinder_fn, now_s
                )

            elif node.type == "VLAPolicy":
                if vla_lookup_fn is not None and node.policy_id:
                    vla_res = vla_lookup_fn(node.policy_id, sensor_frame, blackboard)
                    if vla_res is not None:
                        cmd.linear_speed_norm = vla_res.command.linear_speed_norm
                        cmd.turn_deg = vla_res.command.turn_deg
                        cmd.collect_item = vla_res.command.collect_item
                        cmd.led_color = vla_res.command.led_color or cmd.led_color
                        status = BT_STATUS_RUNNING
                    else:
                        status = BT_STATUS_FAILURE
                else:
                    status = BT_STATUS_FAILURE

            elif node.type == "ScriptHook":
                if script_hook_fn is not None:
                    try:
                        hook_res = script_hook_fn(sensor_frame, blackboard)
                        status = (
                            BT_STATUS_SUCCESS
                            if hook_res is None or bool(hook_res)
                            else BT_STATUS_FAILURE
                        )
                    except Exception:
                        status = BT_STATUS_FAILURE
                else:
                    status = BT_STATUS_FAILURE

            node_statuses[node.id] = status
            if status in (BT_STATUS_SUCCESS, BT_STATUS_RUNNING):
                active_nodes.append(node.id)
            return status

        root_status = _tick_node(self.document.root)
        return root_status, cmd, active_nodes, node_statuses
