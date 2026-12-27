# RoboOS 2.0 — System Architecture Specification

> Foundational, hardware-agnostic Physical AI Operating System ("Windows for Robotics") upgraded from `roboos-core` v0.2.

---

## 1. Updated Repository Layout

```text
roboos-core/
├── ARCHITECTURE.md
├── ROADMAP.md
├── README.md
├── requirements.txt
├── .env.example
├── run.sh                              # One-command macOS/Linux launcher
├── run.bat                             # One-command Windows launcher
├── manifests/                          # Built-in robot embodiment manifests (URDF-compatible YAML)
│   ├── dustbin_bot.yaml                # Differential-drive wheeled dustbin w/ LiDAR + intake
│   ├── security_rover.yaml             # Differential-drive patrol rover w/ RGB-D + siren LED
│   └── warehouse_amr.yaml              # Heavy mecanum AMR w/ 360° LiDAR + payload lift
├── skills/                             # Versioned .roboskill packages (replaces hardcoded presets.py)
│   ├── portable-dustbin/
│   │   ├── skill.yaml
│   │   ├── behavior_tree.json
│   │   └── tests/test_skill.json
│   ├── autonomous-sweeper/
│   ├── perimeter-guard/
│   ├── auto-dock-rover/
│   ├── square-patrol/
│   └── proximity-sentry/
├── data/                               # Runtime artifacts (gitignored)
│   ├── episodes/                       # LeRobot-compatible Parquet/JSONL telemetry recordings
│   └── eval_reports/                   # Automated 5-room Sim-Eval benchmark outputs
├── backend/
│   ├── __init__.py
│   ├── main.py                         # FastAPI app, REST/WS API, mounted MCPServer, OS lifecycle
│   ├── event_bus.py                    # Async pub/sub Event Bus (ROS 2 / Zenoh topic-compatible)
│   ├── safety_kernel.py                # Layer 0: Deterministic Safety Supervisor & E-STOP Watchdog
│   ├── policy_engine.py                # System 1 (20–50 Hz): BT executor, Nav/PID, VLA/SmolVLA hook
│   ├── behavior_tree.py                # Behavior Tree schema models, validator, and tick engine
│   ├── planner.py                      # System 2 (0.5–2 Hz): Multi-LLM Router, manifest check, BT compiler
│   ├── mcp_server.py                   # MCP Python SDK v2 server exposing safe robot tools/resources
│   ├── hardware_api.py                 # Upgraded RobotHAL, SensorHAL, RobotManifest, SafeRobotProxy
│   ├── hardware_drivers.py             # SimDriver, ROS2BridgeDriver, EdgeGPIODriver + create_driver()
│   ├── skill_registry.py               # .roboskill loader, installer, verifier, permission gate
│   ├── telemetry_recorder.py           # Episode recorder (LeRobot Parquet + JSONL fallback) & self-healer
│   ├── eval_harness.py                 # 5-room randomized Sim-Eval benchmark runner
│   ├── sandbox.py                      # Hardened AST sandbox (for optional custom .roboskill hooks)
│   ├── simulator.py                    # Upgraded physics sim (20–50 Hz capable, cached A*, manifest-aware)
│   ├── pathfinder.py                   # 2D occupancy-grid A* pathfinder with LOS smoothing
│   ├── maps.py                         # Built-in rooms + procedural randomized room generator
│   ├── ai_translator.py                # Thin backward-compatibility shim delegating to planner.py
│   └── presets.py                      # Thin backward-compatibility shim reading from SkillRegistry
├── frontend/                           # Modular OS Desktop Shell (zero-build ES Modules or Vite-ready)
│   ├── index.html                      # OS Shell entry point
│   ├── styles.css                      # Industrial dark OS desktop & dockable window styling
│   └── src/
│       ├── main.js                     # OS Shell bootstrap, window manager, state store
│       ├── api/ws_client.js            # Typed WebSocket + REST RPC client with reconnect
│       ├── apps/
│       │   ├── CommandTerminal.js      # Natural language -> live BT preview + LLM provider selector
│       │   ├── ViewportApp.js          # High-FPS 2.5D/Canvas viewport, LiDAR, A*, joystick teleop
│       │   ├── InspectorApp.js         # Live Behavior Tree node highlighter + code/trace inspector
│       │   ├── HardwareManager.js      # Swap robot_manifest.yaml bodies & inspect safety limits
│       │   └── SkillStoreApp.js        # .roboskill browser, permission prompt modal, 5-room Eval runner
│       └── components/
│           ├── TopBar.js               # Status bar (State, E-STOP, Watchdog, Active Model, Speed)
│           └── WindowFrame.js          # Draggable/dockable OS app window frame
├── scripts/
│   ├── hardware_test.py                # CLI hardware + mock-serial heartbeat & <100ms E-STOP test
│   └── run_benchmark.py                # CLI Sim-Eval benchmark runner -> BENCHMARK_REPORT.md
└── tests/
    ├── test_roboos.py                  # Backward-compatible integration tests
    ├── test_safety_kernel.py           # Phase 1: Safety clamps, obstacle E-STOP, watchdog, sandbox
    ├── test_behavior_tree.py           # Phase 1: BT execution, System 1/2 separation, MCP tools
    ├── test_hardware_manifest.py       # Phase 2: Capability rejection ("climb stairs"), 3 drivers
    ├── test_skill_registry.py          # Phase 3: .roboskill lifecycle, permissions, migration
    ├── test_flywheel_eval.py           # Phase 4: Telemetry Parquet/JSONL, failure replay, 5-room eval
    └── test_security.py                # Stage 3: Red-team regression tests
```

---

## 2. Current Codebase Bug & Vulnerability Register (v0.2 Baseline)

All bugs below MUST be resolved during Phases 1–3:

| ID | Severity | File | Defect | Required Fix |
|---|---|---|---|---|
| **BUG-01** | `CRITICAL` | `backend/sandbox.py`, `backend/hardware_api.py` | AST sandbox only blocks `__dunder__` identifiers. Scripts can escape via `"{0.__init__.__globals__}".format(robot.stop)` or directly mutate `robot._sim` (single-underscore private attribute). | Block `format`/`format_map`, block ALL leading-underscore attribute access (`node.attr.startswith("_")`), and wrap actuators in `SafeRobotProxy` exposing an explicit allowlist of methods only. |
| **BUG-02** | `CRITICAL` | `backend/sandbox.py` | Module-level `exec(compiled, namespace, namespace)` runs with no step/time guard; single-line memory/CPU bombs (`10**(10**8)`) bypass `event == "line"` tracing; `ast.walk` accepts nested `def run_step`. | Enforce top-level `run_step` check, block `ast.Pow` with large exponents / `ast.ClassDef` / `ast.AsyncFunctionDef`, trace compile-time `exec` with strict budget, and cap memory/wall-clock execution (`<= 15 ms/tick`). |
| **BUG-03** | `CRITICAL` | `backend/hardware_api.py`, `backend/simulator.py` | No Layer 0 Safety Kernel. AI scripts can call `robot.turn(180)` repeatedly in one tick, pass `NaN`/`Inf` coordinates to corrupt pose permanently, or drive straight into walls/obstacles at max speed. | Route every actuator command through `SafetyKernel.filter_command()`, rejecting `NaN`/`Inf`, clamping linear/angular velocities to manifest limits, enforcing min-obstacle stop distance, battery-dock override, and 500 ms Watchdog E-STOP. |
| **BUG-04** | `HIGH` | `backend/hardware_drivers.py` | Docstring documents `create_hal_pair()` which does not exist; `ROS2SensorHAL._scan` is never populated; `/odom` is never subscribed; `_on_scan` uses hardcoded array indices; physical drivers have no heartbeat watchdog. | Implement `create_driver()` factory, proper `angle_min`/`angle_increment` LiDAR decoding, `/odom` subscription, and serial JSON heartbeat protocol with automatic MCU E-STOP timeout. |
| **BUG-05** | `HIGH` | `backend/main.py` | Unsynchronized global `sim` mutated by HTTP, WebSocket, and `_simulation_loop`; synchronous `sim.step()` blocks the asyncio loop; malformed WS JSON values crash connections silently (`except Exception: pass`). | Guard state mutations with `asyncio.Lock`, validate WS payloads with Pydantic schemas returning structured error frames, and offload heavy planning/sim steps cleanly. |
| **BUG-06** | `MEDIUM` | `backend/ai_translator.py` | `translate_idea` swallows all Ollama errors silently; `_extract_battery_threshold` triggers on `"dock"` causing `"Go to dock"` to emit an unwanted `< 25%` auto-dock guard. | Emit structured provider diagnostics/fallback reasons on Event Bus and replace ad-hoc regex codegen with `planner.py` structured Behavior Tree synthesis. |
| **BUG-07** | `MEDIUM` | `backend/simulator.py` | `is_docked` is stale after `move_robot()` until next step; A* pathfinder recalculates from scratch on every tick even when goal & obstacles are unchanged. | Recompute `is_docked` inside `_update_sensors()` and cache A* paths with goal-delta & obstacle-version invalidation. |
| **BUG-08** | `LOW` | `backend/main.py` | `control_robot` `"step"` branch has redundant `if prev != "IDLE"` logic; `/api/export-bundle` omits ROS 2 driver and Safety Kernel wrapper. | Clean up state machine transitions and include `safety_kernel.py` + `robot_manifest.yaml` in exported hardware bundles. |

---

## 3. Three-Layer OS Kernel & Concurrency Model

```text
+-------------------------------------------------------------------------+
| SYSTEM 2 — DELIBERATIVE PLANNER & MCP SERVER (Slow Loop: 0.5 – 2 Hz)    |
|  • Multi-LLM Router (Ollama local | DeepSeek | Gemini | OpenAI | Mock)  |
|  • Reads active robot_manifest.yaml -> validates capability feasibility |
|  • Compiles Natural Language -> Behavior Tree JSON (or patches on fail) |
|  • Exposes MCPServer (/mcp) for external AI agents                      |
+------------------------------------+------------------------------------+
                                     | Event Bus: /roboos/planner/bt_update
                                     v
+-------------------------------------------------------------------------+
| SYSTEM 1 — REAL-TIME POLICY & CONTROL ENGINE (Fast Loop: 20 – 50 Hz)    |
|  • Deterministic Behavior Tree Executor (zero LLM latency in loop)      |
|  • Pluggable PolicyEngine: Classical (A*/PID) OR VLA (SmolVLA / ONNX)   |
|  • Emits raw ActuatorCommand(linear_mps, angular_rad_s, intake, led)    |
+------------------------------------+------------------------------------+
                                     | Event Bus: /roboos/control/cmd_raw
                                     v
+-------------------------------------------------------------------------+
| LAYER 0 — DETERMINISTIC SAFETY KERNEL (Non-Bypassable Supervisor)       |
|  • Lives OUTSIDE sandbox; cannot be edited/disabled by LLM or skills    |
|  • Rejects NaN/Inf, clamps linear/angular velocity & acceleration       |
|  • Min-obstacle emergency brake, geofence, low-battery dock override    |
|  • 500ms Watchdog timer & Hardware E-STOP latch                         |
+------------------------------------+------------------------------------+
                                     | Event Bus: /roboos/control/cmd_safe
                                     v
+-------------------------------------------------------------------------+
| HARDWARE ABSTRACTION LAYER (HAL) + DRIVERS                              |
|  • SimDriver | ROS2BridgeDriver (Jazzy/Lyrical + Zenoh) | EdgeGPIODriver|
+-------------------------------------------------------------------------+
```

---

## 4. Strict Data Schemas (JSON & YAML)

### 4.1 Event Bus Message Envelope (ROS 2 / Zenoh Compatible)

Topics follow ROS 2 / Zenoh key-expression syntax (`/roboos/<domain>/<topic>`):
- `/roboos/sensors/state` — `SensorFrame` (20–50 Hz)
- `/roboos/planner/bt_update` — compiled Behavior Tree update (0.5–2 Hz)
- `/roboos/control/cmd_raw` — System 1 desired `ActuatorCommand`
- `/roboos/control/cmd_safe` — Layer 0 filtered `ActuatorCommand`
- `/roboos/safety/event` — safety clamp, obstacle brake, watchdog, or E-STOP alert
- `/roboos/telemetry/episode` — episode start/stop/override events

```json
{
  "$schema": "[https://json-schema.org/draft/2020-12/schema](https://json-schema.org/draft/2020-12/schema)",
  "title": "EventEnvelope",
  "type": "object",
  "required": ["id", "topic", "timestamp_ns", "source", "payload"],
  "properties": {
    "id": { "type": "string", "description": "UUIDv4 message identifier" },
    "topic": { "type": "string", "pattern": "^/roboos/[a-z0-9_]+/[a-z0-9_]+$" },
    "timestamp_ns": { "type": "integer", "minimum": 0 },
    "source": { "type": "string", "enum": ["planner", "policy", "safety_kernel", "driver", "mcp", "teleop", "recorder", "system"] },
    "seq": { "type": "integer", "minimum": 0 },
    "payload": { "type": "object" }
  }
}
```

### 4.2 Behavior Tree (BT) JSON Schema

Every System 2 plan compiles to a deterministic tree executed at 20–50 Hz by System 1. Each node tick returns `SUCCESS`, `FAILURE`, or `RUNNING`.

```json
{
  "$schema": "[https://json-schema.org/draft/2020-12/schema](https://json-schema.org/draft/2020-12/schema)",
  "title": "BehaviorTreeDocument",
  "type": "object",
  "required": ["schema_version", "id", "name", "required_capabilities", "root"],
  "properties": {
    "schema_version": { "const": "2.0" },
    "id": { "type": "string" },
    "name": { "type": "string" },
    "description": { "type": "string" },
    "required_capabilities": {
      "type": "array",
      "items": { "type": "string" }
    },
    "blackboard_defaults": { "type": "object" },
    "root": { "$ref": "#/$defs/BTNode" }
  },
  "$defs": {
    "BTNode": {
      "type": "object",
      "required": ["id", "type"],
      "properties": {
        "id": { "type": "string" },
        "type": {
          "type": "string",
          "enum": ["Selector", "Sequence", "Parallel", "Inverter", "Cooldown", "Condition", "Action", "VLAPolicy", "ScriptHook"]
        },
        "name": { "type": "string" },
        "condition": {
          "type": "string",
          "enum": [
            "battery_below", "is_docked", "bin_full", "trash_detected",
            "trash_within_pickup", "user_detected", "user_distance_gt",
            "user_distance_lt", "user_in_restricted_zone", "obstacle_front_lt",
            "at_waypoint", "blackboard_flag"
          ]
        },
        "action": {
          "type": "string",
          "enum": [
            "navigate_to_target", "navigate_to_dock", "navigate_to_waypoint",
            "follow_user", "collect_item", "stop", "move_forward", "turn",
            "set_led", "say", "log", "patrol_perimeter", "patrol_polygon",
            "explore_avoid", "sentry_watch"
          ]
        },
        "params": { "type": "object", "default": {} },
        "policy_id": { "type": "string", "description": "Used when type == VLAPolicy (e.g., lerobot/smolvla_base)" },
        "script_ref": { "type": "string", "description": "Relative hook file inside .roboskill when type == ScriptHook" },
        "cooldown_s": { "type": "number", "minimum": 0 },
        "children": {
          "type": "array",
          "items": { "$ref": "#/$defs/BTNode" }
        }
      }
    }
  }
}
```

### 4.3 Robot Manifest Standard (`robot_manifest.yaml` — URDF-Compatible)

System 2 MUST validate every user request against `capabilities` and `actuators` before compiling a Behavior Tree.

```yaml
schema_version: "2.0"
robot_id: "dustbin-bot-v1"
name: "RoboOS Portable Dustbin"
description: "Indoor 2WD differential-drive autonomous dustbin with 270° LiDAR and vacuum intake."
urdf_ref: null                              # Optional path to .urdf / .mjcf mesh file

kinematics:
  type: "differential_drive"                # differential_drive | mecanum | quadruped | arm
  footprint_radius_m: 0.28
  wheel_base_m: 0.34
  max_climb_height_m: 0.015                 # Explicitly cannot climb stairs (> 0.15m)

capabilities:                               # Semantic capability tags checked by System 2
  - "planar_navigation"
  - "obstacle_avoidance"
  - "item_collection"
  - "user_tracking"
  - "auto_docking"
  - "status_led"
  - "speech_bubble"
  # Explicitly ABSENT: "stair_climbing", "aerial_flight", "heavy_lifting", "arm_manipulation"

sensors:
  - id: "lidar_2d"
    type: "lidar_2d"                        # lidar_2d | rgbd_camera | ultrasonic | imu | bin_weight | battery
    fov_deg: 270.0
    max_range_m: 5.5
    ros2_topic: "/scan"
  - id: "rear_sonar"
    type: "ultrasonic"
    max_range_m: 4.0
  - id: "bin_sensor"
    type: "bin_weight"
    max_items: 8
  - id: "battery_monitor"
    type: "battery"

actuators:
  - id: "base_wheels"
    type: "drive_base"
    ros2_topic: "/cmd_vel"
  - id: "vacuum_intake"
    type: "intake"
    pickup_radius_m: 0.72
  - id: "chassis_led"
    type: "rgb_led"

safety_limits:                              # Loaded directly into Layer 0 SafetyKernel (immutable to AI)
  max_linear_speed_mps: 2.25
  max_reverse_speed_mps: 1.0
  max_angular_speed_deg_s: 180.0
  max_turn_per_tick_deg: 35.0
  min_obstacle_stop_m: 0.22
  watchdog_timeout_ms: 500
  critical_battery_dock_pct: 10.0
  geofence_margin_m: 0.28
```

### 4.4 Skill Package Manifest (`.roboskill` / `skill.yaml`)

A `.roboskill` package is either an unpacked directory under `skills/<skill-id>/` or a zipped archive `<skill-id>-<version>.roboskill` containing `skill.yaml`, `behavior_tree.json`, optional `hooks/*.py`, and `tests/test_skill.json`.

```yaml
schema_version: "2.0"
id: "portable-dustbin"
name: "Portable Dustbin"
version: "1.0.0"
author: "roboos-core"
description: "Follows the User beacon at a safe 1.5m gap, detours for nearby trash, and auto-docks below 20% battery."
tags: ["cleaning", "following", "indoor"]

requirements:
  kinematics: ["differential_drive", "mecanum"]
  capabilities: ["planar_navigation", "item_collection", "user_tracking"]
  sensors: ["lidar_2d", "bin_weight", "battery"]
  actuators: ["drive_base", "intake"]

permissions:                                # Prompts user before first execution
  - "navigation"                            # navigation | intake | gripper | camera | audio | network
  - "intake"

safety_overrides:                           # Can only TIGHTEN (never loosen) robot_manifest.yaml limits
  max_linear_speed_mps: 1.8
  min_obstacle_stop_m: 0.30

entrypoint:
  behavior_tree: "behavior_tree.json"
  script_hook: null                         # Optional sandboxed Python hook path
```

### 4.5 MCP Server Tool & Resource Definitions (MCP Python SDK v2)

Mounted onto FastAPI via `mcp.server.MCPServer("RoboOS")` (Streamable HTTP at `/mcp` and `stdio` via CLI). All mutating MCP calls pass through `SafetyKernel` and capability validation.

| Kind | Identifier | Arguments | Returns | Safety Gate |
|---|---|---|---|---|
| **Resource** | `roboos://state/telemetry` | — | Live `SensorFrame` + robot pose + safety status JSON | Read-only |
| **Resource** | `roboos://state/manifest` | — | Active `robot_manifest.yaml` JSON | Read-only |
| **Resource** | `roboos://skills/installed` | — | List of installed `.roboskill` manifests + permission status | Read-only |
| **Tool** | `dispatch_goal` | `prompt: str`, `provider: Optional[str] = None` | `{accepted: bool, reason: str, behavior_tree: dict, missing_capabilities: list[str]}` | Capability check + BT schema validation |
| **Tool** | `run_skill` | `skill_id: str`, `grant_permissions: bool = False` | `{ok: bool, status: str, required_permissions: list[str]}` | Permission gate + manifest compatibility |
| **Tool** | `trigger_estop` | `reason: str` | `{estop_active: True, timestamp_ns: int}` | Layer 0 immediate latch |
| **Tool** | `clear_estop` | `operator_confirm: bool` | `{estop_active: bool}` | Requires explicit `operator_confirm=True` |
| **Tool** | `run_sim_eval` | `skill_id: str`, `num_rooms: int = 5` | `EvalSummary` (`success_rate`, `safety_violations`, `hardware_ready`) | Runs in isolated eval simulator |

---

## 5. Exact Python Interface Signatures

### 5.1 `backend/safety_kernel.py` (Layer 0)

```python
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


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

    def __init__(self, limits: SafetyLimits, control_hz: float = 20.0) -> None: ...
    def update_limits(self, manifest_limits: SafetyLimits, skill_tightening: Optional[Dict[str, float]] = None) -> None: ...
    def heartbeat(self, now_ns: Optional[int] = None) -> None: ...
    def trigger_estop(self, reason: str) -> None: ...
    def clear_estop(self, operator_confirm: bool = False) -> bool: ...
    @property
    def estop_active(self) -> bool: ...
    def check_watchdog(self, now_ns: Optional[int] = None) -> Optional[SafetyIntervention]: ...
    def filter_command(
        self,
        cmd: ActuatorCommand,
        sensor_frame: Dict[str, Any],
        now_ns: Optional[int] = None,
    ) -> SafetyDecision: ...
    def get_status(self) -> Dict[str, Any]: ...
```

### 5.2 `backend/policy_engine.py` (System 1)

```python
from __future__ import annotations
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .safety_kernel import ActuatorCommand


@dataclass
class PolicyTickResult:
    command: ActuatorCommand
    active_node_ids: List[str] = field(default_factory=list)
    node_statuses: Dict[str, str] = field(default_factory=dict)  # node_id -> SUCCESS|FAILURE|RUNNING
    policy_name: str = "behavior_tree"
    latency_ms: float = 0.0


class BasePolicy(ABC):
    """Pluggable System 1 real-time control policy (Classical BT/Nav or VLA/ONNX)."""

    @property
    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    def reset(self) -> None: ...

    @abstractmethod
    def select_action(self, sensor_frame: Dict[str, Any], blackboard: Dict[str, Any]) -> PolicyTickResult: ...


class BehaviorTreePolicy(BasePolicy):
    def __init__(self, bt_doc: Dict[str, Any], pathfinder_fn: Any = None, script_hook_fn: Any = None) -> None: ...
    @property
    def name(self) -> str: ...
    def reset(self) -> None: ...
    def select_action(self, sensor_frame: Dict[str, Any], blackboard: Dict[str, Any]) -> PolicyTickResult: ...


class VLAPolicyAdapter(BasePolicy):
    """Lazy-loading adapter for Hugging Face LeRobot / SmolVLA (lerobot/smolvla_base) or ONNX Runtime."""

    def __init__(self, model_id: str = "lerobot/smolvla_base", device: str = "cpu", async_chunking: bool = True) -> None: ...
    @property
    def name(self) -> str: ...
    def is_backend_available(self) -> bool: ...
    def reset(self) -> None: ...
    def select_action(self, sensor_frame: Dict[str, Any], blackboard: Dict[str, Any]) -> PolicyTickResult: ...


class PolicyEngine:
    """System 1 20–50 Hz coordinator switching seamlessly between BT, Legacy Script, and VLA policies."""

    def __init__(self, target_hz: float = 20.0) -> None: ...
    def load_behavior_tree(self, bt_doc: Dict[str, Any], pathfinder_fn: Any = None, script_hook_fn: Any = None) -> None: ...
    def load_legacy_script(self, sandboxed_fn: Any) -> None: ...
    def register_vla_policy(self, policy_id: str, adapter: VLAPolicyAdapter) -> None: ...
    def step(self, sensor_frame: Dict[str, Any], blackboard: Dict[str, Any]) -> PolicyTickResult: ...
    def get_active_trace(self) -> Dict[str, Any]: ...
```

### 5.3 `backend/hardware_api.py` (Upgraded HAL & Driver Contract)

```python
from __future__ import annotations
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .safety_kernel import ActuatorCommand, SafetyKernel, SafetyLimits


@dataclass
class RobotManifest:
    robot_id: str
    name: str
    description: str
    kinematics_type: str
    footprint_radius_m: float
    max_climb_height_m: float
    capabilities: List[str]
    sensors: List[Dict[str, Any]]
    actuators: List[Dict[str, Any]]
    safety_limits: SafetyLimits
    urdf_ref: Optional[str] = None

    @classmethod
    def from_yaml(cls, path: Path) -> "RobotManifest": ...
    def to_dict(self) -> Dict[str, Any]: ...
    def missing_capabilities(self, required: List[str]) -> List[str]: ...


class HardwareDriver(ABC):
    """Unified physical or simulated driver contract behind Layer 0 SafetyKernel."""

    @property
    @abstractmethod
    def driver_name(self) -> str: ...

    @abstractmethod
    def connect(self) -> None: ...

    @abstractmethod
    def disconnect(self) -> None: ...

    @abstractmethod
    def read_sensor_frame(self) -> Dict[str, Any]: ...

    @abstractmethod
    def apply_safe_command(self, cmd: ActuatorCommand) -> Dict[str, Any]: ...

    @abstractmethod
    def emergency_stop(self) -> None: ...

    @abstractmethod
    def ping_heartbeat(self) -> float:
        """Returns round-trip heartbeat latency in milliseconds."""


class SafeRobotProxy:
    """
    Restricted proxy passed to legacy/hook `run_step(robot, sensors)` scripts.
    Exposes ONLY public HAL methods; blocks `_sim` or driver reference access,
    and buffers intents into an ActuatorCommand filtered by SafetyKernel.
    """

    __slots__ = ("_buffer", "_log_cb", "_nav_cb", "_collect_cb")

    def move_forward(self, speed: float = 0.6) -> None: ...
    def turn(self, degrees: float) -> None: ...
    def stop(self) -> None: ...
    def move_toward(self, x: float, y: float, speed: float = 0.75) -> None: ...
    def navigate_to(self, x: float, y: float, speed: float = 0.75) -> None: ...
    def collect_item(self) -> bool: ...
    def set_led(self, color: str) -> None: ...
    def say(self, text: str) -> None: ...
    def log(self, message: str) -> None: ...
    def flush_command(self) -> ActuatorCommand: ...
```

*(Existing `RobotHAL` and `SensorHAL` ABCs remain intact for backward compatibility; `create_driver(driver_type: str, manifest: RobotManifest, **kwargs) -> HardwareDriver` in `backend/hardware_drivers.py` instantiates `SimDriver`, `ROS2BridgeDriver`, or `EdgeGPIODriver`.)*

### 5.4 `backend/skill_registry.py` (Skill Package Manager)

```python
from __future__ import annotations
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .hardware_api import RobotManifest


@dataclass
class SkillManifest:
    id: str
    name: str
    version: str
    author: str
    description: str
    tags: List[str]
    required_kinematics: List[str]
    required_capabilities: List[str]
    required_sensors: List[str]
    required_actuators: List[str]
    permissions: List[str]
    safety_overrides: Dict[str, float] = field(default_factory=dict)
    behavior_tree_file: str = "behavior_tree.json"
    script_hook_file: Optional[str] = None


@dataclass
class SkillVerificationResult:
    valid: bool
    compatible: bool
    missing_capabilities: List[str] = field(default_factory=list)
    missing_permissions: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)


class SkillRegistry:
    """Manages versioned .roboskill packages, compatibility checks, and permission grants."""

    def __init__(self, skills_dir: Path) -> None: ...
    def scan(self) -> List[SkillManifest]: ...
    def list_skills(self) -> List[Dict[str, Any]]: ...
    def get_skill(self, skill_id: str) -> Tuple[SkillManifest, Dict[str, Any], Optional[str]]: ...
    def verify_skill(
        self,
        skill_id: str,
        manifest: RobotManifest,
        granted_permissions: Optional[set[str]] = None,
    ) -> SkillVerificationResult: ...
    def grant_permissions(self, skill_id: str, permissions: List[str]) -> None: ...
    def revoke_permissions(self, skill_id: str) -> None: ...
    def install_package(self, archive_bytes: bytes, overwrite: bool = False) -> SkillManifest: ...
    def export_package(self, skill_id: str) -> bytes: ...
    def create_skill_from_bt(
        self,
        skill_id: str,
        name: str,
        description: str,
        bt_doc: Dict[str, Any],
        permissions: List[str],
        version: str = "1.0.0",
    ) -> SkillManifest: ...
```

### 5.5 Phase 4 Modules (`telemetry_recorder.py` & `eval_harness.py`)

```python
# backend/telemetry_recorder.py
class TelemetryRecorder:
    def start_episode(self, robot_id: str, skill_id: str, prompt: str, map_id: str) -> str: ...
    def record_tick(self, sensor_frame: Dict[str, Any], bt_trace: Dict[str, Any], raw_cmd: ActuatorCommand, safe_decision: SafetyDecision, human_override: bool = False) -> None: ...
    def finish_episode(self, outcome: str) -> Path: ...  # Writes LeRobot-compatible Parquet (or JSONL if pyarrow absent)
    def get_failure_window(self, seconds: float = 5.0) -> List[Dict[str, Any]]: ...

# backend/eval_harness.py
@dataclass
class EvalSummary:
    skill_id: str
    rooms_tested: int
    success_rate: float
    total_safety_violations: int
    avg_time_to_goal_s: float
    hardware_ready: bool                    # True iff success_rate >= 0.80 and total_safety_violations == 0
    scenario_results: List[Dict[str, Any]]

class SimEvalHarness:
    def evaluate_bt(self, bt_doc: Dict[str, Any], manifest: RobotManifest, skill_id: str = "custom", num_rooms: int = 5, seed: int = 42) -> EvalSummary: ...
```

---

## 6. Dependencies Update (`requirements.txt`)

Keep core install lightweight so RoboOS boots on any laptop CPU; heavy ML/hardware packages remain optional lazy imports:
- **Core:** `fastapi>=0.115.0`, `uvicorn[standard]>=0.32.0`, `pydantic>=2.9.0`, `httpx>=0.27.0`, `pyyaml>=6.0.2`, `pytest>=8.3.0`, `pytest-asyncio>=0.24.0`, `python-dotenv>=1.0.1`
- **Optional (graceful fallback if uninstalled):** `mcp>=2.0.0` (or internal JSON-RPC MCP shim fallback), `pyarrow>=17.0.0` (Parquet export; falls back to JSONL), `pyserial`, `lerobot` (`SmolVLA`), `rclpy`.
