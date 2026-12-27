# RoboOS 2.0 Core

A hardware-agnostic **Physical AI Operating System** where plain-English robot goals compile into deterministic **Behavior Trees** supervised by an immutable **Layer 0 Safety Kernel**, simulated in a 2D physics + 270° LiDAR + A* environment, and exported/deployed to **Arduino/ESP32 Serial**, **Raspberry Pi GPIO**, and **ROS 2**.

---

## Architecture Overview

```text
roboos-core/
├── backend/
│   ├── main.py                # FastAPI server, REST/WebSocket telemetry + RPC, MCP mount, ZIP export
│   ├── safety_kernel.py       # Layer 0 deterministic SafetyKernel, autonomous deadman watchdog & E-STOP
│   ├── sandbox.py             # AST Safety Sandbox + bounded tick execution & safe math/mul guards
│   ├── planner.py             # System 2 Deliberative Planner & Multi-LLM Router (Ollama / Cloud / Offline)
│   ├── behavior_tree.py       # Schema-validated 20-50 Hz Behavior Tree engine (System 1)
│   ├── policy_engine.py       # System 1 BT / VLA stub / Legacy AST script policy executor
│   ├── hardware_api.py        # Uniform RobotHAL / SensorHAL, RobotManifest loader & SafeRobotProxy
│   ├── hardware_drivers.py    # Unified SimDriver, ROS2BridgeDriver & EdgeGPIODriver (Serial / RPi)
│   ├── skill_registry.py      # `.roboskill` package manager, permission gate & tighten-only overrides
│   ├── eval_harness.py        # 5-room procedural Sim-Eval harness (`Hardware Ready` qualification)
│   ├── telemetry_recorder.py  # Episode JSONL telemetry recorder & 5s failure-replay healer support
│   ├── event_bus.py           # Topic pub/sub telemetry & safety diagnostics bus
│   ├── mcp_server.py          # Model Context Protocol (MCP) server resources & tools (`/mcp`)
│   ├── simulator.py           # 20 Hz 2D physics, AABB collisions, 270° LiDAR, charging dock & teleop
│   ├── pathfinder.py          # 2D occupancy-grid A* pathfinder with LOS smoothing
│   ├── maps.py                # Studio Lab, Smart Home, Warehouse, Open Arena + procedural eval rooms
│   └── presets.py             # Legacy preset compatibility shim backed by SkillRegistry
├── frontend/
│   ├── index.html             # Zero-build ES Module RoboOS 2.0 desktop shell
│   ├── styles.css             # Dark industrial OS window theme
│   └── src/
│       ├── main.js            # Desktop shell bootstrapper & WASD teleop
│       ├── api/ws_client.js   # WebSocket RPC & REST client
│       ├── components/        # `TopBar.js` (E-STOP, Watchdog LED, dock) & `WindowFrame.js`
│       └── apps/              # `CommandTerminal.js`, `ViewportApp.js`, `InspectorApp.js`, `HardwareManager.js`, `SkillStoreApp.js`
├── manifests/                 # YAML robot embodiment manifests (`dustbin_bot`, `security_rover`, `warehouse_amr`)
├── skills/                    # Installed `.roboskill` behavior packages (6 built-in skills)
├── scripts/
│   ├── hardware_test.py       # Serial/USB & virtual mock E-STOP + heartbeat (<100ms) verification CLI
│   └── run_benchmark.py       # Runs all installed `.roboskill` packages across 5 randomized rooms
├── tests/                     # `pytest` suite (safety, security red-team, BT, manifests, skills, flywheel, E2E)
├── .env.example               # Environment template (`ROBOOS_LLM_PROVIDER`, Ollama, Cloud keys, serial port)
├── requirements.txt
├── run.sh / run.bat           # One-command launchers (macOS/Linux & Windows)
├── BENCHMARK_REPORT.md        # Latest 5-room Sim-Eval benchmark results
└── SECURITY_AUDIT.md          # Red-team security audit & verification record
```

---

## Quick Start

### Windows
```bat
run.bat
```

### macOS / Linux
```bash
chmod +x run.sh
./run.sh
```

Both launchers create `.venv`, install `requirements.txt`, start FastAPI + Uvicorn at `http://127.0.0.1:8000`, and open the zero-build ES Module desktop shell.

---

## Configuration (`.env.example`)

Copy `.env.example` to `.env` to configure LLM routing and serial defaults:
- **Default offline-ready setup:** `ROBOOS_LLM_PROVIDER=ollama` (`OLLAMA_MODEL=qwen2.5-coder:7b`) with `ROBOOS_OFFLINE_FALLBACK=true`.
- When Ollama or cloud APIs (`deepseek`, `gemini`, `openai`) are offline/unreachable, System 2 seamlessly falls back to the built-in compositional Behavior Tree compiler.

---

## Safety & Deployment Verification

### Run Automated Test Suite
```bash
pytest -v
```

### Verify Serial/USB Hardware & E-STOP Latency (`< 100 ms`)
Uses a connected MCU over USB/Serial or automatically falls back to a virtual mock serial port when no board is attached:
```bash
python scripts/hardware_test.py
```

### Run Multi-Room `.roboskill` Benchmarks
Evaluates all installed `.roboskill` packages across 5 randomized rooms and writes `BENCHMARK_REPORT.md`:
```bash
python scripts/run_benchmark.py
```
