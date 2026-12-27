"""Phase 4 Tests: Telemetry Flywheel, Failure-Replay Self-Healing, and 5-Room Sim-Eval."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi.testclient import TestClient

from backend.behavior_tree import validate_bt_doc
from backend.eval_harness import EvalSummary, SimEvalHarness
from backend.hardware_api import RobotManifest
from backend.main import app, mcp_server
from backend.maps import generate_eval_rooms
from backend.planner import Planner
from backend.safety_kernel import ActuatorCommand, SafetyKernel, SafetyLimits
from backend.skill_registry import SkillRegistry
from backend.telemetry_recorder import TelemetryRecorder

ROOT_DIR = Path(__file__).resolve().parent.parent
SKILLS_DIR = ROOT_DIR / "skills"
MANIFESTS_DIR = ROOT_DIR / "manifests"


def test_telemetry_recorder_persists_episode_with_human_override():
    recorder = TelemetryRecorder()  # Defaults to data/episodes/
    kernel = SafetyKernel(SafetyLimits())
    ep_id = recorder.start_episode(
        robot_id="dustbin-bot-v1",
        skill_id="portable-dustbin",
        prompt="Follow me and collect trash",
        map_id="studio_lab",
    )
    assert recorder.active_episode_id == ep_id

    out_path = None
    try:
        for tick in range(30):
            ts_ns = 1_000_000_000 + tick * 50_000_000
            kernel.heartbeat(now_ns=ts_ns)
            sensor_frame = {
                "tick": tick,
                "elapsed": tick / 20.0,
                "distance_front": 2.5,
                "distance_left": 2.5,
                "distance_right": 2.5,
                "distance_rear": 2.5,
                "battery": 95.0 - tick * 0.1,
                "bin_capacity": 12.5,
                "position": {"x": 1.8 + tick * 0.05, "y": 3.5, "heading": 0.0},
            }
            is_human = tick >= 25  # 5 human_override=True ticks
            raw_cmd = ActuatorCommand(
                linear_speed_norm=0.7 if not is_human else -0.4,
                turn_deg=0.0 if not is_human else 12.0,
                source="teleop" if is_human else "policy",
                timestamp_ns=ts_ns,
            )
            decision = kernel.filter_command(raw_cmd, sensor_frame, now_ns=ts_ns)
            recorder.record_tick(
                sensor_frame=sensor_frame,
                bt_trace={"policy_name": "bt:portable-dustbin", "active_node_ids": ["act_follow_user"]},
                raw_cmd=raw_cmd,
                safe_decision=decision,
                human_override=is_human,
            )

        out_path = recorder.finish_episode("completed")
        assert out_path.exists()
        assert out_path.parent.resolve() == (ROOT_DIR / "data" / "episodes").resolve()
        assert out_path.suffix in (".parquet", ".jsonl")
        assert out_path.stat().st_size > 0

        required_cols = {
            "timestamp_ns",
            "observation.state",
            "action",
            "safety_intervention",
            "human_override",
        }
        if out_path.suffix == ".jsonl":
            rows = [json.loads(ln) for ln in out_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            assert len(rows) == 30
            assert sum(1 for r in rows if r["human_override"]) == 5
            assert required_cols.issubset(rows[0].keys())
        else:
            import pyarrow.parquet as pq  # type: ignore
            tbl = pq.read_table(out_path)
            assert tbl.num_rows == 30
            assert required_cols.issubset(set(tbl.column_names))

        # Check REST GET /api/episodes sees the episode
        with TestClient(app) as client:
            r_ep = client.get("/api/episodes")
            assert r_ep.status_code == 200
            ep_ids = {e["episode_id"] for e in r_ep.json()["episodes"]}
            assert ep_id in ep_ids
    finally:
        if out_path is not None and out_path.exists():
            out_path.unlink()


def test_failure_replay_extracts_5s_window_and_heals_bt(tmp_path: Path):
    recorder = TelemetryRecorder(episodes_dir=tmp_path / "episodes")
    kernel = SafetyKernel(SafetyLimits(min_obstacle_stop_m=0.22))
    planner = Planner()

    bt_doc = planner.plan("Sweep all trash then return to dock", provider="local")["behavior_tree"]
    recorder.start_episode("dustbin-bot-v1", "autonomous-sweeper", "Sweep all trash", "smart_home")

    # Simulate 20 healthy ticks then 6 obstacle brake ticks
    for tick in range(26):
        ts_ns = 2_000_000_000 + tick * 50_000_000
        kernel.heartbeat(now_ns=ts_ns)
        front_clear = 2.0 if tick < 20 else 0.10
        frame = {
            "tick": tick,
            "elapsed": tick / 20.0,
            "distance_front": front_clear,
            "distance_left": 2.5,
            "distance_right": 1.2,
            "distance_rear": 3.0,
            "battery": 80.0,
            "bin_capacity": 0.0,
            "position": {"x": 3.0, "y": 3.0, "heading": 0.0},
        }
        raw_cmd = ActuatorCommand(linear_speed_norm=0.85, turn_deg=0.0, timestamp_ns=ts_ns)
        decision = kernel.filter_command(raw_cmd, frame, now_ns=ts_ns)
        recorder.record_tick(frame, {"policy_name": "bt:autonomous-sweeper"}, raw_cmd, decision)

    window = recorder.get_failure_window(5.0)
    assert len(window) >= 6
    assert any(
        any(i["code"] == "OBSTACLE_BRAKE" for i in row["safety_intervention"])
        for row in window
    )

    heal_res = planner.heal_behavior_tree(
        bt_doc=bt_doc,
        failure_window=window,
        reason="Repeated OBSTACLE_BRAKE",
        provider="local",
    )
    assert heal_res["healed"] is True
    assert heal_res["valid"] is True
    assert heal_res["interventions_detected"].get("OBSTACLE_BRAKE", 0) >= 6
    ok, errs = validate_bt_doc(heal_res["patched_bt"])
    assert ok, f"Healed BT invalid: {errs}"

    archived = recorder.archive_heal_event(window, bt_doc, heal_res["patched_bt"], heal_res["diagnosis"])
    assert archived.exists()

    # Verify REST POST /api/planner/heal
    with TestClient(app) as client:
        r_heal = client.post(
            "/api/planner/heal",
            json={
                "behavior_tree": bt_doc,
                "failure_window": window,
                "reason": "Repeated OBSTACLE_BRAKE",
                "provider": "local",
                "apply_to_sim": True,
            },
        )
        assert r_heal.status_code == 200
        data = r_heal.json()
        assert data["healed"] is True
        assert data["valid"] is True
        assert Path(data["archived_path"]).exists()
        Path(data["archived_path"]).unlink(missing_ok=True)


def test_sim_eval_harness_runs_5_randomized_rooms(tmp_path: Path):
    # Verify procedural generator determinism
    rooms_a = generate_eval_rooms(seed=42, count=5)
    rooms_b = generate_eval_rooms(seed=42, count=5)
    assert len(rooms_a) == 5
    assert rooms_a == rooms_b
    assert len({r["id"] for r in rooms_a}) == 5

    dustbin = RobotManifest.from_yaml(MANIFESTS_DIR / "dustbin_bot.yaml")
    registry = SkillRegistry(SKILLS_DIR)
    harness = SimEvalHarness(reports_dir=tmp_path / "eval_reports")

    for sid in ("portable-dustbin", "autonomous-sweeper"):
        _, bt_doc, _ = registry.get_skill(sid)
        summary: EvalSummary = harness.evaluate_bt(
            bt_doc=bt_doc,
            manifest=dustbin,
            skill_id=sid,
            num_rooms=5,
            seed=42,
        )
        assert summary.rooms_tested == 5
        assert len(summary.scenario_results) == 5
        assert 0.0 <= summary.success_rate <= 1.0
        assert summary.hardware_ready == (
            summary.success_rate >= 0.80 and summary.total_safety_violations == 0
        )
        assert summary.hardware_ready is True, f"{sid} eval summary: {summary}"

    # Incompatible/invalid BT fails safely with hardware_ready=False
    rover = RobotManifest.from_yaml(MANIFESTS_DIR / "security_rover.yaml")
    _, sweeper_bt, _ = registry.get_skill("autonomous-sweeper")
    bad_summary = harness.evaluate_bt(
        bt_doc=sweeper_bt,
        manifest=rover,
        skill_id="autonomous-sweeper",
        num_rooms=5,
        seed=42,
        save_report=False,
    )
    assert bad_summary.success_rate == 0.0
    assert bad_summary.hardware_ready is False

    # REST /api/eval/run & MCP run_sim_eval
    with TestClient(app) as client:
        r_eval = client.post(
            "/api/eval/run",
            json={"skill_id": "portable-dustbin", "num_rooms": 5, "seed": 42},
        )
        assert r_eval.status_code == 200
        ev = r_eval.json()
        assert ev["rooms_tested"] == 5
        assert len(ev["scenario_results"]) == 5
        assert ev["hardware_ready"] is True

    async def _check_mcp_eval():
        res = await mcp_server.run_sim_eval("portable-dustbin", num_rooms=5)
        assert res["rooms_tested"] == 5
        assert res["hardware_ready"] is True

    asyncio.run(_check_mcp_eval())
