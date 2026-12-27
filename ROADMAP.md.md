# RoboOS 2.0 — Implementation Roadmap & Quality Gates

Execute strictly **one phase at a time**. A phase is only marked COMPLETE when 100% of existing tests AND all new `pytest` assertions for that phase pass.

---

## Phase 1: Three-Layer OS Kernel (Safety Kernel, Behavior Trees, Multi-LLM Router & MCP) — **COMPLETE**

### Checklist
- [x] Update `requirements.txt` with `pyyaml`, `pytest`, `pytest-asyncio`, `python-dotenv` (and optional `mcp` / `pyarrow` handling).
- [x] Fix **BUG-01** & **BUG-02** in `backend/sandbox.py`: block `format`/`format_map`, block all leading-underscore attribute access (`_sim`, `__class__`), enforce top-level `run_step`, trace compile-time `exec`, and cap exponentiation/loop bombs.
- [x] Implement `backend/event_bus.py` with async pub/sub topics matching Section 4.1 (`/roboos/*`).
- [x] Implement `backend/safety_kernel.py` (Layer 0): `NaN`/`Inf` rejection, velocity/turn clamping, min-obstacle brake, critical battery dock override, 500 ms Watchdog timer, and non-bypassable E-STOP latch.
- [x] Implement `backend/behavior_tree.py` & `backend/policy_engine.py` (System 1 at 20–50 Hz): BT validator/runner (`Selector`, `Sequence`, `Condition`, `Action`, `VLAPolicy`), `VLAPolicyAdapter` stub/lazy hook for `lerobot/smolvla_base`, and legacy script compatibility wrapper.
- [x] Implement `backend/planner.py` (System 2 at 0.5–2 Hz): Multi-LLM Router (`ollama` | `deepseek` | `gemini` | `openai` | offline compositional BT compiler) emitting validated Behavior Tree JSON, fixing **BUG-06**.
- [x] Implement `backend/mcp_server.py` exposing MCP resources & tools (`dispatch_goal`, `run_skill`, `trigger_estop`, `clear_estop`, `run_sim_eval`) and mount on `backend/main.py`.
- [x] Refactor `backend/main.py` & `backend/simulator.py` to route ALL commands through `SafetyKernel`, add `asyncio.Lock` (**BUG-05**), fix stale `is_docked` and A* caching (**BUG-07**), and keep `backend/ai_translator.py` as a backward-compatible shim.

### Acceptance Criteria & Required `pytest` Assertions (`tests/test_safety_kernel.py`, `tests/test_behavior_tree.py`)
1. `test_sandbox_blocks_format_and_private_attr_escape`:
   - `validate_ast('def run_step(r, s): "{0.__class__}".format(r)')` -> `assert not res.valid`
   - `validate_ast('def run_step(r, s): r._sim.battery = 100')` -> `assert not res.valid`
   - Top-level infinite loop `while True: pass\ndef run_step(r, s): pass` aborts cleanly during `compile_sandboxed_script` without hanging.
2. `test_safety_kernel_clamps_and_blocks_nan`:
   - Command with `linear_speed_norm=999.0` is clamped to `<= 1.0` with intervention code `"VEL_CLAMPED"`.
   - Command with `turn_deg=500.0` is clamped to `<= limits.max_turn_per_tick_deg` with `"TURN_CLAMPED"`.
   - Command with `linear_speed_norm=float("nan")` is rejected (`linear_speed_norm == 0.0`, `"NAN_REJECTED"`).
3. `test_safety_kernel_obstacle_brake_and_watchdog`:
   - Forward command when `distance_front < limits.min_obstacle_stop_m` produces `safe_command.linear_speed_norm <= 0.0` and `"OBSTACLE_BRAKE"`.
   - Advancing clock by `> limits.watchdog_timeout_ms` without heartbeat triggers `"WATCHDOG_ESTOP"` and latches `estop_active == True`.
   - `clear_estop(operator_confirm=False)` keeps `estop_active == True`; `clear_estop(operator_confirm=True)` clears it.
4. `test_planner_emits_valid_behavior_tree_and_bt_ticks_at_20hz`:
   - `planner.plan("Be my portable dustbin and dock when battery < 15%")` returns a schema-valid Behavior Tree JSON.
   - `PolicyEngine` ticks the BT 100 times in `< 200 ms` total with zero network/LLM calls inside the fast loop.
5. `test_mcp_tools_enforce_safety_and_estop`:
   - Calling MCP `trigger_estop("test")` halts robot motion immediately; `dispatch_goal` returns structured JSON.
6. All existing tests in `tests/test_roboos.py` remain 100% green.

---

## Phase 2: Hardware Abstraction Layer & Robot Manifest Standard (The Driver Moat) — **COMPLETE**

### Checklist
- [x] Create `manifests/dustbin_bot.yaml`, `manifests/security_rover.yaml`, and `manifests/warehouse_amr.yaml` following Section 4.3.
- [x] Upgrade `backend/hardware_api.py` with `RobotManifest`, `HardwareDriver` ABC, and `SafeRobotProxy` (`__slots__`, zero access to underlying simulator/driver internals).
- [x] Wire `planner.py` to read active `RobotManifest` before generating any BT—reject impossible requests (e.g., *"climb the stairs"* or *"fly to the roof"* on a wheeled bot) with explicit missing capability feedback.
- [x] Upgrade `backend/hardware_drivers.py` (**BUG-04**): implement `SimDriver`, `ROS2BridgeDriver` (with proper `angle_min`/`angle_increment` LiDAR decoding and `/odom` handling), `EdgeGPIODriver` (Raspberry Pi / ESP32 Serial JSON protocol with heartbeat + auto-E-STOP timeout), and `create_driver()` factory.
- [x] Update `/api/export-bundle` (**BUG-08**) to include `safety_kernel.py`, `robot_manifest.yaml`, and ROS 2 + Serial + RPi runner options.
- [x] Add REST/WS endpoints `/api/manifests` and `/api/manifests/select` to hot-swap active robot embodiments.

### Acceptance Criteria & Required `pytest` Assertions (`tests/test_hardware_manifest.py`)
1. `test_manifest_loading_and_safety_sync`:
   - All 3 YAML manifests in `manifests/` parse cleanly into `RobotManifest` and update `SafetyKernel` limits on swap.
2. `test_planner_rejects_unsupported_capabilities`:
   - With `dustbin_bot.yaml` loaded, prompting `"Climb the stairs to the second floor"` returns `accepted == False` and `"stair_climbing"` in `missing_capabilities`.
   - Prompting `"Fly over the obstacles"` returns `accepted == False` and `"aerial_flight"` in `missing_capabilities`.
3. `test_safe_robot_proxy_hides_internals`:
   - `hasattr(proxy, "_sim")` is `False` (or inaccessible from sandboxed scripts) and calling `proxy.move_forward(5.0)` produces an `ActuatorCommand` that is subsequently clamped by `SafetyKernel`.
4. `test_drivers_factory_and_mock_serial_heartbeat`:
   - `create_driver("sim", manifest)` runs 50 ticks cleanly.
   - `EdgeGPIODriver` tested with an in-memory mock serial stream sends valid JSON heartbeat packets, measures latency `< 100 ms`, and triggers `emergency_stop()` when heartbeat times out.
   - `ROS2BridgeDriver` unit test with a mock ROS 2 node decodes a `0..2π` `LaserScan` into non-empty `lidar_scan` and updates pose from mock `Odometry`.

---

## Phase 3: `.roboskill` Package Manager & Permission System ("App Store" Foundation) — **COMPLETE**

### Checklist
- [x] Migrate all 6 behaviors from `backend/presets.py` into versioned `.roboskill` directories under `skills/` (`portable-dustbin`, `autonomous-sweeper`, `perimeter-guard`, `auto-dock-rover`, `square-patrol`, `proximity-sentry`), each with `skill.yaml`, `behavior_tree.json`, and `tests/test_skill.json`.
- [x] Implement `backend/skill_registry.py` supporting `scan`, `list_skills`, `verify_skill`, `grant_permissions`, `revoke_permissions`, `install_package`, `export_package`, and `create_skill_from_bt`.
- [x] Enforce **Permission Prompts** before executing any skill that declares ungranted permissions (`navigation`, `intake`, `camera`, `gripper`, `network`).
- [x] Enforce **Safety Tightening Only**: a skill's `safety_overrides` may reduce `max_linear_speed_mps` or increase `min_obstacle_stop_m`, never loosen manifest limits.
- [x] Convert `backend/presets.py` into a compatibility layer backed by `SkillRegistry` so old clients/tests keep working.
- [x] Expose REST endpoints: `GET /api/skills`, `POST /api/skills/{id}/run`, `POST /api/skills/{id}/permissions`, `POST /api/skills/install`, `GET /api/skills/{id}/export`.

### Acceptance Criteria & Required `pytest` Assertions (`tests/test_skill_registry.py`)
1. `test_all_migrated_skills_scan_and_validate`:
   - `SkillRegistry.scan()` finds all 6 built-in skills; every `behavior_tree.json` passes BT schema validation and runs 80+ ticks in `SimDriver`.
2. `test_permission_gate_blocks_ungranted_skill`:
   - Attempting to run `portable-dustbin` before granting `["navigation", "intake"]` returns `compatible=True`, `valid=False`, and `missing_permissions == ["navigation", "intake"]`.
   - After `grant_permissions("portable-dustbin", ["navigation", "intake"])`, `verify_skill` returns `valid=True`.
3. `test_skill_cannot_loosen_safety_limits`:
   - A skill specifying `safety_overrides: {max_linear_speed_mps: 99.0}` is rejected or strictly clamped to `manifest.safety_limits.max_linear_speed_mps`.
4. `test_skill_export_and_reinstall_roundtrip`:
   - `export_package("portable-dustbin")` produces a valid `.roboskill` zip archive that `install_package(...)` re-imports cleanly into a temporary registry directory.
5. `test_incompatible_skill_rejected_for_manifest`:
   - A skill requiring `capabilities: ["item_collection"]` is flagged `compatible=False` when verified against `security_rover.yaml` (which lacks `item_collection`).

---

## Phase 4: Data Flywheel, Failure-Replay Self-Healing & 5-Room Sim-Eval Harness — **COMPLETE**

### Checklist
- [x] Upgrade `backend/maps.py` with a deterministic seeded procedural room generator (`generate_eval_rooms(seed, count=5)`) varying obstacle layouts, moving human beacon paths, trash positions, and starting battery levels.
- [x] Implement `backend/telemetry_recorder.py`: record episodes (sensor frames, active BT node, raw vs. safe commands, safety interventions, human teleop overrides) into `data/episodes/` in LeRobot-compatible Parquet (with automatic JSONL fallback if `pyarrow` is not installed).
- [x] Implement **"Why Did It Fail?" Self-Healing Loop** inside `planner.py` + `telemetry_recorder.py`: when a safety stop or task timeout triggers, package the last 5 seconds of telemetry, ask System 2 to patch the BT, validate the patch, and archive the failure+fix episode.
- [x] Implement `backend/eval_harness.py` (`SimEvalHarness`) running any skill/BT across 5 randomized rooms and computing `success_rate`, `total_safety_violations`, `avg_time_to_goal_s`, and `hardware_ready` boolean.
- [x] Expose REST endpoints: `POST /api/eval/run`, `GET /api/episodes`, `POST /api/planner/heal`.

### Acceptance Criteria & Required `pytest` Assertions (`tests/test_flywheel_eval.py`)
1. `test_telemetry_recorder_persists_episode_with_human_override`:
   - Running 30 ticks including 5 `human_override=True` teleop ticks writes a non-empty `.parquet` or `.jsonl` file under `data/episodes/` with matching row count and required columns (`timestamp_ns`, `observation.state`, `action`, `safety_intervention`, `human_override`).
2. `test_failure_replay_extracts_5s_window_and_heals_bt`:
   - Simulating a repeated obstacle brake triggers `get_failure_window(5.0)` returning structured telemetry frames; invoking the self-healing planner produces a valid patched BT without crashing (works offline via fallback healer).
3. `test_sim_eval_harness_runs_5_randomized_rooms`:
   - `SimEvalHarness.evaluate_bt(...)` on `portable-dustbin` and `autonomous-sweeper` executes 5 distinct seeded rooms, returns 5 `scenario_results`, computes `0.0 <= success_rate <= 1.0`, and marks `hardware_ready=True` only when `success_rate >= 0.80` and `total_safety_violations == 0`.

---

## Phase 5: Modular OS Desktop Shell UI (Break Up 79.5 KB `frontend/app.js`) — **COMPLETE**

### Checklist
- [x] Replace monolithic `frontend/app.js` with modular ES Modules under `frontend/src/` (keeping zero-build compatibility so `run.bat` and `run.sh` continue to launch with one command and no Node.js build step required).
- [x] Build `WindowFrame.js` and `TopBar.js` (displaying System State, prominent red **E-STOP** button + Reset latch, Watchdog status LED, active LLM provider, active Robot Manifest, and Sim Speed).
- [x] Build the 5 dockable/toggleable OS apps:
  1. `CommandTerminal.js`: plain-English input, LLM provider picker, capability rejection banners, live Behavior Tree preview, and **"Heal Failure"** button.
  2. `ViewportApp.js`: high-FPS Canvas with 270° LiDAR fan, A* path, geofence/safety halo, manual WASD + on-screen joystick override (tagged as human-in-the-loop training data).
  3. `InspectorApp.js`: real-time Behavior Tree node tree with live green/amber/red status highlighting + raw JSON/code/HAL trace tabs.
  4. `HardwareManager.js`: switch between `dustbin_bot`, `security_rover`, `warehouse_amr`, inspect Layer 0 safety limits, and download upgraded hardware `.zip` bundle.
  5. `SkillStoreApp.js`: browse `.roboskill` packages, interactive Permission Prompt modal, import/export `.roboskill`, and one-click **Run 5-Room Sim-Eval** dashboard with `Hardware Ready` badge.
- [x] Ensure `backend/main.py` serves `frontend/src/` cleanly under `/static/src/...` and verify zero console errors on load.

### Acceptance Criteria & Required `pytest` Assertions (`tests/test_roboos.py`)
1. `test_frontend_modular_assets_served`:
   - `GET /` returns `200 OK` referencing `src/main.js` as `type="module"`.
   - `GET /static/src/main.js` and all 5 app module files under `/static/src/apps/` return `200 OK` with `application/javascript` / `text/javascript`.
   - Monolithic `frontend/app.js` is removed or replaced cleanly with no dead references.
2. `test_end_to_end_http_and_websocket_flow`:
   - Using FastAPI `TestClient`, verify `GET /api/status`, `GET /api/manifests`, `GET /api/skills`, `POST /api/generate`, `POST /api/eval/run`, and `/ws` telemetry frame containing `safety_status` and `bt_trace`.
3. Manual smoke test via `run.bat` / `run.sh`: OS desktop renders all 5 apps cleanly, E-STOP halts motion immediately, swapping robot manifest updates limits, and 5-room eval displays score badges.
