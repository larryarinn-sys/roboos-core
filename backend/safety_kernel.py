"""
RoboOS Layer 0 — Deterministic Safety Kernel
=============================================
Non-bypassable supervisor sitting between System 1 (PolicyEngine) / teleop /
legacy scripts and the Hardware Abstraction Layer (HAL).

Enforces:
- NaN / Inf command rejection
- Linear & angular per-tick velocity clamping against SafetyLimits
- Minimum obstacle emergency braking (front & rear)
- Room geofence boundary protection
- Critical battery auto-dock override target
- 500 ms Watchdog timer & explicit operator-confirmed E-STOP latch
"""

from __future__ import annotations

import math
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple


@dataclass(frozen=True)
class SafetyLimits:
    max_linear_speed_mps: float = 2.25
    max_reverse_speed_mps: float = 1.0
    max_angular_speed_deg_s: float = 180.0
    max_turn_per_tick_deg: float = 35.0
    min_obstacle_stop_m: float = 0.22
    watchdog_timeout_ms: int = 500
    critical_battery_dock_pct: float = 10.0
    geofence_margin_m: float = 0.28


# Hard Layer 0 hardware-envelope ceilings/floors independent of manifests & skills (VULN-9)
_ABSOLUTE_CEILING = SafetyLimits(
    max_linear_speed_mps=3.0,
    max_reverse_speed_mps=1.5,
    max_angular_speed_deg_s=360.0,
    max_turn_per_tick_deg=60.0,
    min_obstacle_stop_m=0.10,
    watchdog_timeout_ms=1000,
    critical_battery_dock_pct=50.0,
    geofence_margin_m=0.10,
)


@dataclass
class ActuatorCommand:
    linear_speed_norm: float = 0.0          # Requested normalized speed [-1.0, 1.0]
    turn_deg: float = 0.0                   # Requested per-tick turn delta (deg)
    collect_item: bool = False
    led_color: Optional[str] = None
    speech: Optional[str] = None
    source: str = "policy"                  # policy | teleop | safety_override
    timestamp_ns: int = 0


@dataclass
class SafetyIntervention:
    code: str                               # NAN_REJECTED | VEL_CLAMPED | TURN_CLAMPED | OBSTACLE_BRAKE | WATCHDOG_ESTOP | ESTOP_LATCHED | BATTERY_DOCK_OVERRIDE | GEOFENCE_BRAKE
    detail: str
    timestamp_ns: int


@dataclass
class SafetyDecision:
    safe_command: ActuatorCommand
    allowed: bool
    interventions: List[SafetyIntervention] = field(default_factory=list)
    override_target: Optional[Tuple[float, float]] = None  # Set on critical battery dock override


class SafetyKernel:
    """Layer 0 deterministic safety supervisor. Immutable to AI/skills."""

    def __init__(
        self,
        limits: Optional[SafetyLimits] = None,
        control_hz: float = 20.0,
        event_bus: Any = None,
        idle_guard: Optional[Callable[[], bool]] = None,
    ) -> None:
        self._lock = threading.RLock()
        self.limits = self._clamp_limits(limits or SafetyLimits(), None)
        self.control_hz = max(1.0, float(control_hz))
        self._event_bus = event_bus
        self._idle_guard = idle_guard

        self._estop_active: bool = False
        self._estop_reason: Optional[str] = None
        self._last_heartbeat_ns: int = time.monotonic_ns()
        self._has_synthetic_clock: bool = False
        self._last_interventions: List[SafetyIntervention] = []
        self._intervention_count: int = 0

        # Asynchronous event pump (VULN-13)
        self._event_q: "queue.Queue[Optional[Tuple[str, Dict[str, Any]]]]" = queue.Queue(maxsize=256)
        self._stop_event = threading.Event()
        self._event_thread: Optional[threading.Thread] = None
        if self._event_bus is not None:
            self._event_thread = threading.Thread(
                target=self._event_pump,
                name="roboos-safety-event-pump",
                daemon=True,
            )
            self._event_thread.start()

        # Autonomous deadman watchdog thread (VULN-4)
        self._wd_thread = threading.Thread(
            target=self._watchdog_daemon,
            name="roboos-safety-watchdog",
            daemon=True,
        )
        self._wd_thread.start()

    @staticmethod
    def _clamp_limits(
        manifest_limits: SafetyLimits,
        skill_tightening: Optional[Dict[str, float]] = None,
    ) -> SafetyLimits:
        m = manifest_limits
        ceiled = SafetyLimits(
            max_linear_speed_mps=max(0.1, min(float(m.max_linear_speed_mps), _ABSOLUTE_CEILING.max_linear_speed_mps)),
            max_reverse_speed_mps=max(0.0, min(float(m.max_reverse_speed_mps), _ABSOLUTE_CEILING.max_reverse_speed_mps)),
            max_angular_speed_deg_s=max(10.0, min(float(m.max_angular_speed_deg_s), _ABSOLUTE_CEILING.max_angular_speed_deg_s)),
            max_turn_per_tick_deg=max(1.0, min(float(m.max_turn_per_tick_deg), _ABSOLUTE_CEILING.max_turn_per_tick_deg)),
            min_obstacle_stop_m=max(_ABSOLUTE_CEILING.min_obstacle_stop_m, float(m.min_obstacle_stop_m)),
            watchdog_timeout_ms=max(50, min(int(m.watchdog_timeout_ms), _ABSOLUTE_CEILING.watchdog_timeout_ms)),
            critical_battery_dock_pct=max(0.0, min(float(m.critical_battery_dock_pct), _ABSOLUTE_CEILING.critical_battery_dock_pct)),
            geofence_margin_m=max(_ABSOLUTE_CEILING.geofence_margin_m, float(m.geofence_margin_m)),
        )
        if not skill_tightening:
            return ceiled

        def _min_val(attr: str, current: float) -> float:
            raw = skill_tightening.get(attr)
            if raw is None:
                return current
            return min(current, float(raw))

        def _max_val(attr: str, current: float) -> float:
            raw = skill_tightening.get(attr)
            if raw is None:
                return current
            return max(current, float(raw))

        return SafetyLimits(
            max_linear_speed_mps=max(0.1, _min_val("max_linear_speed_mps", ceiled.max_linear_speed_mps)),
            max_reverse_speed_mps=max(0.0, _min_val("max_reverse_speed_mps", ceiled.max_reverse_speed_mps)),
            max_angular_speed_deg_s=max(10.0, _min_val("max_angular_speed_deg_s", ceiled.max_angular_speed_deg_s)),
            max_turn_per_tick_deg=max(1.0, _min_val("max_turn_per_tick_deg", ceiled.max_turn_per_tick_deg)),
            min_obstacle_stop_m=max(_ABSOLUTE_CEILING.min_obstacle_stop_m, _max_val("min_obstacle_stop_m", ceiled.min_obstacle_stop_m)),
            watchdog_timeout_ms=max(50, int(_min_val("watchdog_timeout_ms", float(ceiled.watchdog_timeout_ms)))),
            critical_battery_dock_pct=min(_ABSOLUTE_CEILING.critical_battery_dock_pct, _max_val("critical_battery_dock_pct", ceiled.critical_battery_dock_pct)),
            geofence_margin_m=max(_ABSOLUTE_CEILING.geofence_margin_m, _max_val("geofence_margin_m", ceiled.geofence_margin_m)),
        )

    def _event_pump(self) -> None:
        while not self._stop_event.is_set():
            try:
                item = self._event_q.get(timeout=0.1)
            except queue.Empty:
                continue
            if item is None:
                break
            topic, payload = item
            try:
                if self._event_bus is not None:
                    self._event_bus.publish_sync(topic, payload, source="safety_kernel")
            except Exception:
                pass

    def _watchdog_daemon(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                wd_ms = max(50, int(self.limits.watchdog_timeout_ms))
                synthetic = self._has_synthetic_clock
                estop = self._estop_active
                idle_fn = self._idle_guard
            poll_s = min(0.05, max(0.005, wd_ms / 4000.0))
            if self._stop_event.wait(poll_s):
                break
            if synthetic or estop:
                continue
            if idle_fn is not None:
                try:
                    if idle_fn():
                        with self._lock:
                            if not self._has_synthetic_clock and not self._estop_active:
                                self._last_heartbeat_ns = time.monotonic_ns()
                        continue
                except Exception:
                    pass
            self.check_watchdog()

    def shutdown(self) -> None:
        """Stop background watchdog and event pump threads cleanly."""
        self._stop_event.set()
        if self._event_thread is not None:
            try:
                self._event_q.put_nowait(None)
            except queue.Full:
                pass

    def _enqueue_event(self, topic: str, payload: Dict[str, Any]) -> None:
        if self._event_bus is None:
            return
        try:
            self._event_q.put_nowait((topic, payload))
        except queue.Full:
            pass

    def _resolve_now_ns(self, now_ns: Optional[int], init_if_synthetic: bool = True) -> int:
        if now_ns is None:
            return time.monotonic_ns()
        ts = int(now_ns)
        if init_if_synthetic and not self._has_synthetic_clock:
            self._last_heartbeat_ns = ts
            self._has_synthetic_clock = True
        return ts

    def _emit_safety_events(self, interventions: List[SafetyIntervention]) -> None:
        if not interventions:
            return
        self._last_interventions = list(interventions)
        self._intervention_count += len(interventions)
        if self._event_bus is not None:
            for item in interventions:
                self._enqueue_event(
                    "/roboos/safety/event",
                    {
                        "code": item.code,
                        "detail": item.detail,
                        "estop_active": self._estop_active,
                        "timestamp_ns": item.timestamp_ns,
                    },
                )

    def update_limits(
        self,
        manifest_limits: SafetyLimits,
        skill_tightening: Optional[Dict[str, float]] = None,
    ) -> None:
        """Apply manifest limits clamped against Layer 0 ceilings, optionally tightened."""
        with self._lock:
            self.limits = self._clamp_limits(manifest_limits, skill_tightening)

    def heartbeat(self, now_ns: Optional[int] = None) -> None:
        """Feed the Layer 0 deadman watchdog timer."""
        with self._lock:
            if now_ns is not None:
                self._has_synthetic_clock = True
                self._last_heartbeat_ns = int(now_ns)
            else:
                self._has_synthetic_clock = False
                self._last_heartbeat_ns = time.monotonic_ns()

    def trigger_estop(self, reason: str) -> None:
        """Immediately latch hardware/software E-STOP until explicit operator confirm."""
        with self._lock:
            ts = time.monotonic_ns()
            self._estop_active = True
            self._estop_reason = reason.strip() or "Operator E-STOP triggered"
            self._emit_safety_events(
                [
                    SafetyIntervention(
                        code="ESTOP_LATCHED",
                        detail=self._estop_reason,
                        timestamp_ns=ts,
                    )
                ]
            )

    def clear_estop(self, operator_confirm: bool = False) -> bool:
        """Clear E-STOP latch ONLY when operator_confirm=True."""
        if not operator_confirm:
            return False
        with self._lock:
            self._estop_active = False
            self._estop_reason = None
            self._last_heartbeat_ns = time.monotonic_ns()
            self._has_synthetic_clock = False
            self._enqueue_event(
                "/roboos/safety/event",
                {"code": "ESTOP_CLEARED", "detail": "Operator cleared E-STOP latch", "estop_active": False},
            )
            return True

    @property
    def estop_active(self) -> bool:
        with self._lock:
            return self._estop_active

    def check_watchdog(self, now_ns: Optional[int] = None) -> Optional[SafetyIntervention]:
        """Check whether heartbeat age exceeded `watchdog_timeout_ms`."""
        with self._lock:
            ts = self._resolve_now_ns(now_ns, init_if_synthetic=True)
            elapsed_ms = (ts - self._last_heartbeat_ns) / 1_000_000.0
            if elapsed_ms > float(self.limits.watchdog_timeout_ms):
                self._estop_active = True
                detail = f"Watchdog timeout ({elapsed_ms:.1f}ms > {self.limits.watchdog_timeout_ms}ms)"
                self._estop_reason = detail
                intervention = SafetyIntervention(
                    code="WATCHDOG_ESTOP",
                    detail=detail,
                    timestamp_ns=ts,
                )
                self._emit_safety_events([intervention])
                return intervention
            return None

    def filter_command(
        self,
        cmd: ActuatorCommand,
        sensor_frame: Dict[str, Any],
        now_ns: Optional[int] = None,
    ) -> SafetyDecision:
        """Filter raw ActuatorCommand through Layer 0 safety rules."""
        with self._lock:
            ts = self._resolve_now_ns(now_ns, init_if_synthetic=True)
            interventions: List[SafetyIntervention] = []
            override_target: Optional[Tuple[float, float]] = None

            # 1. Watchdog check
            wd = self.check_watchdog(now_ns=ts)
            if wd is not None:
                interventions.append(wd)

            # 2. E-STOP latch enforcement (non-bypassable)
            if self._estop_active:
                if wd is None:
                    interventions.append(
                        SafetyIntervention(
                            code="ESTOP_LATCHED",
                            detail=self._estop_reason or "E-STOP active",
                            timestamp_ns=ts,
                        )
                    )
                self._emit_safety_events([i for i in interventions if i.code != "WATCHDOG_ESTOP"])
                safe_cmd = ActuatorCommand(
                    linear_speed_norm=0.0,
                    turn_deg=0.0,
                    collect_item=False,
                    led_color="red",
                    speech=cmd.speech,
                    source="safety_override",
                    timestamp_ns=ts,
                )
                return SafetyDecision(
                    safe_command=safe_cmd,
                    allowed=False,
                    interventions=interventions,
                    override_target=None,
                )

            # 3. Reject NaN / Inf / non-numeric command values
            try:
                req_lin = float(cmd.linear_speed_norm)
                req_turn = float(cmd.turn_deg)
            except (TypeError, ValueError):
                req_lin = float("nan")
                req_turn = float("nan")

            if (
                math.isnan(req_lin)
                or math.isinf(req_lin)
                or math.isnan(req_turn)
                or math.isinf(req_turn)
            ):
                interventions.append(
                    SafetyIntervention(
                        code="NAN_REJECTED",
                        detail=f"Rejected non-finite actuator values (linear={cmd.linear_speed_norm}, turn={cmd.turn_deg})",
                        timestamp_ns=ts,
                    )
                )
                self._emit_safety_events(interventions)
                return SafetyDecision(
                    safe_command=ActuatorCommand(
                        linear_speed_norm=0.0,
                        turn_deg=0.0,
                        collect_item=False,
                        led_color="red",
                        speech=cmd.speech,
                        source="safety_override",
                        timestamp_ns=ts,
                    ),
                    allowed=False,
                    interventions=interventions,
                    override_target=None,
                )

            safe_lin = req_lin
            safe_turn = req_turn
            safe_led = cmd.led_color

            # 4. Clamp linear velocity [-max_reverse_norm, 1.0]
            max_rev_norm = min(
                1.0,
                max(0.0, self.limits.max_reverse_speed_mps)
                / max(0.01, self.limits.max_linear_speed_mps),
            )
            if safe_lin > 1.0:
                interventions.append(
                    SafetyIntervention(
                        code="VEL_CLAMPED",
                        detail=f"Forward speed {safe_lin:.2f} clamped to 1.00",
                        timestamp_ns=ts,
                    )
                )
                safe_lin = 1.0
            elif safe_lin < -max_rev_norm:
                interventions.append(
                    SafetyIntervention(
                        code="VEL_CLAMPED",
                        detail=f"Reverse speed {safe_lin:.2f} clamped to {-max_rev_norm:.2f}",
                        timestamp_ns=ts,
                    )
                )
                safe_lin = -max_rev_norm

            # 5. Clamp per-tick angular turn [-max_turn_per_tick_deg, max_turn_per_tick_deg]
            max_turn = max(1.0, float(self.limits.max_turn_per_tick_deg))
            if abs(safe_turn) > max_turn:
                clamped_turn = max(-max_turn, min(max_turn, safe_turn))
                interventions.append(
                    SafetyIntervention(
                        code="TURN_CLAMPED",
                        detail=f"Turn {safe_turn:.1f} deg clamped to {clamped_turn:.1f} deg",
                        timestamp_ns=ts,
                    )
                )
                safe_turn = clamped_turn

            # 6. Minimum obstacle stop distance brake
            dist_front = sensor_frame.get("distance_front")
            dist_rear = sensor_frame.get("distance_rear")

            if safe_lin > 0.0 and dist_front is not None:
                try:
                    df = float(dist_front)
                except (TypeError, ValueError):
                    df = 0.0
                if math.isnan(df) or df < self.limits.min_obstacle_stop_m:
                    interventions.append(
                        SafetyIntervention(
                            code="OBSTACLE_BRAKE",
                            detail=f"Front clearance {df:.2f}m < min stop {self.limits.min_obstacle_stop_m:.2f}m",
                            timestamp_ns=ts,
                        )
                    )
                    safe_lin = 0.0

            if safe_lin < 0.0 and dist_rear is not None:
                try:
                    dr = float(dist_rear)
                except (TypeError, ValueError):
                    dr = 0.0
                if math.isnan(dr) or dr < self.limits.min_obstacle_stop_m:
                    interventions.append(
                        SafetyIntervention(
                            code="OBSTACLE_BRAKE",
                            detail=f"Rear clearance {dr:.2f}m < min stop {self.limits.min_obstacle_stop_m:.2f}m",
                            timestamp_ns=ts,
                        )
                    )
                    safe_lin = 0.0

            # 7. Room geofence boundary protection (VULN-15 type-safe float guards)
            pos = sensor_frame.get("position")
            bounds = sensor_frame.get("room_bounds")
            if isinstance(pos, dict) and isinstance(bounds, dict) and abs(safe_lin) > 1e-4:
                try:
                    px = float(pos.get("x", 0.0))
                    py = float(pos.get("y", 0.0))
                    heading = float(pos.get("heading", 0.0))
                    rw = float(bounds.get("width", 10.0))
                    rh = float(bounds.get("height", 7.0))
                    if any(math.isnan(v) or math.isinf(v) for v in (px, py, heading, rw, rh)):
                        raise ValueError("non-finite geofence field")
                except (TypeError, ValueError):
                    interventions.append(
                        SafetyIntervention(
                            code="SENSOR_INVALID",
                            detail="Non-numeric or non-finite position/room_bounds field; braking.",
                            timestamp_ns=ts,
                        )
                    )
                    safe_lin = 0.0
                else:
                    margin = float(self.limits.geofence_margin_m)
                    rad = math.radians(heading + safe_turn)
                    vx = math.cos(rad) * safe_lin
                    vy = math.sin(rad) * safe_lin
                    hitting_boundary = (
                        (px <= margin + 0.01 and vx < -1e-4)
                        or (px >= rw - margin - 0.01 and vx > 1e-4)
                        or (py <= margin + 0.01 and vy < -1e-4)
                        or (py >= rh - margin - 0.01 and vy > 1e-4)
                    )
                    if hitting_boundary:
                        interventions.append(
                            SafetyIntervention(
                                code="GEOFENCE_BRAKE",
                                detail=f"Blocked outward motion near room boundary at ({px:.2f}, {py:.2f})",
                                timestamp_ns=ts,
                            )
                        )
                        safe_lin = 0.0

            # 8. Critical battery dock override
            battery = sensor_frame.get("battery")
            dock = sensor_frame.get("charging_dock")
            if battery is not None and isinstance(dock, dict):
                try:
                    batt_val = float(battery)
                except (TypeError, ValueError):
                    batt_val = 100.0
                if not math.isnan(batt_val) and batt_val <= self.limits.critical_battery_dock_pct and not dock.get("is_docked", False):
                    dx = dock.get("x")
                    dy = dock.get("y")
                    if dx is not None and dy is not None:
                        try:
                            fx, fy = float(dx), float(dy)
                            if not (math.isnan(fx) or math.isnan(fy) or math.isinf(fx) or math.isinf(fy)):
                                override_target = (fx, fy)
                                safe_led = "blue"
                                interventions.append(
                                    SafetyIntervention(
                                        code="BATTERY_DOCK_OVERRIDE",
                                        detail=f"Critical battery ({batt_val:.1f}% <= {self.limits.critical_battery_dock_pct:.1f}%) -> dock override",
                                        timestamp_ns=ts,
                                    )
                                )
                        except (TypeError, ValueError):
                            pass

            self._emit_safety_events(interventions)
            # VULN-16: Never let caller spoof `safety_override`
            normalized_source = cmd.source if cmd.source in ("policy", "teleop") else "policy"
            safe_cmd = ActuatorCommand(
                linear_speed_norm=safe_lin,
                turn_deg=safe_turn,
                collect_item=bool(cmd.collect_item),
                led_color=safe_led,
                speech=cmd.speech,
                source="safety_override" if override_target else normalized_source,
                timestamp_ns=ts,
            )
            return SafetyDecision(
                safe_command=safe_cmd,
                allowed=True,
                interventions=interventions,
                override_target=override_target,
            )

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            now = time.monotonic_ns()
            heartbeat_age_ms = (
                None
                if self._has_synthetic_clock
                else round((now - self._last_heartbeat_ns) / 1_000_000.0, 1)
            )
            return {
                "estop_active": self._estop_active,
                "estop_reason": self._estop_reason,
                "watchdog_timeout_ms": self.limits.watchdog_timeout_ms,
                "heartbeat_age_ms": heartbeat_age_ms,
                "intervention_count": self._intervention_count,
                "last_interventions": [
                    {"code": i.code, "detail": i.detail, "timestamp_ns": i.timestamp_ns}
                    for i in self._last_interventions[-5:]
                ],
                "limits": {
                    "max_linear_speed_mps": self.limits.max_linear_speed_mps,
                    "max_reverse_speed_mps": self.limits.max_reverse_speed_mps,
                    "max_angular_speed_deg_s": self.limits.max_angular_speed_deg_s,
                    "max_turn_per_tick_deg": self.limits.max_turn_per_tick_deg,
                    "min_obstacle_stop_m": self.limits.min_obstacle_stop_m,
                    "watchdog_timeout_ms": self.limits.watchdog_timeout_ms,
                    "critical_battery_dock_pct": self.limits.critical_battery_dock_pct,
                    "geofence_margin_m": self.limits.geofence_margin_m,
                },
            }
