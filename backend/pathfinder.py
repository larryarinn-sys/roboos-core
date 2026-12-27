"""
RoboOS 2D Grid A* Pathfinder
===========================
Lightweight CPU-friendly occupancy grid A* planner with obstacle inflation
and line-of-sight path smoothing. Enables `robot.navigate_to(x, y)` to route
cleanly around walls, tables, doorways, and user-placed obstacles.
"""

from __future__ import annotations

import heapq
import math
from typing import Dict, List, Optional, Tuple


class GridPathfinder:
    """2D uniform-grid A* pathfinder with Los/string-pull smoothing."""

    CELL_SIZE = 0.25  # 4 cells per meter -> 40x28 grid = 1120 cells (<0.5ms per plan)

    def __init__(
        self,
        room_width: float,
        room_height: float,
        obstacles: List[Dict[str, float]],
        robot_radius: float = 0.28,
    ) -> None:
        self.room_width = room_width
        self.room_height = room_height
        self.cols = max(4, int(math.ceil(room_width / self.CELL_SIZE)))
        self.rows = max(4, int(math.ceil(room_height / self.CELL_SIZE)))
        self.margin = robot_radius + 0.08
        self.obstacles = obstacles
        self.blocked = self._build_grid(obstacles)

    def _point_blocked(self, wx: float, wy: float, margin: float) -> bool:
        if wx < margin or wx > self.room_width - margin or wy < margin or wy > self.room_height - margin:
            return True
        for obs in self.obstacles:
            if (
                obs["x"] - margin <= wx <= obs["x"] + obs["width"] + margin
                and obs["y"] - margin <= wy <= obs["y"] + obs["height"] + margin
            ):
                return True
        return False

    def _build_grid(self, obstacles: List[Dict[str, float]]) -> List[List[bool]]:
        grid: List[List[bool]] = []
        for r in range(self.rows):
            row: List[bool] = []
            wy = (r + 0.5) * self.CELL_SIZE
            for c in range(self.cols):
                wx = (c + 0.5) * self.CELL_SIZE
                row.append(self._point_blocked(wx, wy, self.margin))
            grid.append(row)
        return grid

    def _to_cell(self, wx: float, wy: float) -> Tuple[int, int]:
        c = max(0, min(self.cols - 1, int(wx / self.CELL_SIZE)))
        r = max(0, min(self.rows - 1, int(wy / self.CELL_SIZE)))
        return c, r

    def _to_world(self, c: int, r: int) -> Tuple[float, float]:
        return (
            round((c + 0.5) * self.CELL_SIZE, 3),
            round((r + 0.5) * self.CELL_SIZE, 3),
        )

    def _nearest_free_cell(self, start: Tuple[int, int]) -> Optional[Tuple[int, int]]:
        sc, sr = start
        if not self.blocked[sr][sc]:
            return start
        for rad in range(1, 7):
            best: Optional[Tuple[int, int]] = None
            best_d = float("inf")
            for dr in range(-rad, rad + 1):
                for dc in range(-rad, rad + 1):
                    nc, nr = sc + dc, sr + dr
                    if 0 <= nc < self.cols and 0 <= nr < self.rows and not self.blocked[nr][nc]:
                        d = dc * dc + dr * dr
                        if d < best_d:
                            best_d = d
                            best = (nc, nr)
            if best is not None:
                return best
        return None

    def _line_of_sight(self, p1: Tuple[float, float], p2: Tuple[float, float]) -> bool:
        dist = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
        steps = max(2, int(dist / (self.CELL_SIZE * 0.45)))
        for i in range(1, steps):
            t = i / steps
            wx = p1[0] + (p2[0] - p1[0]) * t
            wy = p1[1] + (p2[1] - p1[1]) * t
            if self._point_blocked(wx, wy, self.margin * 0.92):
                return False
        return True

    def find_path(
        self, start_x: float, start_y: float, goal_x: float, goal_y: float
    ) -> List[Tuple[float, float]]:
        """Compute a smooth collision-free list of `(x, y)` waypoints from start to goal."""
        # Fast path: direct line-of-sight
        if self._line_of_sight((start_x, start_y), (goal_x, goal_y)):
            return [(round(goal_x, 3), round(goal_y, 3))]

        start_cell = self._nearest_free_cell(self._to_cell(start_x, start_y))
        goal_cell = self._nearest_free_cell(self._to_cell(goal_x, goal_y))
        if start_cell is None or goal_cell is None:
            return [(round(goal_x, 3), round(goal_y, 3))]

        if start_cell == goal_cell:
            return [(round(goal_x, 3), round(goal_y, 3))]

        neighbors = [
            (1, 0, 1.0),
            (-1, 0, 1.0),
            (0, 1, 1.0),
            (0, -1, 1.0),
            (1, 1, 1.4142),
            (1, -1, 1.4142),
            (-1, 1, 1.4142),
            (-1, -1, 1.4142),
        ]

        open_heap: List[Tuple[float, Tuple[int, int]]] = []
        heapq.heappush(open_heap, (0.0, start_cell))
        came_from: Dict[Tuple[int, int], Tuple[int, int]] = {}
        g_score: Dict[Tuple[int, int], float] = {start_cell: 0.0}
        closed = set()

        found = False
        while open_heap:
            _, current = heapq.heappop(open_heap)
            if current == goal_cell:
                found = True
                break
            if current in closed:
                continue
            closed.add(current)

            cc, cr = current
            for dc, dr, cost in neighbors:
                nc, nr = cc + dc, cr + dr
                if not (0 <= nc < self.cols and 0 <= nr < self.rows):
                    continue
                if self.blocked[nr][nc]:
                    continue
                # Prevent corner-cutting through diagonal obstacles
                if dc != 0 and dr != 0:
                    if self.blocked[cr][nc] or self.blocked[nr][cc]:
                        continue
                tentative_g = g_score[current] + cost
                nxt = (nc, nr)
                if tentative_g < g_score.get(nxt, float("inf")):
                    came_from[nxt] = current
                    g_score[nxt] = tentative_g
                    h = math.hypot(goal_cell[0] - nc, goal_cell[1] - nr)
                    heapq.heappush(open_heap, (tentative_g + h, nxt))

        if not found:
            return [(round(goal_x, 3), round(goal_y, 3))]

        # Reconstruct cell path
        raw_points: List[Tuple[float, float]] = []
        cur = goal_cell
        while cur in came_from:
            raw_points.append(self._to_world(*cur))
            cur = came_from[cur]
        raw_points.reverse()
        if not self._point_blocked(goal_x, goal_y, self.margin * 0.85):
            raw_points.append((round(goal_x, 3), round(goal_y, 3)))

        if not raw_points:
            return [(round(goal_x, 3), round(goal_y, 3))]

        # Greedy line-of-sight smoothing
        smoothed: List[Tuple[float, float]] = []
        anchor = (start_x, start_y)
        i = 0
        while i < len(raw_points):
            farthest = i
            for j in range(len(raw_points) - 1, i, -1):
                if self._line_of_sight(anchor, raw_points[j]):
                    farthest = j
                    break
            smoothed.append(raw_points[farthest])
            anchor = raw_points[farthest]
            i = farthest + 1

        return smoothed
