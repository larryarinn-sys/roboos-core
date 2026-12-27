"""
RoboOS Async Pub/Sub Event Bus (ROS 2 / Zenoh Topic-Compatible)
===============================================================
Provides structured message envelopes on `/roboos/<domain>/<topic>` channels
decoupling System 2 (Planner), System 1 (PolicyEngine), Layer 0 (SafetyKernel),
HAL drivers, MCP server, and telemetry recorders.
"""

from __future__ import annotations

import asyncio
import inspect
import re
import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Deque, Dict, List, Optional

TOPIC_PATTERN = re.compile(r"^/roboos/[a-z0-9_]+/[a-z0-9_]+$")

VALID_SOURCES = {
    "planner",
    "policy",
    "safety_kernel",
    "driver",
    "mcp",
    "teleop",
    "recorder",
    "system",
}

TOPIC_SENSORS_STATE = "/roboos/sensors/state"
TOPIC_PLANNER_BT_UPDATE = "/roboos/planner/bt_update"
TOPIC_PLANNER_DIAGNOSTICS = "/roboos/planner/diagnostics"
TOPIC_CONTROL_CMD_RAW = "/roboos/control/cmd_raw"
TOPIC_CONTROL_CMD_SAFE = "/roboos/control/cmd_safe"
TOPIC_SAFETY_EVENT = "/roboos/safety/event"
TOPIC_TELEMETRY_EPISODE = "/roboos/telemetry/episode"


@dataclass
class EventEnvelope:
    """Standard Event Bus message envelope matching Section 4.1 schema."""

    id: str
    topic: str
    timestamp_ns: int
    source: str
    seq: int
    payload: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class EventBus:
    """Lightweight async/sync pub-sub Event Bus with topic matching and history."""

    def __init__(self, history_size: int = 250) -> None:
        self._subscribers: Dict[str, tuple[str, Callable[[EventEnvelope], Any]]] = {}
        self._seq_by_topic: Dict[str, int] = {}
        self._history: Deque[EventEnvelope] = deque(maxlen=history_size)

    def _validate(self, topic: str, source: str) -> None:
        if not TOPIC_PATTERN.match(topic):
            raise ValueError(
                f"Invalid topic '{topic}'. Must match ^/roboos/[a-z0-9_]+/[a-z0-9_]+$"
            )
        if source not in VALID_SOURCES:
            raise ValueError(
                f"Invalid event source '{source}'. Must be one of {sorted(VALID_SOURCES)}"
            )

    @staticmethod
    def _matches(pattern: str, topic: str) -> bool:
        if pattern == topic or pattern == "/roboos/*":
            return True
        if pattern.endswith("/*"):
            prefix = pattern[:-1]
            return topic.startswith(prefix)
        return False

    def subscribe(self, topic_pattern: str, callback: Callable[[EventEnvelope], Any]) -> str:
        """Subscribe a sync or async callback to an exact topic or `/roboos/*` wildcard."""
        if not (
            TOPIC_PATTERN.match(topic_pattern)
            or topic_pattern == "/roboos/*"
            or re.match(r"^/roboos/[a-z0-9_]+/\*$", topic_pattern)
        ):
            raise ValueError(f"Invalid subscription topic pattern: '{topic_pattern}'")
        sub_id = uuid.uuid4().hex
        self._subscribers[sub_id] = (topic_pattern, callback)
        return sub_id

    def unsubscribe(self, sub_id: str) -> None:
        self._subscribers.pop(sub_id, None)

    def _make_envelope(
        self, topic: str, payload: Dict[str, Any], source: str
    ) -> EventEnvelope:
        self._validate(topic, source)
        seq = self._seq_by_topic.get(topic, 0)
        self._seq_by_topic[topic] = seq + 1
        env = EventEnvelope(
            id=str(uuid.uuid4()),
            topic=topic,
            timestamp_ns=time.time_ns(),
            source=source,
            seq=seq,
            payload=dict(payload),
        )
        self._history.append(env)
        return env

    async def publish(
        self, topic: str, payload: Dict[str, Any], source: str = "system"
    ) -> EventEnvelope:
        """Publish an event asynchronously, awaiting async subscribers."""
        env = self._make_envelope(topic, payload, source)
        for pattern, cb in list(self._subscribers.values()):
            if not self._matches(pattern, topic):
                continue
            try:
                res = cb(env)
                if inspect.isawaitable(res):
                    await res
            except Exception:
                pass
        return env

    def publish_sync(
        self, topic: str, payload: Dict[str, Any], source: str = "system"
    ) -> EventEnvelope:
        """
        Publish an event from synchronous code (e.g., 20 Hz simulator tick).
        Runs sync subscribers immediately and schedules async ones if a loop is active.
        """
        env = self._make_envelope(topic, payload, source)
        for pattern, cb in list(self._subscribers.values()):
            if not self._matches(pattern, topic):
                continue
            try:
                res = cb(env)
                if inspect.isawaitable(res):
                    try:
                        loop = asyncio.get_running_loop()
                        loop.create_task(res)
                    except RuntimeError:
                        # Close unawaited coroutine cleanly if no running event loop
                        if inspect.iscoroutine(res):
                            res.close()
            except Exception:
                pass
        return env

    def get_recent(
        self, topic: Optional[str] = None, limit: int = 50
    ) -> List[Dict[str, Any]]:
        items = list(self._history)
        if topic is not None:
            items = [e for e in items if self._matches(topic, e.topic)]
        return [e.to_dict() for e in items[-limit:]]

    def clear(self) -> None:
        self._history.clear()
        self._seq_by_topic.clear()


event_bus = EventBus()
