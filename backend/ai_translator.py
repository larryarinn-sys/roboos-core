"""
RoboOS AI Translator (Backward-Compatibility Shim)
==================================================
Delegates natural-language planning to `backend/planner.py` (System 2)
while preserving `translate_idea`, `explain_code`, and `check_ollama_status`
for existing callers and tests.
"""

from __future__ import annotations

import ast
from typing import Any, Dict, List, Optional

from .planner import (
    DEFAULT_OLLAMA_MODEL,
    OLLAMA_BASE_URL,
    RECOMMENDED_MODELS,
    check_ollama_status,
    planner,
)
from .sandbox import validate_ast


async def translate_idea(
    prompt: str, model: Optional[str] = None, provider: Optional[str] = None
) -> Dict[str, Any]:
    """Translate plain-English behavior into Behavior Tree + AST-verified Python script."""
    return await planner.plan_async(prompt=prompt, provider=provider, model=model)


def explain_code(code: str) -> Dict[str, Any]:
    """Produce a plain-English breakdown of a Python RoboOS control script via AST."""
    val = validate_ast(code)
    if not val.valid:
        return {"valid": False, "summary": f"Script currently has an issue: {val.error}", "bullets": []}

    bullets: List[str] = []
    apis = set(val.detected_apis)

    if "robot.navigate_to" in apis:
        bullets.append("Uses collision-free A* path planning (`navigate_to`) to route around obstacles and doorways.")
    elif "robot.move_toward" in apis:
        bullets.append("Steers directly toward target coordinates (`move_toward`).")
    elif "robot.move_forward" in apis:
        bullets.append("Drives chassis actuators directly (`move_forward` / `turn`).")

    if "robot.collect_item" in apis:
        bullets.append("Automatically vacuums/collects nearby trash items when within intake range.")
    if "sensors.get_nearest_user" in apis:
        bullets.append("Tracks the movable User beacon's distance and relative bearing.")
    if "sensors.is_user_in_restricted_zone" in apis:
        bullets.append("Monitors the Restricted Zone for unauthorized User intrusion.")
    if "sensors.get_charging_dock" in apis or "sensors.get_battery" in apis:
        bullets.append("Monitors battery level and/or routes to the Charging Dock.")
    if any(
        a in apis
        for a in (
            "sensors.get_distance_front",
            "sensors.get_distance_left",
            "sensors.get_distance_right",
            "sensors.get_lidar_scan",
        )
    ):
        bullets.append("Uses LiDAR clearance rays to avoid walls and obstacles.")
    if "robot.set_led" in apis or "robot.say" in apis:
        bullets.append("Provides visual status feedback via chassis RGB LED and speech bubbles.")

    try:
        tree = ast.parse(code)
        branches = sum(1 for n in ast.walk(tree) if isinstance(n, ast.If))
        summary = f"Valid RoboOS script calling {len(apis)} HAL APIs across {branches} decision rule(s)."
    except Exception:
        summary = f"Valid RoboOS script using {len(apis)} HAL APIs."

    return {
        "valid": True,
        "summary": summary,
        "bullets": bullets or ["Executes custom Python logic on each control tick."],
        "detected_apis": val.detected_apis,
    }
