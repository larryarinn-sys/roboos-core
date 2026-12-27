"""
RoboOS Presets Compatibility Layer (Backed by `SkillRegistry`)
==============================================================
Reads versioned `.roboskill` packages from `skills/` via `SkillRegistry`
and exposes the legacy `PRESETS` list so older clients and tests continue
to work seamlessly.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from .skill_registry import SkillRegistry

_SKILLS_DIR = Path(__file__).resolve().parent.parent / "skills"

_LEGACY_METADATA: Dict[str, Dict[str, Any]] = {
    "portable-dustbin": {
        "legacy_id": "portable_dustbin",
        "badge": "Assistant",
        "flagship": True,
        "prompt": "Act as my portable dustbin: follow me at a safe 1.5m distance using A* navigation, collect nearby trash items, and dock if battery drops below 20%.",
        "code": '''# RoboOS Preset: Portable Dustbin
# Follows the User beacon at a 1.5m safe gap, collects nearby trash, and auto-docks when low.

def run_step(robot, sensors):
    tick = sensors.get_tick()
    trash = sensors.get_nearest_trash()
    user = sensors.get_nearest_user()
    dock = sensors.get_charging_dock()
    battery = sensors.get_battery()
    bin_pct = sensors.get_bin_capacity()

    # 1. Auto-return to Charging Dock when battery drops below 20%
    if battery < 20.0 or (dock["is_docked"] and battery < 95.0):
        robot.set_led("blue")
        if dock["is_docked"]:
            robot.stop()
            if tick % 20 == 0:
                robot.say(f"Charging {battery:.0f}%")
        else:
            robot.navigate_to(dock["x"], dock["y"], speed=0.85)
            if tick % 30 == 0:
                robot.log(f"Low battery ({battery:.0f}%) -> navigating to Charging Dock.")
        return

    # 2. Pick up any trash immediately within intake reach
    if trash and bin_pct < 100.0 and trash["distance"] < 0.68:
        if robot.collect_item():
            robot.set_led("cyan")
            robot.say(f"Picked up {trash['id']}!")
            robot.log(f"Collected {trash['id']}! Bin capacity: {sensors.get_bin_capacity():.0f}%")
        return

    # 3. Detour around obstacles via A* to collect nearby trash (within 2.6m)
    if trash and bin_pct < 100.0 and trash["distance"] < 2.6:
        robot.set_led("cyan")
        robot.navigate_to(trash["x"], trash["y"], speed=0.8)
        return

    # 4. Follow the User beacon cleanly using A* while keeping 1.5m safe gap
    if user:
        dist = user["distance"]
        if dist > 1.65:
            robot.set_led("green")
            robot.navigate_to(user["x"], user["y"], speed=0.78)
        elif dist < 1.25:
            robot.set_led("amber")
            robot.stop()
            if tick % 35 == 0:
                robot.say(f"Holding {dist:.1f}m gap")
        else:
            robot.set_led("cyan")
            robot.stop()
    else:
        robot.stop()
''',
    },
    "autonomous-sweeper": {
        "legacy_id": "autonomous_sweeper",
        "badge": "Cleaning",
        "flagship": True,
        "prompt": "Navigate the room autonomously using A* pathfinding, collect all trash items until clear, then return to the charging dock.",
        "code": '''# RoboOS Preset: Autonomous Sweeper
# Routes around obstacles via A* to clear all trash, then parks at the Charging Dock.

done_logged = False

def run_step(robot, sensors):
    global done_logged
    tick = sensors.get_tick()
    trash = sensors.get_nearest_trash()
    dock = sensors.get_charging_dock()
    battery = sensors.get_battery()
    bin_pct = sensors.get_bin_capacity()

    # Low battery safety recharge
    if battery < 20.0 or (dock["is_docked"] and battery < 90.0 and trash is not None):
        robot.set_led("blue")
        if dock["is_docked"]:
            robot.stop()
            if tick % 20 == 0:
                robot.say(f"Recharging {battery:.0f}%")
        else:
            robot.navigate_to(dock["x"], dock["y"], speed=0.85)
        return

    if bin_pct >= 100.0:
        robot.set_led("amber")
        robot.stop()
        if tick % 30 == 0:
            robot.say("Bin Full!")
            robot.log("Dustbin full (100%)! Empty bin to resume sweeping.")
        return

    # Collect immediately within intake radius
    if trash and trash["distance"] < 0.68:
        if robot.collect_item():
            robot.set_led("cyan")
            robot.say(f"Swept {trash['id']}")
            robot.log(f"Swept item {trash['id']} | Bin: {sensors.get_bin_capacity():.0f}%")
        return

    # Navigate cleanly via A* toward nearest trash item
    if trash:
        done_logged = False
        robot.set_led("green")
        robot.navigate_to(trash["x"], trash["y"], speed=0.88)
        return

    # Room is clear -> return home to Charging Dock
    if not done_logged:
        robot.say("Room clear! Docking")
        robot.log("Room is clear! Returning to Charging Dock.")
        done_logged = True

    if dock["is_docked"]:
        robot.set_led("blue")
        robot.stop()
    else:
        robot.set_led("cyan")
        robot.navigate_to(dock["x"], dock["y"], speed=0.7)
''',
    },
    "perimeter-guard": {
        "legacy_id": "perimeter_guard",
        "badge": "Security",
        "flagship": True,
        "prompt": "Patrol the outer edges of the room continuously and log an alert with red LED if the User beacon enters the restricted zone.",
        "code": '''# RoboOS Preset: Perimeter Guard
# Patrols outer room waypoints continuously and flags restricted zone intrusions.

import math

wp_index = 0

def run_step(robot, sensors):
    global wp_index
    tick = sensors.get_tick()
    pos = sensors.get_position()
    bounds = sensors.get_room_bounds()
    w, h = bounds["width"], bounds["height"]

    waypoints = [
        (0.9, 0.9),
        (w - 0.9, 0.9),
        (w - 0.9, h - 0.9),
        (0.9, h - 0.9),
    ]

    # 1. Monitor restricted zone for User beacon intrusion
    intruder = sensors.is_user_in_restricted_zone()
    if intruder:
        robot.set_led("red")
        if tick % 15 == 0:
            user = sensors.get_nearest_user()
            robot.say("INTRUDER ALERT!")
            robot.log(
                f"SECURITY ALERT: User entered restricted zone at "
                f"({user['x']:.1f}m, {user['y']:.1f}m)!"
            )
    else:
        robot.set_led("green")

    # 2. Advance continuously along perimeter checkpoints via A*
    tx, ty = waypoints[wp_index]
    if math.hypot(tx - pos["x"], ty - pos["y"]) < 0.55:
        wp_index = (wp_index + 1) % len(waypoints)
        nxt = waypoints[wp_index]
        robot.log(f"Checkpoint reached -> patrolling to ({nxt[0]:.1f}m, {nxt[1]:.1f}m)")

    robot.navigate_to(tx, ty, speed=0.82)
''',
    },
    "auto-dock-rover": {
        "legacy_id": "auto_dock_rover",
        "badge": "Energy",
        "flagship": False,
        "prompt": "Explore the room freely while avoiding walls, and automatically drive to the charging dock when battery drops below 35%.",
        "code": '''# RoboOS Preset: Auto-Dock Rover
# Explores the room and autonomously docks whenever battery falls below 35%.

import random

charging_active = False

def run_step(robot, sensors):
    global charging_active
    tick = sensors.get_tick()
    battery = sensors.get_battery()
    dock = sensors.get_charging_dock()
    front = sensors.get_distance_front()
    left = sensors.get_distance_left()
    right = sensors.get_distance_right()

    if battery < 35.0:
        charging_active = True
    elif battery >= 99.0:
        if charging_active:
            robot.say("100% Charged!")
            robot.log("Battery full (100%) — resuming room exploration.")
        charging_active = False

    if charging_active:
        robot.set_led("blue")
        if dock["is_docked"]:
            robot.stop()
            if tick % 18 == 0:
                robot.say(f"Charging {battery:.0f}%")
        else:
            robot.navigate_to(dock["x"], dock["y"], speed=0.85)
        return

    # Obstacle-avoiding exploration
    robot.set_led("green")
    if front < 0.78:
        robot.set_led("amber")
        robot.stop()
        robot.turn(-36 if left >= right else 36)
        return

    if tick % 40 == 0:
        robot.turn(random.randint(-25, 25))
    robot.move_forward(0.75)
''',
    },
    "square-patrol": {
        "legacy_id": "square_patrol",
        "badge": "Motion",
        "flagship": False,
        "prompt": "Patrol in a clean square pattern while avoiding unexpected obstacles.",
        "code": '''# RoboOS Preset: Square Patrol
# Traces a steady square patrol route with LiDAR collision reflex.

def run_step(robot, sensors):
    tick = sensors.get_tick()
    front = sensors.get_distance_front()
    left = sensors.get_distance_left()
    right = sensors.get_distance_right()

    if front < 0.68:
        robot.set_led("amber")
        robot.stop()
        turn_deg = 90 if right >= left else -90
        robot.turn(turn_deg)
        robot.say("Avoiding obstacle")
        return

    robot.set_led("cyan")
    if tick > 0 and tick % 34 == 0:
        robot.turn(90)
        robot.say("Corner 90 deg")
        robot.log("Square patrol corner -> turned 90 deg.")
    else:
        robot.move_forward(0.72)
''',
    },
    "proximity-sentry": {
        "legacy_id": "proximity_sentry",
        "badge": "Watch",
        "flagship": False,
        "prompt": "Stay near the room center, track the User angle, and trigger a red warning if the User gets within 2.0 meters.",
        "code": '''# RoboOS Preset: Proximity Sentry
# Holds position, tracks User bearing, and warns if User approaches within 2.0m.

def run_step(robot, sensors):
    tick = sensors.get_tick()
    user = sensors.get_nearest_user()

    robot.stop()
    if not user:
        robot.set_led("cyan")
        return

    # Rotate smoothly to face the User beacon
    if abs(user["angle"]) > 4.0:
        steer = max(-18.0, min(18.0, user["angle"] * 0.45))
        robot.turn(steer)

    dist = user["distance"]
    if dist < 2.0:
        robot.set_led("red")
        if tick % 18 == 0:
            robot.say(f"TOO CLOSE ({dist:.1f}m)!")
            robot.log(f"Proximity Warning: User at {dist:.2f}m (< 2.0m threshold)!")
    elif dist < 3.2:
        robot.set_led("amber")
    else:
        robot.set_led("green")
''',
    },
}

_PRESET_ORDER = [
    "portable-dustbin",
    "autonomous-sweeper",
    "perimeter-guard",
    "auto-dock-rover",
    "square-patrol",
    "proximity-sentry",
]


def load_presets_from_registry() -> List[Dict[str, Any]]:
    """Build legacy PRESETS list backed by `SkillRegistry`."""
    registry = SkillRegistry(_SKILLS_DIR)
    by_id = {m.id: m for m in registry.scan()}
    ordered_ids = [sid for sid in _PRESET_ORDER if sid in by_id] + [
        sid for sid in by_id if sid not in _PRESET_ORDER
    ]

    out: List[Dict[str, Any]] = []
    for sid in ordered_ids:
        skill, bt_doc, hook_code = registry.get_skill(sid)
        meta = _LEGACY_METADATA.get(sid, {})
        out.append(
            {
                "id": meta.get("legacy_id", sid.replace("-", "_")),
                "skill_id": skill.id,
                "version": skill.version,
                "name": skill.name,
                "badge": meta.get("badge", skill.tags[0].title() if skill.tags else "Skill"),
                "flagship": meta.get("flagship", False),
                "prompt": meta.get("prompt", skill.description),
                "description": skill.description,
                "permissions": list(skill.permissions),
                "behavior_tree": bt_doc,
                "code": hook_code or meta.get("code", ""),
            }
        )
    return out


PRESETS: List[Dict[str, Any]] = load_presets_from_registry()
