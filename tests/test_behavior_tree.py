"""Phase 1 Tests: Behavior Tree Engine, System 1/2 Separation, Event Bus, and MCP Server."""

from __future__ import annotations

import asyncio
import json
import time

from fastapi.testclient import TestClient

from backend.behavior_tree import validate_bt_doc
from backend.event_bus import (
    TOPIC_PLANNER_DIAGNOSTICS,
    TOPIC_SAFETY_EVENT,
    EventBus,
)
from backend.main import app, mcp_server, sim
from backend.planner import Planner
from backend.policy_engine import PolicyEngine, VLAPolicyAdapter


def test_planner_emits_valid_behavior_tree_and_bt_ticks_at_20hz():
    bus = EventBus()
    local_planner = Planner(event_bus=bus)

    # Exact Acceptance Criterion 4 call (default auto-router falls back cleanly offline)
    res = local_planner.plan("Be my portable dustbin and dock when battery < 15%")
    assert res["accepted"] is True
    bt_doc = res["behavior_tree"]
    ok, errors = validate_bt_doc(bt_doc)
    assert ok, f"BT validation failed: {errors}"
    assert bt_doc["schema_version"] == "2.0"

    # BUG-06 check: "Go to dock" must NOT emit an unwanted < 25% battery guard
    dock_res = local_planner.plan("Go to dock", provider="local")
    assert dock_res["accepted"] is True
    assert "battery_below" not in json.dumps(dock_res["behavior_tree"])

    # BUG-06 check: failing LLM provider emits structured diagnostic on Event Bus
    diag_res = local_planner.plan("Patrol in a square", provider="openai")
    assert diag_res["accepted"] is True
    assert len(diag_res["diagnostics"]) >= 1
    events = bus.get_recent(topic=TOPIC_PLANNER_DIAGNOSTICS)
    assert len(events) >= 1
    assert events[-1]["payload"]["provider"] == "openai"

    # System 1 executes BT 100 ticks in < 200ms with zero network calls
    engine = PolicyEngine(target_hz=20.0)
    engine.load_behavior_tree(bt_doc)
    blackboard = {}
    sensor_frame = {
        "tick": 1,
        "elapsed": 0.05,
        "distance_front": 3.5,
        "distance_left": 3.5,
        "distance_right": 3.5,
        "distance_rear": 3.5,
        "battery": 85.0,
        "bin_capacity": 0.0,
        "nearest_user": {"x": 6.0, "y": 3.5, "distance": 4.2, "angle": 0.0},
        "nearest_trash": {"id": "T-1", "x": 3.0, "y": 3.5, "distance": 1.2, "angle": 0.0},
        "charging_dock": {"x": 0.85, "y": 6.05, "distance": 2.7, "angle": 110.0, "is_docked": False},
        "position": {"x": 1.8, "y": 3.5, "heading": 0.0},
        "room_bounds": {"width": 10.0, "height": 7.0},
        "user_in_restricted": False,
    }

    t0 = time.perf_counter()
    for tick in range(100):
        sensor_frame["tick"] = tick
        sensor_frame["elapsed"] = tick / 20.0
        tick_res = engine.step(sensor_frame, blackboard)
        assert tick_res.command is not None
        assert len(tick_res.active_node_ids) >= 1
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 200.0, f"100 BT ticks took {elapsed_ms:.1f}ms (>= 200ms)"


def test_behavior_tree_branches_and_vla_adapter_stub():
    local_planner = Planner(event_bus=EventBus())
    bt_doc = local_planner.plan(
        "Be my portable dustbin and dock when battery < 15%",
        provider="local",
    )["behavior_tree"]

    engine = PolicyEngine(target_hz=20.0)
    engine.load_behavior_tree(bt_doc)
    vla = VLAPolicyAdapter()
    engine.register_vla_policy("lerobot/smolvla_base", vla)
    vla_res = vla.select_action({}, {})
    assert vla_res.command.linear_speed_norm == 0.0

    # Low battery -> should navigate toward charging dock with blue LED
    bb = {}
    low_batt_frame = {
        "tick": 5,
        "elapsed": 0.25,
        "battery": 12.0,
        "bin_capacity": 0.0,
        "nearest_user": {"x": 6.0, "y": 3.5, "distance": 4.0, "angle": 0.0},
        "nearest_trash": {"id": "T-1", "x": 2.0, "y": 3.5, "distance": 0.2, "angle": 0.0},
        "charging_dock": {"x": 0.85, "y": 6.05, "distance": 2.7, "angle": 110.0, "is_docked": False},
        "position": {"x": 1.8, "y": 3.5, "heading": 0.0},
        "room_bounds": {"width": 10.0, "height": 7.0},
    }
    res_dock = engine.step(low_batt_frame, bb)
    assert res_dock.command.led_color == "blue"
    assert res_dock.command.linear_speed_norm > 0.0

    # Healthy battery + trash in pickup radius -> triggers collect_item
    low_batt_frame["battery"] = 90.0
    res_collect = engine.step(low_batt_frame, bb)
    assert res_collect.command.collect_item is True


def test_event_bus_topics_and_envelopes():
    bus = EventBus()
    received = []
    sub_id = bus.subscribe("/roboos/safety/*", lambda env: received.append(env))
    env = bus.publish_sync(TOPIC_SAFETY_EVENT, {"code": "TEST"}, source="safety_kernel")
    assert env.topic == TOPIC_SAFETY_EVENT
    assert env.source == "safety_kernel"
    assert env.seq == 0
    assert len(received) == 1
    bus.unsubscribe(sub_id)


def test_mcp_tools_enforce_safety_and_estop():
    async def _run():
        # Ensure clean baseline
        await mcp_server.clear_estop(operator_confirm=True)

        goal_res = await mcp_server.dispatch_goal(
            "Be my portable dustbin and dock when battery < 15%",
            provider="local",
        )
        assert goal_res["accepted"] is True
        assert goal_res["missing_capabilities"] == []
        ok, _ = validate_bt_doc(goal_res["behavior_tree"])
        assert ok

        sim.state = "RUNNING"
        estop_res = await mcp_server.trigger_estop("test")
        assert estop_res["estop_active"] is True
        assert sim.safety_kernel.estop_active is True
        assert sim.state == "STOPPED"

        # Stepping while E-STOP latched must keep velocities zero
        sim.state = "RUNNING"
        sim.step()
        assert sim.state == "STOPPED"
        assert sim.linear_vel_mps == 0.0

        # Clear requires operator_confirm=True
        c1 = await mcp_server.clear_estop(operator_confirm=False)
        assert c1["estop_active"] is True
        c2 = await mcp_server.clear_estop(operator_confirm=True)
        assert c2["estop_active"] is False

    asyncio.run(_run())


def test_http_mcp_endpoint_and_ws_validation():
    with TestClient(app) as client:
        # MCP HTTP JSON-RPC tools/list & resources/read
        r_list = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert r_list.status_code == 200
        tool_names = {t["name"] for t in r_list.json()["result"]["tools"]}
        assert {"dispatch_goal", "run_skill", "trigger_estop", "clear_estop", "run_sim_eval"}.issubset(tool_names)

        r_res = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": "resources/read", "params": {"uri": "roboos://state/telemetry"}},
        )
        assert r_res.status_code == 200
        telemetry = json.loads(r_res.json()["result"]["contents"][0]["text"])
        assert "safety_status" in telemetry

        # Trigger & clear E-STOP via MCP HTTP
        r_estop = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "trigger_estop", "arguments": {"reason": "http test"}}},
        )
        assert r_estop.json()["result"]["structuredContent"]["estop_active"] is True
        r_clear = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "clear_estop", "arguments": {"operator_confirm": True}}},
        )
        assert r_clear.json()["result"]["structuredContent"]["estop_active"] is False

        # BUG-05: malformed WebSocket JSON returns structured error without crashing socket
        with client.websocket_connect("/ws") as ws:
            init_msg = json.loads(ws.receive_text())
            assert init_msg["type"] == "telemetry"
            ws.send_text("{bad json")
            err_msg = json.loads(ws.receive_text())
            assert err_msg["type"] == "error"
            assert err_msg["code"] == "INVALID_PAYLOAD"
            ws.send_text(json.dumps({"action": "ping"}))
            pong_msg = json.loads(ws.receive_text())
            assert pong_msg["type"] == "pong"

        # Generate + Run BT via HTTP API + Safety E-STOP endpoint
        gen_resp = client.post(
            "/api/generate",
            json={"prompt": "Be my portable dustbin and dock when battery < 15%", "provider": "local"},
        )
        assert gen_resp.status_code == 200
        gen_data = gen_resp.json()
        assert gen_data["accepted"] is True
        assert gen_data["valid"] is True

        run_resp = client.post("/api/control", json={"action": "step", "code": gen_data["code"]})
        assert run_resp.status_code == 200
        assert run_resp.json()["ok"] is True

        estop_http = client.post("/api/safety/estop", json={"active": True, "reason": "api test"})
        assert estop_http.json()["estop_active"] is True
        clear_fail = client.post("/api/safety/estop", json={"active": False, "operator_confirm": False})
        assert clear_fail.json()["estop_active"] is True
        clear_ok = client.post("/api/safety/estop", json={"active": False, "operator_confirm": True})
        assert clear_ok.json()["estop_active"] is False
