"""
RoboOS Core — FastAPI Backend & Real-Time WebSocket Server
==========================================================
Serves the RoboOS OS Shell frontend, exposes REST + WebSocket RPC endpoints
with asyncio.Lock state synchronization (BUG-05), Pydantic WebSocket validation,
mounted MCP Server (/mcp), Layer 0 SafetyKernel E-STOP endpoints, and Event Bus
diagnostics.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import mimetypes
import zipfile

mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/javascript", ".mjs")
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from fastapi import Body, FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from .ai_translator import check_ollama_status, explain_code
from .eval_harness import SimEvalHarness
from .event_bus import TOPIC_PLANNER_DIAGNOSTICS, event_bus
from .hardware_api import RobotManifest, discover_manifests
from .maps import get_map_list
from .mcp_server import RoboOSMCPServer, create_mcp_router
from .planner import planner
from .presets import PRESETS
from .sandbox import compile_sandboxed_script, validate_ast
from .simulator import RoomSimulator
from .skill_registry import SkillRegistry
from .telemetry_recorder import TelemetryRecorder

ROOT_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = ROOT_DIR / "frontend"
MANIFESTS_DIR = ROOT_DIR / "manifests"
SKILLS_DIR = ROOT_DIR / "skills"
EPISODES_DIR = ROOT_DIR / "data" / "episodes"
EVAL_REPORTS_DIR = ROOT_DIR / "data" / "eval_reports"

MANIFEST_CATALOG: Dict[str, RobotManifest] = discover_manifests(MANIFESTS_DIR)
_default_manifest_key = "dustbin_bot" if "dustbin_bot" in MANIFEST_CATALOG else next(iter(MANIFEST_CATALOG), "dustbin_bot")
_active_manifest_key: str = _default_manifest_key

skill_registry = SkillRegistry(SKILLS_DIR)
telemetry_recorder = TelemetryRecorder(episodes_dir=EPISODES_DIR, control_hz=RoomSimulator.BASE_HZ, event_bus=event_bus)
eval_harness = SimEvalHarness(reports_dir=EVAL_REPORTS_DIR)

sim = RoomSimulator(
    event_bus=event_bus,
    manifest=MANIFEST_CATALOG.get(_active_manifest_key),
    telemetry_recorder=telemetry_recorder,
)
_sim_lock = asyncio.Lock()
connected_clients: Set[WebSocket] = set()
_state_dirty = asyncio.Event()
_ws_rpc_pending: int = 0

mcp_server = RoboOSMCPServer(
    sim_getter=lambda: sim,
    planner=planner,
    event_bus=event_bus,
    sim_lock=_sim_lock,
    skill_registry=skill_registry,
    eval_harness=eval_harness,
)


def _load_script_into_sim(code: str, auto_log: bool = True) -> Dict[str, Any]:
    """Validate and load a Python control script into the simulator."""
    fn, val = compile_sandboxed_script(
        code, log_callback=lambda msg: sim.add_log("SCRIPT", msg)
    )
    if not val.valid or fn is None:
        sim.last_error = val.error
        if auto_log and val.error:
            sim.add_log("ERROR", val.error)
        _state_dirty.set()
        return {
            "valid": False,
            "error": val.error,
            "line": val.line,
            "col": val.col,
            "detected_apis": val.detected_apis,
            "warnings": val.warnings,
        }

    sim.load_script_fn(fn, code, val.detected_apis)
    if sim.state == "ERROR":
        sim.state = "IDLE"
    if auto_log:
        sim.add_log("SANDBOX", f"AST Sandbox OK ({len(val.detected_apis)} HAL APIs verified).")
    _state_dirty.set()
    return {
        "valid": True,
        "error": None,
        "line": None,
        "col": None,
        "detected_apis": val.detected_apis,
        "warnings": val.warnings,
    }


# Pre-load Preset #1 (Portable Dustbin) on boot
_load_script_into_sim(PRESETS[0]["code"], auto_log=False)
sim.add_log("SYS", "Loaded default preset: Portable Dustbin. Press Run, WASD Teleop, or type an idea.")


async def _broadcast_snapshot(snapshot: Optional[Dict[str, Any]] = None) -> None:
    if not connected_clients:
        return
    if snapshot is None:
        async with _sim_lock:
            snapshot = sim.get_snapshot()
    payload = json.dumps(snapshot)
    dead: List[WebSocket] = []
    for ws in list(connected_clients):
        try:
            await ws.send_text(payload)
        except Exception:
            dead.append(ws)
    for ws in dead:
        connected_clients.discard(ws)


async def _simulation_loop() -> None:
    """Background loop stepping physics at 20Hz * sim_speed and streaming telemetry."""
    idle_counter = 0
    while True:
        try:
            snapshot_to_send: Optional[Dict[str, Any]] = None
            sleep_s = 0.05

            async with _sim_lock:
                if sim.state == "RUNNING":
                    substeps = 2 if sim.sim_speed >= 4.0 else 1
                    effective_hz = (RoomSimulator.BASE_HZ * sim.sim_speed) / substeps
                    for _ in range(substeps):
                        if sim.state == "RUNNING":
                            sim.step()
                    snapshot_to_send = sim.get_snapshot()
                    _state_dirty.clear()
                    sleep_s = max(0.015, 1.0 / max(1.0, effective_hz))
                else:
                    if sim.state in ("IDLE", "PAUSED") and sim.auto_heartbeat and not sim.safety_kernel.estop_active:
                        sim.safety_kernel.heartbeat()
                    idle_counter += 1
                    if (_state_dirty.is_set() or idle_counter >= 10) and _ws_rpc_pending == 0:
                        _state_dirty.clear()
                        idle_counter = 0
                        snapshot_to_send = sim.get_snapshot()
                    sleep_s = 0.05

            if snapshot_to_send is not None:
                await _broadcast_snapshot(snapshot_to_send)

            await asyncio.sleep(sleep_s)
        except asyncio.CancelledError:
            break
        except Exception as exc:
            async with _sim_lock:
                sim.add_log("ERROR", f"Simulation loop exception: {exc}")
                sim.state = "ERROR"
                err_snap = sim.get_snapshot()
            await _broadcast_snapshot(err_snap)
            await asyncio.sleep(0.25)


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(_simulation_loop())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="RoboOS Core", version="2.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(create_mcp_router(mcp_server))

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


# ----------------------------------------------------------------------
# Request & WebSocket Pydantic Models
# ----------------------------------------------------------------------

class GenerateRequest(BaseModel):
    prompt: str
    model: Optional[str] = None
    provider: Optional[str] = None


class CodeRequest(BaseModel):
    code: str


class ControlRequest(BaseModel):
    action: str
    speed: Optional[float] = None
    map_id: Optional[str] = None
    code: Optional[str] = None
    throttle: Optional[float] = None
    steer: Optional[float] = None


class EstopRequest(BaseModel):
    active: bool = True
    reason: str = "Operator E-STOP"
    operator_confirm: bool = False


class ManifestSelectRequest(BaseModel):
    manifest_id: str


class SkillRunRequest(BaseModel):
    grant_permissions: bool = False


class SkillPermissionsRequest(BaseModel):
    permissions: List[str] = Field(default_factory=list)
    grant: bool = True


class EvalRunRequest(BaseModel):
    skill_id: Optional[str] = None
    behavior_tree: Optional[Dict[str, Any]] = None
    num_rooms: int = Field(default=5, ge=1, le=20)
    seed: int = 42


class HealRequest(BaseModel):
    behavior_tree: Optional[Dict[str, Any]] = None
    failure_window: Optional[List[Dict[str, Any]]] = None
    seconds: float = 5.0
    reason: str = ""
    provider: Optional[str] = None
    apply_to_sim: bool = True


class EnvironmentRequest(BaseModel):
    user_x: Optional[float] = None
    user_y: Optional[float] = None
    robot_x: Optional[float] = None
    robot_y: Optional[float] = None
    add_trash_x: Optional[float] = None
    add_trash_y: Optional[float] = None
    add_obstacle_x: Optional[float] = None
    add_obstacle_y: Optional[float] = None
    remove_obstacle_x: Optional[float] = None
    remove_obstacle_y: Optional[float] = None
    reset_room: bool = False


class WSMessage(BaseModel):
    action: str
    req_id: Optional[str] = None
    x: Optional[float] = None
    y: Optional[float] = None
    throttle: Optional[float] = None
    steer: Optional[float] = None
    speed: Optional[float] = None
    map_id: Optional[str] = None
    prompt: Optional[str] = None
    model: Optional[str] = None
    provider: Optional[str] = None
    code: Optional[str] = None
    control_action: Optional[str] = None
    reason: Optional[str] = None
    operator_confirm: Optional[bool] = None
    manifest_id: Optional[str] = None


def _resolve_manifest(manifest_id: str) -> Optional[tuple[str, RobotManifest]]:
    key_clean = manifest_id.strip().removesuffix(".yaml").removesuffix(".yml")
    if key_clean in MANIFEST_CATALOG:
        return key_clean, MANIFEST_CATALOG[key_clean]
    for k, m in MANIFEST_CATALOG.items():
        if m.robot_id == manifest_id.strip() or m.robot_id == key_clean:
            return k, m
    return None


def _serialize_manifest_list() -> List[Dict[str, Any]]:
    return [{"id": k, **m.to_dict()} for k, m in MANIFEST_CATALOG.items()]


# ----------------------------------------------------------------------
# HTTP Endpoints
# ----------------------------------------------------------------------

@app.api_route("/", methods=["GET", "HEAD"])
async def serve_index():
    index_path = FRONTEND_DIR / "index.html"
    if index_path.exists():
        return FileResponse(str(index_path))
    return JSONResponse({"error": "Frontend index.html not found"}, status_code=404)


@app.get("/api/status")
async def get_status() -> Dict[str, Any]:
    ollama = await check_ollama_status()
    async with _sim_lock:
        return {
            "system": "RoboOS Core v2.0",
            "robot_state": sim.state,
            "sim_speed": sim.sim_speed,
            "map_id": sim.map_id,
            "maps": get_map_list(),
            "ollama": ollama,
            "presets": PRESETS,
            "initial_code": sim.active_code,
            "detected_apis": sim.active_apis,
            "safety_status": sim.safety_kernel.get_status(),
            "behavior_tree": sim.active_bt,
            "active_manifest_id": _active_manifest_key,
            "manifest": sim.manifest.to_dict(),
            "manifests": _serialize_manifest_list(),
        }


@app.get("/api/manifests")
async def get_manifests() -> Dict[str, Any]:
    async with _sim_lock:
        return {
            "active_manifest_id": _active_manifest_key,
            "active_manifest": sim.manifest.to_dict(),
            "manifests": _serialize_manifest_list(),
        }


@app.post("/api/manifests/select")
async def select_manifest(req: ManifestSelectRequest):
    global _active_manifest_key
    resolved = _resolve_manifest(req.manifest_id)
    if resolved is None:
        return JSONResponse(
            {"ok": False, "error": f"Unknown robot manifest '{req.manifest_id}'."},
            status_code=404,
        )
    key, manifest = resolved
    async with _sim_lock:
        _active_manifest_key = key
        sim.apply_manifest(manifest, log_msg=True)
        _state_dirty.set()
        return {
            "ok": True,
            "active_manifest_id": _active_manifest_key,
            "manifest": sim.manifest.to_dict(),
            "safety_status": sim.safety_kernel.get_status(),
        }


@app.get("/api/presets")
async def get_presets() -> Dict[str, Any]:
    return {"presets": PRESETS}


@app.get("/api/skills")
async def list_installed_skills() -> Dict[str, Any]:
    async with _sim_lock:
        skill_registry.scan()
        skills_out: List[Dict[str, Any]] = []
        for entry in skill_registry.list_skills():
            ver = skill_registry.verify_skill(entry["id"], sim.manifest)
            effective_overrides = skill_registry.resolve_effective_overrides(
                entry["id"], sim.manifest
            )
            skills_out.append(
                {
                    **entry,
                    "compatible": ver.compatible,
                    "valid": ver.valid,
                    "missing_capabilities": ver.missing_capabilities,
                    "missing_permissions": ver.missing_permissions,
                    "effective_safety_overrides": effective_overrides,
                    "errors": ver.errors,
                }
            )
        return {"skills": skills_out}


@app.post("/api/skills/{skill_id}/permissions")
async def update_skill_permissions(skill_id: str, req: SkillPermissionsRequest):
    async with _sim_lock:
        try:
            skill, _, _ = skill_registry.get_skill(skill_id)
        except KeyError:
            return JSONResponse(
                {"ok": False, "error": f"Unknown skill '{skill_id}'."},
                status_code=404,
            )

        if req.grant:
            perms = req.permissions or list(skill.permissions)
            skill_registry.grant_permissions(skill.id, perms)
        else:
            skill_registry.revoke_permissions(skill.id)

        ver = skill_registry.verify_skill(skill.id, sim.manifest)
        return {
            "ok": True,
            "skill_id": skill.id,
            "granted_permissions": sorted(skill_registry.get_granted_permissions(skill.id)),
            "compatible": ver.compatible,
            "valid": ver.valid,
            "missing_permissions": ver.missing_permissions,
            "missing_capabilities": ver.missing_capabilities,
        }


@app.post("/api/skills/{skill_id}/run")
async def run_registered_skill(
    skill_id: str,
    req: SkillRunRequest = Body(default=SkillRunRequest()),
):
    async with _sim_lock:
        if sim.safety_kernel.estop_active:
            return JSONResponse(
                {
                    "ok": False,
                    "status": "blocked_by_estop",
                    "error": "E-STOP active. Clear E-STOP before running a skill.",
                },
                status_code=409,
            )

        try:
            skill, _, _ = skill_registry.get_skill(skill_id)
        except KeyError:
            return JSONResponse(
                {"ok": False, "error": f"Unknown skill '{skill_id}'."},
                status_code=404,
            )

        if req.grant_permissions and skill.permissions:
            try:
                skill_registry.grant_permissions(skill.id, skill.permissions)
            except ValueError as exc:
                return JSONResponse(
                    {"ok": False, "status": "invalid_skill", "errors": [str(exc)]},
                    status_code=400,
                )

        ver = skill_registry.verify_skill(skill.id, sim.manifest)
        if not ver.compatible:
            return JSONResponse(
                {
                    "ok": False,
                    "status": "incompatible_manifest",
                    "missing_capabilities": ver.missing_capabilities,
                    "errors": ver.errors,
                },
                status_code=400,
            )

        if ver.missing_permissions:
            return JSONResponse(
                {
                    "ok": False,
                    "status": "permissions_required",
                    "required_permissions": ver.missing_permissions,
                    "missing_permissions": ver.missing_permissions,
                },
                status_code=403,
            )

        if not ver.valid:
            return JSONResponse(
                {"ok": False, "status": "invalid_skill", "errors": ver.errors},
                status_code=400,
            )

        try:
            skill, bt_doc, hook_code = skill_registry.get_executable_skill(skill.id, sim.manifest)
        except PermissionError as exc:
            return JSONResponse(
                {
                    "ok": False,
                    "status": "permissions_required",
                    "required_permissions": ver.missing_permissions or list(skill.permissions),
                    "missing_permissions": ver.missing_permissions or list(skill.permissions),
                    "error": str(exc),
                },
                status_code=403,
            )
        except ValueError as exc:
            return JSONResponse(
                {"ok": False, "status": "invalid_skill", "errors": [str(exc)]},
                status_code=400,
            )

        sim.safety_kernel.update_limits(sim.manifest.safety_limits, skill.safety_overrides)
        preset_match = next(
            (p for p in PRESETS if p.get("skill_id") == skill.id), None
        )
        preview = hook_code or (preset_match["code"] if preset_match else None)
        sim.load_behavior_tree(bt_doc, preview_code=preview)
        sim.safety_kernel.heartbeat()
        sim.state = "RUNNING"
        sim.add_log("SYS", f"Running skill '{skill.name}' v{skill.version}.")
        _state_dirty.set()
        return {
            "ok": True,
            "status": "running",
            "skill_id": skill.id,
            "safety_status": sim.safety_kernel.get_status(),
        }


@app.post("/api/skills/install")
async def install_skill_package(request: Request):
    content_type = request.headers.get("content-type", "")
    overwrite = request.query_params.get("overwrite", "false").lower() == "true"
    archive_bytes: Optional[bytes] = None

    if "multipart/form-data" in content_type:
        form = await request.form()
        overwrite = str(form.get("overwrite", str(overwrite))).lower() == "true"
        upload = form.get("file")
        if upload is not None and hasattr(upload, "read"):
            archive_bytes = await upload.read()
    elif "application/json" in content_type:
        payload = await request.json()
        overwrite = bool(payload.get("overwrite", overwrite))
        b64 = payload.get("archive_base64") or payload.get("archive_b64")
        if b64:
            archive_bytes = base64.b64decode(b64)
    else:
        archive_bytes = await request.body()

    if not archive_bytes:
        return JSONResponse(
            {"ok": False, "error": "Missing .roboskill package bytes."},
            status_code=400,
        )

    async with _sim_lock:
        try:
            installed = skill_registry.install_package(archive_bytes, overwrite=overwrite)
            return {"ok": True, "skill": installed.to_dict()}
        except FileExistsError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
        except (ValueError, zipfile.BadZipFile) as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.get("/api/skills/{skill_id}/export")
async def export_skill_package(skill_id: str):
    async with _sim_lock:
        try:
            skill, _, _ = skill_registry.get_skill(skill_id)
            archive_bytes = skill_registry.export_package(skill.id)
        except KeyError:
            return JSONResponse(
                {"ok": False, "error": f"Unknown skill '{skill_id}'."},
                status_code=404,
            )

    return Response(
        content=archive_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": f"attachment; filename={skill.id}-{skill.version}.roboskill"
        },
    )


@app.get("/api/safety/status")
async def get_safety_status() -> Dict[str, Any]:
    async with _sim_lock:
        return sim.safety_kernel.get_status()


@app.post("/api/safety/estop")
async def set_safety_estop(req: EstopRequest) -> Dict[str, Any]:
    async with _sim_lock:
        if req.active:
            sim.emergency_stop(req.reason)
            ok = True
        else:
            ok = sim.clear_emergency_stop(operator_confirm=req.operator_confirm)
        _state_dirty.set()
        return {
            "ok": ok,
            "estop_active": sim.safety_kernel.estop_active,
            "safety_status": sim.safety_kernel.get_status(),
        }


@app.get("/api/events")
async def get_recent_events(topic: Optional[str] = None, limit: int = 50) -> Dict[str, Any]:
    return {"events": event_bus.get_recent(topic=topic, limit=max(1, min(200, limit)))}


@app.get("/api/planner/diagnostics")
async def get_planner_diagnostics() -> Dict[str, Any]:
    return {"diagnostics": event_bus.get_recent(topic=TOPIC_PLANNER_DIAGNOSTICS, limit=30)}


@app.get("/api/episodes")
async def list_recorded_episodes(limit: int = 50) -> Dict[str, Any]:
    async with _sim_lock:
        episodes = telemetry_recorder.list_episodes(limit=max(1, min(200, limit)))
    return {"episodes": episodes}


@app.post("/api/eval/run")
async def run_sim_evaluation(req: EvalRunRequest = Body(default=EvalRunRequest())):
    async with _sim_lock:
        active_manifest = sim.manifest
        bt_doc = req.behavior_tree
        skill_label = req.skill_id or "active"

        if bt_doc is None and req.skill_id:
            try:
                skill, loaded_bt, _ = skill_registry.get_skill(req.skill_id)
                bt_doc = loaded_bt
                skill_label = skill.id
            except KeyError:
                return JSONResponse(
                    {"ok": False, "error": f"Unknown skill '{req.skill_id}'."},
                    status_code=404,
                )

        if bt_doc is None:
            if sim.active_bt is not None:
                bt_doc = sim.active_bt
                skill_label = str(bt_doc.get("id") or "active")
            else:
                _, bt_doc, _ = skill_registry.get_skill("portable-dustbin")
                skill_label = "portable-dustbin"

    summary = await asyncio.to_thread(
        eval_harness.evaluate_bt,
        bt_doc,
        active_manifest,
        skill_id=skill_label,
        num_rooms=req.num_rooms,
        seed=req.seed,
    )
    return asdict(summary)


@app.post("/api/planner/heal")
async def heal_failed_behavior(req: HealRequest = Body(default=HealRequest())):
    async with _sim_lock:
        active_manifest = sim.manifest
        bt_doc = req.behavior_tree or sim.active_bt
        if bt_doc is None:
            plan_res = await planner.plan_async(PRESETS[0]["prompt"], provider="local")
            bt_doc = plan_res["behavior_tree"]
        window = (
            req.failure_window
            if req.failure_window is not None
            else telemetry_recorder.get_failure_window(req.seconds)
        )
        reason = req.reason or (sim.last_error or "")

    heal_res = await planner.heal_behavior_tree_async(
        bt_doc=bt_doc,
        failure_window=window,
        reason=reason,
        provider=req.provider,
        manifest=active_manifest,
    )

    async with _sim_lock:
        heal_path = telemetry_recorder.archive_heal_event(
            failure_window=window,
            original_bt=bt_doc,
            patched_bt=heal_res["patched_bt"],
            diagnosis=heal_res["diagnosis"],
        )
        if req.apply_to_sim and heal_res.get("valid"):
            sim.load_behavior_tree(heal_res["patched_bt"])
            sim.add_log("AI", f"Self-healed Behavior Tree: {heal_res['diagnosis']}")
            _state_dirty.set()

    return {**heal_res, "archived_path": str(heal_path)}


@app.post("/api/generate")
async def generate_code(req: GenerateRequest) -> Dict[str, Any]:
    async with _sim_lock:
        sim.add_log("AI", f"Translating idea: \"{req.prompt.strip()}\"")
        active_manifest = sim.manifest

    result = await planner.plan_async(
        prompt=req.prompt,
        provider=req.provider,
        model=req.model,
        manifest=active_manifest,
    )

    async with _sim_lock:
        if not result.get("accepted"):
            reason = result.get("reason") or result.get("error") or "Capability check failed."
            sim.add_log("WARN", f"Planner rejected request: {reason}")
            _state_dirty.set()
            return {
                **result,
                "valid": False,
                "error": reason,
                "line": None,
                "col": None,
                "detected_apis": [],
                "warnings": [reason],
            }

        val = validate_ast(result["code"])
        if val.valid:
            sim.load_behavior_tree(result["behavior_tree"], preview_code=result["code"])
            sim.active_apis = val.detected_apis
            load_res = {
                "valid": True,
                "error": None,
                "line": None,
                "col": None,
                "detected_apis": val.detected_apis,
                "warnings": val.warnings,
            }
            sim.add_log("AI", result["note"])
            sim.add_log(
                "SANDBOX",
                f"Behavior Tree + AST OK ({len(val.detected_apis)} HAL APIs verified).",
            )
            if sim.state == "RUNNING":
                sim.add_log("SYS", "Hot-swapped active Behavior Tree policy.")
            elif sim.state == "ERROR":
                sim.state = "IDLE"
        else:
            load_res = _load_script_into_sim(result["code"], auto_log=False)
            sim.add_log("ERROR", load_res["error"] or result.get("reason", "Validation failed."))
        _state_dirty.set()

    return {
        **result,
        **load_res,
    }


@app.post("/api/validate")
async def validate_code(req: CodeRequest) -> Dict[str, Any]:
    res = validate_ast(req.code)
    return {
        "valid": res.valid,
        "error": res.error,
        "line": res.line,
        "col": res.col,
        "detected_apis": res.detected_apis,
        "warnings": res.warnings,
    }


@app.post("/api/explain")
async def explain_script(req: CodeRequest) -> Dict[str, Any]:
    return explain_code(req.code)


@app.post("/api/load")
async def load_code(req: CodeRequest) -> Dict[str, Any]:
    async with _sim_lock:
        return _load_script_into_sim(req.code, auto_log=True)


@app.post("/api/control")
async def control_robot(req: ControlRequest) -> Dict[str, Any]:
    action = req.action.lower().strip()

    async with _sim_lock:
        if req.code is not None and action in ("run", "step", "load"):
            # Preserve Behavior Tree mode if unchanged preview code was sent from UI Run button
            if (
                action in ("run", "step")
                and sim._active_mode == "behavior_tree"
                and sim.active_bt is not None
                and req.code == sim.active_code
            ):
                val = validate_ast(req.code)
                if not val.valid:
                    return {
                        "ok": False,
                        "state": sim.state,
                        "error": val.error,
                        "line": val.line,
                        "col": val.col,
                    }
            else:
                load_res = _load_script_into_sim(req.code, auto_log=False)
                if not load_res["valid"]:
                    return {
                        "ok": False,
                        "state": sim.state,
                        "error": load_res["error"],
                        "line": load_res.get("line"),
                        "col": load_res.get("col"),
                    }

        if action == "run":
            if sim.safety_kernel.estop_active:
                return {
                    "ok": False,
                    "state": sim.state,
                    "error": "E-STOP active. Clear E-STOP with operator confirmation before running.",
                }
            if sim.active_fn is None and sim.active_bt is None:
                return {"ok": False, "state": sim.state, "error": "No valid behavior loaded."}
            if sim.battery <= 0.0:
                sim.recharge_battery()
            sim.last_error = None
            sim.safety_kernel.heartbeat()
            sim.state = "RUNNING"
            sim.add_log("SYS", "Robot execution STARTED.")

        elif action == "pause":
            if sim.state == "RUNNING":
                sim.state = "PAUSED"
                sim.add_log("SYS", "Robot execution PAUSED.")

        elif action == "stop":
            sim.state = "STOPPED"
            sim.intent_speed = 0.0
            sim.intent_turn_deg = 0.0
            sim.linear_vel_mps = 0.0
            if telemetry_recorder.active_episode_id is not None:
                telemetry_recorder.finish_episode("stopped")
            sim.add_log("SYS", "Robot execution STOPPED.")

        elif action == "estop":
            sim.emergency_stop("Operator clicked E-STOP")
            if telemetry_recorder.active_episode_id is not None:
                telemetry_recorder.finish_episode("estop")

        elif action == "clear_estop":
            if not sim.clear_emergency_stop(operator_confirm=True):
                return {"ok": False, "state": sim.state, "error": "Failed to clear E-STOP."}

        elif action == "reset":
            if telemetry_recorder.active_episode_id is not None:
                telemetry_recorder.finish_episode("reset")
            sim.reset_room(keep_code=True)

        elif action == "step":
            if sim.safety_kernel.estop_active:
                return {
                    "ok": False,
                    "state": sim.state,
                    "error": "E-STOP active. Clear E-STOP before stepping.",
                }
            if sim.active_fn is not None or sim.active_bt is not None:
                sim.state = "RUNNING"
                sim.step()
                if sim.state == "RUNNING":
                    sim.state = "PAUSED"

        elif action == "empty_bin":
            sim.empty_bin()

        elif action == "recharge":
            sim.recharge_battery()

        elif action == "drain_battery":
            sim.drain_battery_test()

        elif action == "spawn_trash":
            sim.add_trash()

        elif action == "clear_obstacles":
            sim.clear_custom_obstacles()

        elif action == "switch_map" and req.map_id:
            sim.switch_map(req.map_id)

        elif action == "set_speed" and req.speed is not None:
            sim.sim_speed = max(0.25, min(4.0, float(req.speed)))
            sim.add_log("SYS", f"Simulation speed set to {sim.sim_speed}x.")

        elif action == "teleop":
            if sim.state == "RUNNING":
                sim.state = "PAUSED"
            sim.manual_drive(req.throttle or 0.0, req.steer or 0.0)

        else:
            return {"ok": False, "state": sim.state, "error": f"Unknown action '{action}'."}

        _state_dirty.set()
        return {
            "ok": True,
            "state": sim.state,
            "sim_speed": sim.sim_speed,
            "map_id": sim.map_id,
            "estop_active": sim.safety_kernel.estop_active,
            "error": None,
        }


@app.post("/api/environment")
async def update_environment(req: EnvironmentRequest) -> Dict[str, Any]:
    async with _sim_lock:
        if req.reset_room:
            sim.reset_room(keep_code=True)
        if req.user_x is not None and req.user_y is not None:
            sim.move_user(req.user_x, req.user_y)
        if req.robot_x is not None and req.robot_y is not None:
            sim.move_robot(req.robot_x, req.robot_y)
        if req.add_trash_x is not None and req.add_trash_y is not None:
            sim.add_trash(req.add_trash_x, req.add_trash_y)
        if req.add_obstacle_x is not None and req.add_obstacle_y is not None:
            sim.add_obstacle(req.add_obstacle_x, req.add_obstacle_y)
        if req.remove_obstacle_x is not None and req.remove_obstacle_y is not None:
            sim.remove_obstacle_at(req.remove_obstacle_x, req.remove_obstacle_y)
        _state_dirty.set()
    return {"ok": True}


@app.get("/api/export-bundle")
async def export_hardware_bundle():
    """Package active control loop + SafetyKernel + robot_manifest.yaml + ROS2/Serial/RPi drivers."""
    async with _sim_lock:
        active_code = sim.active_code or PRESETS[0]["code"]
        manifest_yaml = sim.manifest.to_yaml()

    buf = io.BytesIO()
    runner_py = '''"""
RoboOS Physical Hardware Runner (Layer 0 SafetyKernel Protected)
==================================================================
Executes your exported `control_loop.py` on real or simulated hardware at 20 Hz,
filtering every actuator command through Layer 0 `SafetyKernel` and `robot_manifest.yaml`.

Usage:
  python deploy_runner.py --driver serial --port /dev/ttyUSB0
  python deploy_runner.py --driver arduino --port /dev/ttyUSB0
  python deploy_runner.py --driver rpi
  python deploy_runner.py --driver ros2
"""
import argparse
import time
from pathlib import Path

from control_loop import run_step
from hardware_api import RobotManifest, SafeRobotProxy
from hardware_drivers import create_driver
from safety_kernel import SafetyKernel


class _FrameSensorsAdapter:
    def __init__(self, frame):
        self._f = frame

    def get_distance_front(self): return float(self._f.get("distance_front", 5.5))
    def get_distance_left(self): return float(self._f.get("distance_left", 5.5))
    def get_distance_right(self): return float(self._f.get("distance_right", 5.5))
    def get_distance_rear(self): return float(self._f.get("distance_rear", 5.5))
    def get_lidar_scan(self): return list(self._f.get("lidar_scan", []))
    def get_nearest_user(self): return self._f.get("nearest_user")
    def get_nearest_trash(self): return self._f.get("nearest_trash")
    def get_all_trash(self): return list(self._f.get("all_trash", []))
    def get_charging_dock(self): return dict(self._f.get("charging_dock", {"x": 0.0, "y": 0.0, "distance": 0.0, "angle": 0.0, "is_docked": False}))
    def get_battery(self): return float(self._f.get("battery", 100.0))
    def get_bin_capacity(self): return float(self._f.get("bin_capacity", 0.0))
    def get_position(self): return dict(self._f.get("position", {"x": 0.0, "y": 0.0, "heading": 0.0}))
    def get_room_bounds(self): return dict(self._f.get("room_bounds", {"width": 10.0, "height": 7.0}))
    def get_restricted_zone(self): return dict(self._f.get("restricted_zone", {"x": 0.0, "y": 0.0, "width": 0.0, "height": 0.0}))
    def is_user_in_restricted_zone(self): return bool(self._f.get("user_in_restricted", False))
    def get_tick(self): return int(self._f.get("tick", 0))
    def get_elapsed_time(self): return float(self._f.get("elapsed", 0.0))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--driver", choices=["serial", "arduino", "rpi", "ros2"], default="serial")
    parser.add_argument("--port", default="/dev/ttyUSB0")
    args = parser.parse_args()

    manifest = RobotManifest.from_yaml(Path(__file__).with_name("robot_manifest.yaml"))
    safety_kernel = SafetyKernel(manifest.safety_limits, control_hz=20.0)
    driver = create_driver(args.driver, manifest, port=args.port, safety_kernel=safety_kernel)
    driver.connect()

    current_pose = {"x": 0.0, "y": 0.0, "heading": 0.0}
    proxy = SafeRobotProxy(pos_cb=lambda: current_pose)

    print(f"Starting RoboOS {manifest.name} on {args.driver} driver at 20 Hz (Ctrl+C to stop)...")
    try:
        while True:
            driver.ping_heartbeat()
            frame = driver.read_sensor_frame()
            current_pose = frame.get("position", current_pose)
            run_step(proxy, _FrameSensorsAdapter(frame))
            raw_cmd = proxy.flush_command()
            decision = safety_kernel.filter_command(raw_cmd, frame)
            driver.apply_safe_command(decision.safe_command)
            time.sleep(1.0 / 20.0)
    except KeyboardInterrupt:
        driver.emergency_stop()
        driver.disconnect()
        print("Stopped safely via SafetyKernel.")


if __name__ == "__main__":
    main()
'''
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("control_loop.py", active_code)
        zf.writestr("deploy_runner.py", runner_py)
        zf.writestr("robot_manifest.yaml", manifest_yaml)
        safety_path = ROOT_DIR / "backend" / "safety_kernel.py"
        hal_path = ROOT_DIR / "backend" / "hardware_api.py"
        drv_path = ROOT_DIR / "backend" / "hardware_drivers.py"
        if safety_path.exists():
            zf.writestr("safety_kernel.py", safety_path.read_text(encoding="utf-8"))
        if hal_path.exists():
            zf.writestr(
                "hardware_api.py",
                hal_path.read_text(encoding="utf-8").replace(
                    "from .safety_kernel", "from safety_kernel"
                ),
            )
        if drv_path.exists():
            zf.writestr(
                "hardware_drivers.py",
                drv_path.read_text(encoding="utf-8")
                .replace("from .hardware_api", "from hardware_api")
                .replace("from .safety_kernel", "from safety_kernel")
                .replace("from .simulator", "from simulator"),
            )
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": "attachment; filename=roboos_hardware_bundle.zip"},
    )


# ----------------------------------------------------------------------
# WebSocket Endpoint (Telemetry + Validated Low-Latency RPC)
# ----------------------------------------------------------------------

@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    global _ws_rpc_pending
    await ws.accept()
    connected_clients.add(ws)
    try:
        async with _sim_lock:
            initial_snapshot = sim.get_snapshot()
            _state_dirty.clear()
        await ws.send_text(json.dumps(initial_snapshot))

        while True:
            raw = await ws.receive_text()
            try:
                raw_obj = json.loads(raw)
                msg = WSMessage.model_validate(raw_obj)
            except (json.JSONDecodeError, ValidationError, TypeError) as exc:
                await ws.send_text(
                    json.dumps(
                        {
                            "type": "error",
                            "code": "INVALID_PAYLOAD",
                            "detail": str(exc),
                        }
                    )
                )
                continue

            action = msg.action
            req_id = msg.req_id
            is_rpc = action in (
                "select_manifest",
                "estop",
                "clear_estop",
                "generate",
                "validate",
                "explain",
                "load",
                "control",
                "ping",
            )
            if is_rpc:
                _ws_rpc_pending += 1
            try:
                if action == "move_user":
                    async with _sim_lock:
                        sim.move_user(
                            msg.x if msg.x is not None else sim.user_x,
                            msg.y if msg.y is not None else sim.user_y,
                        )
                        _state_dirty.set()
                elif action == "move_robot":
                    async with _sim_lock:
                        sim.move_robot(
                            msg.x if msg.x is not None else sim.robot_x,
                            msg.y if msg.y is not None else sim.robot_y,
                        )
                        _state_dirty.set()
                elif action == "add_trash":
                    async with _sim_lock:
                        sim.add_trash(msg.x, msg.y)
                        _state_dirty.set()
                elif action == "add_obstacle":
                    async with _sim_lock:
                        sim.add_obstacle(
                            msg.x if msg.x is not None else 5.0,
                            msg.y if msg.y is not None else 3.5,
                        )
                        _state_dirty.set()
                elif action == "remove_obstacle":
                    async with _sim_lock:
                        sim.remove_obstacle_at(
                            msg.x if msg.x is not None else 0.0,
                            msg.y if msg.y is not None else 0.0,
                        )
                        _state_dirty.set()
                elif action == "teleop":
                    async with _sim_lock:
                        if sim.state == "RUNNING":
                            sim.state = "PAUSED"
                        sim.manual_drive(msg.throttle or 0.0, msg.steer or 0.0)
                        _state_dirty.set()
                elif action == "set_speed":
                    async with _sim_lock:
                        sim.sim_speed = max(0.25, min(4.0, float(msg.speed if msg.speed is not None else 1.0)))
                        _state_dirty.set()
                elif action == "switch_map":
                    async with _sim_lock:
                        sim.switch_map(msg.map_id or "studio_lab")
                        _state_dirty.set()
                elif action == "select_manifest":
                    res = await select_manifest(
                        ManifestSelectRequest(manifest_id=msg.manifest_id or "")
                    )
                    payload_out = res.body if hasattr(res, "body") else json.dumps(res).encode("utf-8")
                    await ws.send_text(
                        json.dumps(
                            {
                                "type": "rpc_result",
                                "req_id": req_id,
                                "data": json.loads(payload_out.decode("utf-8")),
                            }
                        )
                    )
                elif action == "estop":
                    async with _sim_lock:
                        sim.emergency_stop(msg.reason or "WebSocket E-STOP")
                        _state_dirty.set()
                        estop_state = sim.safety_kernel.estop_active
                    await ws.send_text(
                        json.dumps(
                            {"type": "rpc_result", "req_id": req_id, "data": {"estop_active": estop_state}}
                        )
                    )
                elif action == "clear_estop":
                    async with _sim_lock:
                        ok = sim.clear_emergency_stop(operator_confirm=bool(msg.operator_confirm))
                        _state_dirty.set()
                        estop_state = sim.safety_kernel.estop_active
                    await ws.send_text(
                        json.dumps(
                            {"type": "rpc_result", "req_id": req_id, "data": {"ok": ok, "estop_active": estop_state}}
                        )
                    )
                elif action == "generate":
                    res = await generate_code(
                        GenerateRequest(
                            prompt=msg.prompt or "",
                            model=msg.model,
                            provider=msg.provider,
                        )
                    )
                    await ws.send_text(json.dumps({"type": "rpc_result", "req_id": req_id, "data": res}))
                elif action == "validate":
                    res = await validate_code(CodeRequest(code=msg.code or ""))
                    await ws.send_text(json.dumps({"type": "rpc_result", "req_id": req_id, "data": res}))
                elif action == "explain":
                    res = explain_code(msg.code or "")
                    await ws.send_text(json.dumps({"type": "rpc_result", "req_id": req_id, "data": res}))
                elif action == "load":
                    res = await load_code(CodeRequest(code=msg.code or ""))
                    await ws.send_text(json.dumps({"type": "rpc_result", "req_id": req_id, "data": res}))
                elif action == "control":
                    res = await control_robot(
                        ControlRequest(
                            action=msg.control_action or "",
                            speed=msg.speed,
                            map_id=msg.map_id,
                            code=msg.code,
                            throttle=msg.throttle,
                            steer=msg.steer,
                        )
                    )
                    await ws.send_text(json.dumps({"type": "rpc_result", "req_id": req_id, "data": res}))
                elif action == "ping":
                    await ws.send_text(json.dumps({"type": "pong"}))
                else:
                    await ws.send_text(
                        json.dumps(
                            {
                                "type": "error",
                                "code": "UNKNOWN_ACTION",
                                "detail": f"Unsupported WebSocket action '{action}'",
                                "req_id": req_id,
                            }
                        )
                    )
            finally:
                if is_rpc:
                    _ws_rpc_pending = max(0, _ws_rpc_pending - 1)
    except WebSocketDisconnect:
        pass
    finally:
        connected_clients.discard(ws)
