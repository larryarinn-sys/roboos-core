"""
RoboOS Built-in Room Floorplans & Procedural Eval Room Generator
================================================================
Provides 4 built-in 10m x 7m floorplans plus a deterministic seeded procedural
generator (`generate_eval_rooms(seed, count=5)`) for Sim-Eval benchmarking.
"""

from __future__ import annotations

import math
import random
from typing import Any, Dict, List, Tuple


MAPS: Dict[str, Dict[str, Any]] = {
    "studio_lab": {
        "id": "studio_lab",
        "name": "Studio Lab",
        "description": "Balanced 10x7m testing lab with pillar, worktable, crate, dock, and restricted zone.",
        "room_width": 10.0,
        "room_height": 7.0,
        "robot_start": {"x": 1.8, "y": 3.5, "heading": 0.0},
        "user_start": {"x": 7.4, "y": 2.1},
        "charging_dock": {"x": 0.85, "y": 6.05, "radius": 0.55, "label": "DOCK"},
        "restricted_zone": {"x": 6.4, "y": 3.9, "width": 2.0, "height": 1.6, "label": "RESTRICTED ZONE"},
        "obstacles": [
            {"id": "obs_pillar", "label": "Pillar", "x": 2.2, "y": 1.6, "width": 0.7, "height": 0.7},
            {"id": "obs_table", "label": "Worktable", "x": 4.0, "y": 2.6, "width": 1.6, "height": 1.2},
            {"id": "obs_crate", "label": "Storage Crate", "x": 2.3, "y": 4.5, "width": 1.2, "height": 0.7},
        ],
        "trash": [
            (2.9, 2.9, "cup"),
            (3.6, 1.5, "paper"),
            (5.9, 2.0, "can"),
            (6.0, 4.7, "paper"),
            (4.8, 5.4, "wrapper"),
            (1.4, 2.1, "can"),
            (8.2, 3.1, "paper"),
        ],
    },
    "smart_home": {
        "id": "smart_home",
        "name": "Smart Home",
        "description": "Apartment layout with interior partition walls, doorways, sofa, and kitchen island.",
        "room_width": 10.0,
        "room_height": 7.0,
        "robot_start": {"x": 1.3, "y": 1.3, "heading": 0.0},
        "user_start": {"x": 7.8, "y": 5.3},
        "charging_dock": {"x": 0.85, "y": 6.05, "radius": 0.55, "label": "DOCK"},
        "restricted_zone": {"x": 6.8, "y": 0.5, "width": 2.5, "height": 1.7, "label": "STUDY / PRIVATE"},
        "obstacles": [
            {"id": "wall_1", "label": "Hall Wall", "x": 4.3, "y": 0.0, "width": 0.35, "height": 2.5},
            {"id": "wall_2", "label": "Hall Wall", "x": 4.3, "y": 4.0, "width": 0.35, "height": 3.0},
            {"id": "sofa", "label": "Sofa", "x": 1.5, "y": 3.6, "width": 1.6, "height": 0.8},
            {"id": "island", "label": "Kitchen Island", "x": 6.4, "y": 2.8, "width": 1.8, "height": 0.9},
        ],
        "trash": [
            (2.4, 2.0, "cup"),
            (3.4, 5.5, "paper"),
            (5.5, 1.5, "can"),
            (6.0, 5.2, "wrapper"),
            (8.7, 3.6, "paper"),
            (8.5, 1.4, "can"),
            (2.0, 5.0, "cup"),
        ],
    },
    "warehouse": {
        "id": "warehouse",
        "name": "Warehouse",
        "description": "Industrial shelving aisles and loading bay restricted zone for pathfinding & patrol.",
        "room_width": 10.0,
        "room_height": 7.0,
        "robot_start": {"x": 1.1, "y": 3.5, "heading": 0.0},
        "user_start": {"x": 8.6, "y": 3.5},
        "charging_dock": {"x": 0.85, "y": 0.9, "radius": 0.55, "label": "DOCK"},
        "restricted_zone": {"x": 7.6, "y": 4.6, "width": 2.0, "height": 1.9, "label": "FORKLIFT BAY"},
        "obstacles": [
            {"id": "rack_a", "label": "Rack A", "x": 2.6, "y": 1.3, "width": 2.0, "height": 0.8},
            {"id": "rack_b", "label": "Rack B", "x": 2.6, "y": 4.9, "width": 2.0, "height": 0.8},
            {"id": "rack_c", "label": "Rack C", "x": 5.6, "y": 2.5, "width": 0.9, "height": 2.1},
        ],
        "trash": [
            (2.1, 2.8, "wrapper"),
            (4.8, 3.5, "can"),
            (3.6, 3.6, "paper"),
            (7.1, 1.3, "cup"),
            (7.2, 5.2, "wrapper"),
            (5.1, 6.0, "can"),
            (8.5, 1.8, "paper"),
        ],
    },
    "open_arena": {
        "id": "open_arena",
        "name": "Open Arena",
        "description": "Clean open floorplan ideal for shape patrols and placing custom obstacles.",
        "room_width": 10.0,
        "room_height": 7.0,
        "robot_start": {"x": 2.0, "y": 3.5, "heading": 0.0},
        "user_start": {"x": 7.6, "y": 3.5},
        "charging_dock": {"x": 0.85, "y": 6.05, "radius": 0.55, "label": "DOCK"},
        "restricted_zone": {"x": 6.7, "y": 4.3, "width": 2.1, "height": 1.7, "label": "RESTRICTED ZONE"},
        "obstacles": [],
        "trash": [
            (3.5, 2.2, "paper"),
            (4.9, 4.7, "can"),
            (6.2, 1.8, "cup"),
            (7.9, 5.1, "wrapper"),
            (2.9, 5.3, "paper"),
        ],
    },
}


def get_map_list() -> List[Dict[str, str]]:
    return [
        {"id": m["id"], "name": m["name"], "description": m["description"]}
        for m in MAPS.values()
    ]


def _point_clear(
    x: float,
    y: float,
    width: float,
    height: float,
    obstacles: List[Dict[str, Any]],
    margin: float = 0.65,
) -> bool:
    if x < margin or x > width - margin or y < margin or y > height - margin:
        return False
    for obs in obstacles:
        if (
            obs["x"] - margin <= x <= obs["x"] + obs["width"] + margin
            and obs["y"] - margin <= y <= obs["y"] + obs["height"] + margin
        ):
            return False
    return True


def _rects_overlap(a: Dict[str, float], b: Dict[str, float], pad: float = 0.9) -> bool:
    return not (
        a["x"] + a["width"] + pad <= b["x"]
        or b["x"] + b["width"] + pad <= a["x"]
        or a["y"] + a["height"] + pad <= b["y"]
        or b["y"] + b["height"] + pad <= a["y"]
    )


def generate_eval_rooms(seed: int = 42, count: int = 5) -> List[Dict[str, Any]]:
    """
    Deterministic seeded procedural room generator for multi-room Sim-Eval.
    Varies obstacle layouts, moving human beacon paths, trash positions, and
    starting battery levels while preserving A* traversability and safe margins.
    """
    rng = random.Random(int(seed))
    rooms: List[Dict[str, Any]] = []
    width, height = 10.0, 7.0
    trash_kinds = ["paper", "can", "cup", "wrapper"]

    for idx in range(max(1, int(count))):
        dock = {"x": 0.95, "y": 5.95, "radius": 0.55, "label": "DOCK"}
        robot_start = {
            "x": round(rng.uniform(1.3, 2.2), 2),
            "y": round(rng.uniform(1.4, 3.8), 2),
            "heading": float(rng.choice([0.0, 15.0, -15.0])),
        }

        # Place 2-3 non-overlapping obstacles in central band [2.8..7.6] x [1.2..5.8]
        obstacles: List[Dict[str, Any]] = []
        target_obs = rng.randint(2, 3)
        for obs_i in range(target_obs):
            for _ in range(40):
                ow = round(rng.uniform(0.7, 1.4), 2)
                oh = round(rng.uniform(0.7, 1.2), 2)
                ox = round(rng.uniform(2.8, width - ow - 1.4), 2)
                oy = round(rng.uniform(1.2, height - oh - 1.2), 2)
                cand = {"x": ox, "y": oy, "width": ow, "height": oh}
                if any(_rects_overlap(cand, prev, pad=0.95) for prev in obstacles):
                    continue
                if math.hypot(ox + ow / 2 - robot_start["x"], oy + oh / 2 - robot_start["y"]) < 1.35:
                    continue
                if math.hypot(ox + ow / 2 - dock["x"], oy + oh / 2 - dock["y"]) < 1.45:
                    continue
                obstacles.append(
                    {
                        "id": f"proc_obs_{idx + 1}_{obs_i + 1}",
                        "label": f"Crate {obs_i + 1}",
                        "x": ox,
                        "y": oy,
                        "width": ow,
                        "height": oh,
                    }
                )
                break

        # Sample moving human beacon path (3 waypoints)
        user_waypoints: List[Tuple[float, float]] = []
        for _ in range(60):
            if len(user_waypoints) >= 3:
                break
            ux = round(rng.uniform(4.2, width - 1.0), 2)
            uy = round(rng.uniform(1.0, height - 1.0), 2)
            if _point_clear(ux, uy, width, height, obstacles, margin=0.7):
                user_waypoints.append((ux, uy))
        if not user_waypoints:
            user_waypoints = [(7.5, 2.2), (7.8, 4.8), (6.0, 3.5)]

        # Place 4 trash items in guaranteed traversable free cells
        trash: List[Tuple[float, float, str]] = []
        for _ in range(80):
            if len(trash) >= 4:
                break
            tx = round(rng.uniform(1.5, width - 1.1), 2)
            ty = round(rng.uniform(1.0, height - 1.0), 2)
            if not _point_clear(tx, ty, width, height, obstacles, margin=0.72):
                continue
            if math.hypot(tx - dock["x"], ty - dock["y"]) < 1.0:
                continue
            if any(math.hypot(tx - px, ty - py) < 0.85 for px, py, _ in trash):
                continue
            trash.append((tx, ty, rng.choice(trash_kinds)))

        starting_battery = float(rng.choice([72.0, 84.0, 91.0, 65.0, 100.0]))
        restricted_zone = {
            "x": round(rng.uniform(6.4, 7.2), 2),
            "y": round(rng.uniform(3.8, 4.6), 2),
            "width": 1.8,
            "height": 1.5,
            "label": "RESTRICTED ZONE",
        }

        rooms.append(
            {
                "id": f"eval_room_{seed}_{idx + 1}",
                "name": f"Eval Room #{idx + 1} (Seed {seed})",
                "description": f"Procedural eval scenario #{idx + 1} with {len(obstacles)} obstacles and {len(trash)} trash items.",
                "room_width": width,
                "room_height": height,
                "robot_start": robot_start,
                "user_start": {"x": user_waypoints[0][0], "y": user_waypoints[0][1]},
                "user_waypoints": user_waypoints,
                "charging_dock": dock,
                "restricted_zone": restricted_zone,
                "obstacles": obstacles,
                "trash": trash,
                "starting_battery": starting_battery,
            }
        )

    return rooms
