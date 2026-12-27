"""
RoboOS Telemetry Episode Recorder & Failure-Window Extractor
============================================================
Records robot episodes into LeRobot-compatible Parquet (via optional `pyarrow`)
with automatic JSONL fallback under `data/episodes/`, tagging human-in-the-loop
teleop overrides and SafetyKernel interventions for failure replay & training.
"""

from __future__ import annotations

import json
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional

from .event_bus import TOPIC_TELEMETRY_EPISODE, EventBus, event_bus as default_event_bus
from .safety_kernel import ActuatorCommand, SafetyDecision

try:
    import pyarrow as pa  # type: ignore
    import pyarrow.parquet as pq  # type: ignore
except ImportError:
    pa = None  # type: ignore
    pq = None  # type: ignore


class TelemetryRecorder:
    """Records tick-level episode telemetry and extracts failure replay windows."""

    def __init__(
        self,
        episodes_dir: Optional[Path] = None,
        control_hz: float = 20.0,
        event_bus: Optional[EventBus] = None,
    ) -> None:
        root_dir = Path(__file__).resolve().parent.parent
        self.episodes_dir = Path(episodes_dir) if episodes_dir is not None else (root_dir / "data" / "episodes")
        self.control_hz = max(1.0, float(control_hz))
        self._event_bus = event_bus or default_event_bus

        self._active_episode_id: Optional[str] = None
        self._meta: Dict[str, Any] = {}
        self._rows: List[Dict[str, Any]] = []
        self._recent_window: Deque[Dict[str, Any]] = deque(maxlen=max(100, int(self.control_hz * 15.0)))
        self._last_finished_rows: List[Dict[str, Any]] = []

    @property
    def active_episode_id(self) -> Optional[str]:
        return self._active_episode_id

    @staticmethod
    def _extract_observation_state(sensor_frame: Dict[str, Any]) -> List[float]:
        pos = sensor_frame.get("position") or {}
        return [
            float(pos.get("x", 0.0)),
            float(pos.get("y", 0.0)),
            float(pos.get("heading", 0.0)),
            float(sensor_frame.get("battery", 100.0)),
            float(sensor_frame.get("bin_capacity", 0.0)),
            float(sensor_frame.get("distance_front", 5.5)),
            float(sensor_frame.get("distance_left", 5.5)),
            float(sensor_frame.get("distance_right", 5.5)),
            float(sensor_frame.get("distance_rear", 5.5)),
        ]

    def start_episode(self, robot_id: str, skill_id: str, prompt: str, map_id: str) -> str:
        episode_id = f"ep_{int(time.time())}_{uuid.uuid4().hex[:8]}"
        self._active_episode_id = episode_id
        self._meta = {
            "episode_id": episode_id,
            "robot_id": str(robot_id),
            "skill_id": str(skill_id),
            "prompt": str(prompt),
            "map_id": str(map_id),
            "started_ts_ns": time.time_ns(),
        }
        self._rows = []
        try:
            self._event_bus.publish_sync(
                TOPIC_TELEMETRY_EPISODE,
                {"event": "start", **self._meta},
                source="recorder",
            )
        except Exception:
            pass
        return episode_id

    def record_tick(
        self,
        sensor_frame: Dict[str, Any],
        bt_trace: Dict[str, Any],
        raw_cmd: ActuatorCommand,
        safe_decision: SafetyDecision,
        human_override: bool = False,
    ) -> None:
        if self._active_episode_id is None:
            self.start_episode(
                robot_id="unknown-robot",
                skill_id="ad-hoc",
                prompt="",
                map_id="studio_lab",
            )

        ts_ns = int(safe_decision.safe_command.timestamp_ns or time.monotonic_ns())
        safe_cmd = safe_decision.safe_command
        interventions = [
            {"code": i.code, "detail": i.detail, "timestamp_ns": i.timestamp_ns}
            for i in safe_decision.interventions
        ]

        row: Dict[str, Any] = {
            "timestamp_ns": ts_ns,
            "episode_id": self._active_episode_id,
            "frame_index": len(self._rows),
            "robot_id": self._meta.get("robot_id", ""),
            "skill_id": self._meta.get("skill_id", ""),
            "map_id": self._meta.get("map_id", ""),
            "observation.state": self._extract_observation_state(sensor_frame),
            "action": [
                float(safe_cmd.linear_speed_norm),
                float(safe_cmd.turn_deg),
                1.0 if safe_cmd.collect_item else 0.0,
            ],
            "raw_action": [
                float(raw_cmd.linear_speed_norm),
                float(raw_cmd.turn_deg),
                1.0 if raw_cmd.collect_item else 0.0,
            ],
            "safety_intervention": interventions,
            "safety_allowed": bool(safe_decision.allowed),
            "human_override": bool(human_override),
            "bt_trace": dict(bt_trace or {}),
            "sensor_summary": {
                "distance_front": sensor_frame.get("distance_front"),
                "battery": sensor_frame.get("battery"),
                "position": sensor_frame.get("position"),
            },
        }
        self._rows.append(row)
        self._recent_window.append(row)

    def finish_episode(self, outcome: str) -> Path:
        if self._active_episode_id is None:
            self.start_episode("unknown-robot", "ad-hoc", "", "studio_lab")
        assert self._active_episode_id is not None

        self.episodes_dir.mkdir(parents=True, exist_ok=True)
        ep_id = self._active_episode_id

        finalized_rows: List[Dict[str, Any]] = []
        for row in self._rows:
            finalized_rows.append({**row, "outcome": str(outcome)})

        if pa is not None and pq is not None:
            out_path = self.episodes_dir / f"{ep_id}.parquet"
            table_data = {
                "timestamp_ns": [r["timestamp_ns"] for r in finalized_rows],
                "episode_id": [r["episode_id"] for r in finalized_rows],
                "frame_index": [r["frame_index"] for r in finalized_rows],
                "robot_id": [r["robot_id"] for r in finalized_rows],
                "skill_id": [r["skill_id"] for r in finalized_rows],
                "map_id": [r["map_id"] for r in finalized_rows],
                "observation.state": [r["observation.state"] for r in finalized_rows],
                "action": [r["action"] for r in finalized_rows],
                "raw_action": [r["raw_action"] for r in finalized_rows],
                "safety_intervention": [json.dumps(r["safety_intervention"]) for r in finalized_rows],
                "safety_allowed": [r["safety_allowed"] for r in finalized_rows],
                "human_override": [r["human_override"] for r in finalized_rows],
                "bt_trace": [json.dumps(r["bt_trace"]) for r in finalized_rows],
                "outcome": [r["outcome"] for r in finalized_rows],
            }
            table = pa.table(table_data)
            pq.write_table(table, out_path)
        else:
            out_path = self.episodes_dir / f"{ep_id}.jsonl"
            lines = [json.dumps(r) for r in finalized_rows]
            out_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")

        self._last_finished_rows = list(finalized_rows)
        human_count = sum(1 for r in finalized_rows if r["human_override"])
        safety_count = sum(len(r["safety_intervention"]) for r in finalized_rows)

        try:
            self._event_bus.publish_sync(
                TOPIC_TELEMETRY_EPISODE,
                {
                    "event": "finish",
                    "episode_id": ep_id,
                    "outcome": outcome,
                    "row_count": len(finalized_rows),
                    "human_overrides": human_count,
                    "safety_interventions": safety_count,
                    "path": str(out_path),
                },
                source="recorder",
            )
        except Exception:
            pass

        self._active_episode_id = None
        self._meta = {}
        self._rows = []
        return out_path

    def get_failure_window(self, seconds: float = 5.0) -> List[Dict[str, Any]]:
        """Return up to the last `seconds` of telemetry frames for failure diagnosis."""
        source_rows = self._rows if self._rows else (
            list(self._recent_window) if self._recent_window else self._last_finished_rows
        )
        if not source_rows:
            return []

        max_frames = max(1, int(round(max(0.1, float(seconds)) * self.control_hz)))
        latest_ts = int(source_rows[-1].get("timestamp_ns", 0))
        cutoff_ns = latest_ts - int(float(seconds) * 1_000_000_000)

        window = [r for r in source_rows if int(r.get("timestamp_ns", 0)) >= cutoff_ns]
        if not window:
            window = source_rows[-max_frames:]
        elif len(window) > max_frames:
            window = window[-max_frames:]
        return [dict(r) for r in window]

    def archive_heal_event(
        self,
        failure_window: List[Dict[str, Any]],
        original_bt: Dict[str, Any],
        patched_bt: Dict[str, Any],
        diagnosis: str,
    ) -> Path:
        """Archive failure window + patched Behavior Tree into `data/episodes/heals/`."""
        heals_dir = self.episodes_dir / "heals"
        heals_dir.mkdir(parents=True, exist_ok=True)
        heal_id = f"heal_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        out_path = heals_dir / f"{heal_id}.json"
        record = {
            "heal_id": heal_id,
            "timestamp_ns": time.time_ns(),
            "diagnosis": diagnosis,
            "window_frames": len(failure_window),
            "failure_window": failure_window,
            "original_bt": original_bt,
            "patched_bt": patched_bt,
        }
        out_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        return out_path

    def list_episodes(self, limit: int = 50) -> List[Dict[str, Any]]:
        """List persisted Parquet/JSONL episodes under `self.episodes_dir`."""
        if not self.episodes_dir.exists():
            return []

        files = sorted(
            [
                p
                for p in self.episodes_dir.iterdir()
                if p.is_file() and p.suffix in (".jsonl", ".parquet")
            ],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )[: max(1, limit)]

        summaries: List[Dict[str, Any]] = []
        for path in files:
            if path.suffix == ".jsonl":
                raw_lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
                rows = [json.loads(ln) for ln in raw_lines]
                first = rows[0] if rows else {}
                summaries.append(
                    {
                        "episode_id": first.get("episode_id", path.stem),
                        "format": "jsonl",
                        "path": str(path),
                        "rows": len(rows),
                        "robot_id": first.get("robot_id", ""),
                        "skill_id": first.get("skill_id", ""),
                        "map_id": first.get("map_id", ""),
                        "outcome": first.get("outcome", "unknown"),
                        "human_overrides": sum(1 for r in rows if r.get("human_override")),
                        "safety_interventions": sum(len(r.get("safety_intervention") or []) for r in rows),
                    }
                )
            elif path.suffix == ".parquet" and pq is not None:
                tbl = pq.read_table(path)
                d = tbl.to_pydict()
                n_rows = tbl.num_rows
                summaries.append(
                    {
                        "episode_id": (d.get("episode_id") or [path.stem])[0],
                        "format": "parquet",
                        "path": str(path),
                        "rows": n_rows,
                        "robot_id": (d.get("robot_id") or [""])[0],
                        "skill_id": (d.get("skill_id") or [""])[0],
                        "map_id": (d.get("map_id") or [""])[0],
                        "outcome": (d.get("outcome") or ["unknown"])[0],
                        "human_overrides": sum(1 for x in (d.get("human_override") or []) if x),
                        "safety_interventions": sum(
                            len(json.loads(x)) if isinstance(x, str) else len(x)
                            for x in (d.get("safety_intervention") or [])
                        ),
                    }
                )
        return summaries
