"""
RoboOS MCP Server (Streamable HTTP + JSON-RPC 2.0 + stdio CLI)
==============================================================
Exposes safe robot resources and tools per Section 4.5:
- Resources: roboos://state/telemetry, roboos://state/manifest, roboos://skills/installed
- Tools: dispatch_goal, run_skill, trigger_estop, clear_estop, run_sim_eval

All mutating operations enforce Layer 0 SafetyKernel & capability validation.
Supports optional `mcp>=2.0.0` SDK integration with built-in JSON-RPC 2.0 fallback.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from .behavior_tree import validate_bt_doc
from .eval_harness import SimEvalHarness
from .event_bus import TOPIC_SAFETY_EVENT, EventBus, event_bus as default_event_bus
from .planner import Planner, planner as default_planner
from .presets import PRESETS
from .skill_registry import SkillRegistry

try:
    from mcp.server import MCPServer as SDKMCPServer  # type: ignore
except Exception:
    SDKMCPServer = None  # type: ignore


class RoboOSMCPServer:
    """Model Context Protocol server binding RoboOS Simulator, Planner, and SafetyKernel."""

    def __init__(
        self,
        sim_getter: Any = None,
        planner: Optional[Planner] = None,
        event_bus: Optional[EventBus] = None,
        sim_lock: Optional[asyncio.Lock] = None,
        skill_registry: Optional[SkillRegistry] = None,
        eval_harness: Optional[SimEvalHarness] = None,
    ) -> None:
        self._sim_getter = sim_getter
        self._planner = planner or default_planner
        self._event_bus = event_bus or default_event_bus
        self._sim_lock = sim_lock
        self._skill_registry = skill_registry or SkillRegistry(
            Path(__file__).resolve().parent.parent / "skills"
        )
        self._eval_harness = eval_harness or SimEvalHarness()
        self._sdk_server = SDKMCPServer("RoboOS") if SDKMCPServer is not None else None

    def _get_sim(self) -> Any:
        if callable(self._sim_getter):
            return self._sim_getter()
        return self._sim_getter

    def list_resources(self) -> List[Dict[str, str]]:
        return [
            {
                "uri": "roboos://state/telemetry",
                "name": "Live Robot Telemetry",
                "description": "Live SensorFrame, robot pose, and Layer 0 safety status JSON.",
                "mimeType": "application/json",
            },
            {
                "uri": "roboos://state/manifest",
                "name": "Active Robot Manifest",
                "description": "Active robot embodiment manifest & Layer 0 safety limits JSON.",
                "mimeType": "application/json",
            },
            {
                "uri": "roboos://skills/installed",
                "name": "Installed Robot Skills",
                "description": "List of available robot behaviors/skills and permissions.",
                "mimeType": "application/json",
            },
        ]

    def list_tools(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": "dispatch_goal",
                "description": "Compile a natural-language goal into a validated Behavior Tree and load it.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "prompt": {"type": "string"},
                        "provider": {"type": ["string", "null"]},
                    },
                    "required": ["prompt"],
                },
            },
            {
                "name": "run_skill",
                "description": "Verify permissions/manifest and activate a skill or built-in preset.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "skill_id": {"type": "string"},
                        "grant_permissions": {"type": "boolean", "default": False},
                    },
                    "required": ["skill_id"],
                },
            },
            {
                "name": "trigger_estop",
                "description": "Immediately latch Layer 0 E-STOP and halt all robot actuation.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"reason": {"type": "string"}},
                    "required": ["reason"],
                },
            },
            {
                "name": "clear_estop",
                "description": "Clear Layer 0 E-STOP latch (requires operator_confirm=True).",
                "inputSchema": {
                    "type": "object",
                    "properties": {"operator_confirm": {"type": "boolean", "default": False}},
                    "required": ["operator_confirm"],
                },
            },
            {
                "name": "run_sim_eval",
                "description": "Run multi-room simulated evaluation on a skill/behavior.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "skill_id": {"type": "string"},
                        "num_rooms": {"type": "integer", "default": 5},
                    },
                    "required": ["skill_id"],
                },
            },
        ]

    def read_resource(self, uri: str) -> Dict[str, Any]:
        sim = self._get_sim()
        if uri == "roboos://state/telemetry":
            return sim.get_snapshot() if sim is not None else {}

        if uri == "roboos://state/manifest":
            if sim is not None and getattr(sim, "manifest", None) is not None:
                return sim.manifest.to_dict()
            safety = sim.safety_kernel.get_status() if sim is not None else {}
            return {
                "schema_version": "2.0",
                "robot_id": "dustbin-bot-v1",
                "name": "RoboOS Portable Dustbin",
                "capabilities": [
                    "planar_navigation",
                    "obstacle_avoidance",
                    "item_collection",
                    "user_tracking",
                    "auto_docking",
                    "status_led",
                    "speech_bubble",
                ],
                "safety_limits": safety.get("limits", {}),
            }

        if uri == "roboos://skills/installed":
            self._skill_registry.scan()
            return {"skills": self._skill_registry.list_skills()}

        raise KeyError(f"Unknown MCP resource URI: {uri}")

    async def dispatch_goal(
        self, prompt: str, provider: Optional[str] = None
    ) -> Dict[str, Any]:
        sim = self._get_sim()
        manifest = getattr(sim, "manifest", None) if sim is not None else None
        plan_res = await self._planner.plan_async(
            prompt=prompt, provider=provider, manifest=manifest
        )
        bt_doc = plan_res["behavior_tree"]
        bt_valid, bt_errs = validate_bt_doc(bt_doc)
        accepted = bool(plan_res.get("accepted")) and bt_valid
        reason = plan_res.get("reason", "")
        if not bt_valid:
            accepted = False
            reason = f"Invalid Behavior Tree: {'; '.join(bt_errs)}"

        if accepted and sim is not None:
            if self._sim_lock is not None:
                async with self._sim_lock:
                    sim.load_behavior_tree(bt_doc, preview_code=plan_res.get("code"))
                    if not sim.safety_kernel.estop_active and sim.state == "IDLE":
                        sim.state = "RUNNING"
            else:
                sim.load_behavior_tree(bt_doc, preview_code=plan_res.get("code"))

        return {
            "accepted": accepted,
            "reason": reason,
            "behavior_tree": bt_doc,
            "missing_capabilities": list(plan_res.get("missing_capabilities", [])),
        }

    async def run_skill(
        self, skill_id: str, grant_permissions: bool = False
    ) -> Dict[str, Any]:
        sim = self._get_sim()
        if sim is not None and sim.safety_kernel.estop_active:
            return {
                "ok": False,
                "status": "blocked_by_estop",
                "required_permissions": [],
            }

        try:
            skill, bt_doc, hook_code = self._skill_registry.get_skill(skill_id)
        except KeyError:
            return {
                "ok": False,
                "status": f"unknown_skill:{skill_id}",
                "required_permissions": [],
            }

        if grant_permissions and skill.permissions:
            try:
                self._skill_registry.grant_permissions(skill.id, skill.permissions)
            except ValueError as exc:
                return {"ok": False, "status": "invalid_skill", "error": str(exc), "required_permissions": []}

        if sim is not None:
            ver = self._skill_registry.verify_skill(skill.id, sim.manifest)
            if not ver.compatible:
                return {
                    "ok": False,
                    "status": "incompatible_manifest",
                    "required_permissions": list(skill.permissions),
                    "missing_capabilities": ver.missing_capabilities,
                }
            if ver.missing_permissions:
                return {
                    "ok": False,
                    "status": "permissions_required",
                    "required_permissions": ver.missing_permissions,
                }

            try:
                skill, bt_doc, hook_code = self._skill_registry.get_executable_skill(
                    skill.id, sim.manifest
                )
            except PermissionError:
                return {
                    "ok": False,
                    "status": "permissions_required",
                    "required_permissions": list(skill.permissions),
                }
            except ValueError as exc:
                return {"ok": False, "status": "invalid_skill", "error": str(exc), "required_permissions": []}

            preset_match = next(
                (p for p in PRESETS if p.get("skill_id") == skill.id), None
            )
            preview = hook_code or (preset_match["code"] if preset_match else None)
            if self._sim_lock is not None:
                async with self._sim_lock:
                    sim.safety_kernel.update_limits(
                        sim.manifest.safety_limits, skill.safety_overrides
                    )
                    sim.load_behavior_tree(bt_doc, preview_code=preview)
                    sim.state = "RUNNING"
            else:
                sim.safety_kernel.update_limits(
                    sim.manifest.safety_limits, skill.safety_overrides
                )
                sim.load_behavior_tree(bt_doc, preview_code=preview)
                sim.state = "RUNNING"

        return {
            "ok": True,
            "status": "running",
            "required_permissions": list(skill.permissions),
        }

    async def trigger_estop(self, reason: str = "MCP trigger_estop") -> Dict[str, Any]:
        sim = self._get_sim()
        ts = time.time_ns()
        if sim is not None:
            if self._sim_lock is not None:
                async with self._sim_lock:
                    sim.emergency_stop(reason)
            else:
                sim.emergency_stop(reason)
        self._event_bus.publish_sync(
            TOPIC_SAFETY_EVENT,
            {"code": "ESTOP_LATCHED", "detail": reason, "estop_active": True, "timestamp_ns": ts},
            source="mcp",
        )
        return {"estop_active": True, "timestamp_ns": ts}

    async def clear_estop(self, operator_confirm: bool = False) -> Dict[str, Any]:
        sim = self._get_sim()
        estop_active = True
        if sim is not None:
            if self._sim_lock is not None:
                async with self._sim_lock:
                    sim.clear_emergency_stop(operator_confirm=bool(operator_confirm))
                    estop_active = sim.safety_kernel.estop_active
            else:
                sim.clear_emergency_stop(operator_confirm=bool(operator_confirm))
                estop_active = sim.safety_kernel.estop_active
        return {"estop_active": estop_active}

    async def run_sim_eval(self, skill_id: str, num_rooms: int = 5) -> Dict[str, Any]:
        sim = self._get_sim()
        if sim is None or getattr(sim, "manifest", None) is None:
            raise RuntimeError("No active robot manifest available for evaluation")

        try:
            skill, bt_doc, _ = self._skill_registry.get_skill(skill_id)
            sid = skill.id
        except KeyError:
            if sim.active_bt is not None:
                bt_doc = sim.active_bt
                sid = skill_id or "active"
            else:
                return {
                    "skill_id": skill_id,
                    "rooms_tested": num_rooms,
                    "success_rate": 0.0,
                    "total_safety_violations": 0,
                    "avg_time_to_goal_s": 0.0,
                    "hardware_ready": False,
                    "scenario_results": [],
                    "error": f"Unknown skill '{skill_id}'",
                }

        summary = await asyncio.to_thread(
            self._eval_harness.evaluate_bt,
            bt_doc,
            sim.manifest,
            skill_id=sid,
            num_rooms=num_rooms,
        )
        return asdict(summary)

    async def call_tool(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        args = arguments or {}
        if name == "dispatch_goal":
            return await self.dispatch_goal(
                prompt=str(args.get("prompt", "")),
                provider=args.get("provider"),
            )
        if name == "run_skill":
            return await self.run_skill(
                skill_id=str(args.get("skill_id", "")),
                grant_permissions=bool(args.get("grant_permissions", False)),
            )
        if name == "trigger_estop":
            return await self.trigger_estop(reason=str(args.get("reason", "MCP trigger_estop")))
        if name == "clear_estop":
            return await self.clear_estop(operator_confirm=bool(args.get("operator_confirm", False)))
        if name == "run_sim_eval":
            return await self.run_sim_eval(
                skill_id=str(args.get("skill_id", "")),
                num_rooms=int(args.get("num_rooms", 5)),
            )
        raise KeyError(f"Unknown MCP tool: {name}")

    async def handle_jsonrpc(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        req_id = payload.get("id")
        method = payload.get("method", "")
        params = payload.get("params") or {}

        try:
            if method == "initialize":
                result: Any = {
                    "protocolVersion": "2024-11-05",
                    "serverInfo": {"name": "RoboOS", "version": "2.0.0"},
                    "capabilities": {"tools": {}, "resources": {}},
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": self.list_tools()}
            elif method == "tools/call":
                tool_name = str(params.get("name", ""))
                tool_args = params.get("arguments") or {}
                out = await self.call_tool(tool_name, tool_args)
                result = {
                    "content": [{"type": "text", "text": json.dumps(out)}],
                    "structuredContent": out,
                }
            elif method == "resources/list":
                result = {"resources": self.list_resources()}
            elif method == "resources/read":
                uri = str(params.get("uri", ""))
                data = self.read_resource(uri)
                result = {
                    "contents": [
                        {
                            "uri": uri,
                            "mimeType": "application/json",
                            "text": json.dumps(data),
                        }
                    ]
                }
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        except KeyError as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": str(exc)},
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32000, "message": f"{type(exc).__name__}: {exc}"},
            }


def create_mcp_router(mcp_server: RoboOSMCPServer) -> APIRouter:
    router = APIRouter()

    @router.get("/mcp")
    async def mcp_info() -> Dict[str, Any]:
        return {
            "name": "RoboOS",
            "version": "2.0.0",
            "transport": "streamable-http-jsonrpc",
            "tools": [t["name"] for t in mcp_server.list_tools()],
            "resources": [r["uri"] for r in mcp_server.list_resources()],
        }

    @router.post("/mcp")
    async def mcp_rpc(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "Parse error: invalid JSON"},
                },
                status_code=400,
            )
        resp = await mcp_server.handle_jsonrpc(body)
        return JSONResponse(resp)

    return router


async def _stdio_loop() -> None:
    from .simulator import RoomSimulator

    sim = RoomSimulator()
    srv = RoboOSMCPServer(sim_getter=sim)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            resp = await srv.handle_jsonrpc(req)
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    asyncio.run(_stdio_loop())
