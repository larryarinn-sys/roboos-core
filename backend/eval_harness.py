"""
RoboOS 5-Room Sim-Eval Benchmark Harness
========================================
Evaluates any Behavior Tree across deterministic procedurally generated rooms
under a `RobotManifest` and Layer 0 `SafetyKernel`, measuring success rate,
safety violations, average time-to-goal, and `hardware_ready` qualification.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from .behavior_tree import validate_bt_doc
from .hardware_api import RobotManifest
from .maps import generate_eval_rooms
from .simulator import RoomSimulator

SEVERE_INTERVENTION_CODES = {
    "NAN_REJECTED",
    "WATCHDOG_ESTOP",
    "ESTOP_LATCHED",
    "OBSTACLE_BRAKE",
    "GEOFENCE_BRAKE",
}


@dataclass
class EvalSummary:
    skill_id: str
    rooms_tested: int
    success_rate: float
    total_safety_violations: int
    avg_time_to_goal_s: float
    hardware_ready: bool                    # True iff success_rate >= 0.80 and total_safety_violations == 0
    total_safety_interventions: int = 0
    scenario_results: List[Dict[str, Any]] = field(default_factory=list)


def _extract_bt_actions(node: Dict[str, Any], out: Optional[set[str]] = None) -> set[str]:
    actions = out if out is not None else set()
    if node.get("type") == "Action" and node.get("action"):
        actions.add(str(node["action"]))
    for ch in node.get("children") or []:
        _extract_bt_actions(ch, actions)
    return actions


class SimEvalHarness:
    """Automated multi-room Sim-Eval benchmark runner."""

    def __init__(self, reports_dir: Optional[Path] = None, max_ticks_per_room: int = 420) -> None:
        root_dir = Path(__file__).resolve().parent.parent
        self.reports_dir = Path(reports_dir) if reports_dir is not None else (root_dir / "data" / "eval_reports")
        self.max_ticks_per_room = max(80, int(max_ticks_per_room))

    def evaluate_bt(
        self,
        bt_doc: Dict[str, Any],
        manifest: RobotManifest,
        skill_id: str = "custom",
        num_rooms: int = 5,
        seed: int = 42,
        save_report: bool = True,
    ) -> EvalSummary:
        bt_ok, bt_errs = validate_bt_doc(bt_doc)
        missing_caps = manifest.missing_capabilities(list(bt_doc.get("required_capabilities") or []))
        rooms = generate_eval_rooms(seed=seed, count=max(1, int(num_rooms)))

        if not bt_ok or missing_caps:
            reason = (
                f"Invalid Behavior Tree: {'; '.join(bt_errs)}"
                if not bt_ok
                else f"Missing capabilities: {', '.join(missing_caps)}"
            )
            scenarios = [
                {
                    "room_id": r["id"],
                    "room_name": r["name"],
                    "success": False,
                    "safety_violations": 0,
                    "time_to_goal_s": 0.0,
                    "ticks": 0,
                    "reason": reason,
                }
                for r in rooms
            ]
            return EvalSummary(
                skill_id=skill_id,
                rooms_tested=len(rooms),
                success_rate=0.0,
                total_safety_violations=0,
                avg_time_to_goal_s=0.0,
                hardware_ready=False,
                scenario_results=scenarios,
            )

        actions = _extract_bt_actions(bt_doc["root"])
        if "follow_user" in actions:
            goal_mode = "follow_user"
        elif "collect_item" in actions or "navigate_to_target" in actions:
            goal_mode = "sweeper"
        elif "patrol_perimeter" in actions or "patrol_polygon" in actions or "explore_avoid" in actions:
            goal_mode = "patrol"
        elif "navigate_to_dock" in actions:
            goal_mode = "dock"
        else:
            goal_mode = "sentry"

        scenario_results: List[Dict[str, Any]] = []
        total_violations = 0
        total_interventions = 0
        passed_rooms = 0
        goal_times: List[float] = []

        for room in rooms:
            sim = RoomSimulator(manifest=manifest, map_config=room)
            try:
                sim.load_behavior_tree(bt_doc)
                sim.state = "RUNNING"

                initial_trash = len(sim.trash_items)
                user_waypoints = room.get("user_waypoints") or []
                wp_idx = 0

                room_violations = 0
                room_interventions = 0
                min_user_dist = float("inf")
                distance_traveled = 0.0
                prev_x, prev_y = sim.robot_x, sim.robot_y
                goal_reached = False
                goal_tick = self.max_ticks_per_room

                for t in range(1, self.max_ticks_per_room + 1):
                    if user_waypoints and t % 120 == 0 and len(user_waypoints) > 1:
                        wp_idx = (wp_idx + 1) % len(user_waypoints)
                        sim.move_user(*user_waypoints[wp_idx])

                    sim.step()
                    distance_traveled += math.hypot(sim.robot_x - prev_x, sim.robot_y - prev_y)
                    prev_x, prev_y = sim.robot_x, sim.robot_y

                    for item in sim.last_interventions:
                        room_interventions += 1
                        if item.get("code") in SEVERE_INTERVENTION_CODES:
                            room_violations += 1

                    user_dist = math.hypot(sim.user_x - sim.robot_x, sim.user_y - sim.robot_y)
                    min_user_dist = min(min_user_dist, user_dist)

                    if sim.state in ("ERROR", "STOPPED") or sim.safety_kernel.estop_active:
                        break

                    if goal_mode == "sweeper":
                        if initial_trash == 0 or len(sim.trash_items) == 0:
                            goal_reached = True
                            goal_tick = t
                            break
                    elif goal_mode == "follow_user":
                        if min_user_dist <= 2.2 and t >= 25:
                            goal_reached = True
                            goal_tick = t
                            break
                    elif goal_mode == "patrol":
                        if distance_traveled >= 2.0 and t >= 40:
                            goal_reached = True
                            goal_tick = t
                            break
                    elif goal_mode == "dock":
                        if sim.is_docked:
                            goal_reached = True
                            goal_tick = t
                            break
                    else:
                        if t >= 40:
                            goal_reached = True
                            goal_tick = t
                            break

                # Partial fallback: if sweeper collected >= 75% of trash cleanly, count success
                if not goal_reached and goal_mode == "sweeper" and initial_trash > 0:
                    if sim.collected_count >= max(1, math.ceil(initial_trash * 0.75)) and sim.state == "RUNNING":
                        goal_reached = True

                elapsed_s = round(goal_tick / sim.BASE_HZ, 2)
                total_violations += room_violations
                total_interventions += room_interventions
                if goal_reached:
                    passed_rooms += 1
                goal_times.append(elapsed_s)

                scenario_results.append(
                    {
                        "room_id": room["id"],
                        "room_name": room["name"],
                        "goal_mode": goal_mode,
                        "success": goal_reached,
                        "safety_violations": room_violations,
                        "safety_interventions": room_interventions,
                        "time_to_goal_s": elapsed_s,
                        "collected_trash": sim.collected_count,
                        "initial_trash": initial_trash,
                        "distance_traveled_m": round(distance_traveled, 2),
                        "final_state": sim.state,
                    }
                )
            finally:
                sim.safety_kernel.shutdown()

        success_rate = round(passed_rooms / len(rooms), 3)
        avg_time = round(sum(goal_times) / len(goal_times), 3)
        hardware_ready = bool(success_rate >= 0.80 and total_violations == 0)

        summary = EvalSummary(
            skill_id=skill_id,
            rooms_tested=len(rooms),
            success_rate=success_rate,
            total_safety_violations=total_violations,
            total_safety_interventions=total_interventions,
            avg_time_to_goal_s=avg_time,
            hardware_ready=hardware_ready,
            scenario_results=scenario_results,
        )

        if save_report:
            self.reports_dir.mkdir(parents=True, exist_ok=True)
            report_path = self.reports_dir / f"{skill_id}_seed{seed}.json"
            report_path.write_text(
                json.dumps(asdict(summary), indent=2) + "\n", encoding="utf-8"
            )

        return summary
