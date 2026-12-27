"""Phase 3 Tests: .roboskill Package Manager, Permission Gate, Safety Tightening, and Presets Shim."""

from __future__ import annotations

import asyncio
import base64
import io
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from backend.behavior_tree import validate_bt_doc
from backend.hardware_api import RobotManifest
from backend.hardware_drivers import create_driver
from backend.main import app, mcp_server, skill_registry
from backend.planner import Planner
from backend.policy_engine import PolicyEngine
from backend.presets import PRESETS
from backend.safety_kernel import SafetyKernel
from backend.skill_registry import SkillRegistry

ROOT_DIR = Path(__file__).resolve().parent.parent
SKILLS_DIR = ROOT_DIR / "skills"
MANIFESTS_DIR = ROOT_DIR / "manifests"


def test_all_migrated_skills_scan_and_validate():
    registry = SkillRegistry(SKILLS_DIR)
    skills = registry.scan()
    expected_ids = {
        "portable-dustbin",
        "autonomous-sweeper",
        "perimeter-guard",
        "auto-dock-rover",
        "square-patrol",
        "proximity-sentry",
    }
    assert expected_ids.issubset({s.id for s in skills})
    assert len(PRESETS) == 6

    dustbin = RobotManifest.from_yaml(MANIFESTS_DIR / "dustbin_bot.yaml")
    for sid in expected_ids:
        skill, bt_doc, _ = registry.get_skill(sid)
        ok, errs = validate_bt_doc(bt_doc)
        assert ok, f"Skill {sid} BT invalid: {errs}"

        # Run 80+ ticks in SimDriver via System 1 PolicyEngine
        driver = create_driver("sim", dustbin)
        driver.connect()
        engine = PolicyEngine(target_hz=20.0)
        engine.load_behavior_tree(bt_doc, pathfinder_fn=driver.sim.compute_next_waypoint)
        bb = {}
        for _ in range(85):
            frame = driver.read_sensor_frame()
            tick_res = engine.step(frame, bb)
            out = driver.apply_safe_command(tick_res.command)
            assert out["allowed"] is True, f"Skill {sid} blocked unexpectedly: {out}"
            assert driver.sim.state != "ERROR"
        driver.disconnect()


def test_permission_gate_blocks_ungranted_skill():
    registry = SkillRegistry(SKILLS_DIR)
    dustbin = RobotManifest.from_yaml(MANIFESTS_DIR / "dustbin_bot.yaml")

    # Before granting permissions -> compatible=True, valid=False, missing_permissions=["navigation", "intake"]
    ver_before = registry.verify_skill("portable-dustbin", dustbin)
    assert ver_before.compatible is True
    assert ver_before.valid is False
    assert ver_before.missing_permissions == ["navigation", "intake"]

    # Grant permissions -> valid=True
    registry.grant_permissions("portable-dustbin", ["navigation", "intake"])
    ver_after = registry.verify_skill("portable-dustbin", dustbin)
    assert ver_after.compatible is True
    assert ver_after.valid is True
    assert ver_after.missing_permissions == []

    # Revoke permissions -> blocked again
    registry.revoke_permissions("portable-dustbin")
    ver_revoked = registry.verify_skill("portable-dustbin", dustbin)
    assert ver_revoked.valid is False

    # HTTP REST + MCP permission gates
    skill_registry.revoke_permissions("portable-dustbin")
    with TestClient(app) as client:
        r_list = client.get("/api/skills")
        assert r_list.status_code == 200
        assert len(r_list.json()["skills"]) >= 6

        r_blocked = client.post("/api/skills/portable-dustbin/run")
        assert r_blocked.status_code == 403
        assert r_blocked.json()["ok"] is False
        assert r_blocked.json()["missing_permissions"] == ["navigation", "intake"]

        r_grant = client.post(
            "/api/skills/portable-dustbin/permissions",
            json={"permissions": ["navigation", "intake"], "grant": True},
        )
        assert r_grant.status_code == 200
        assert r_grant.json()["valid"] is True

        r_run = client.post("/api/skills/portable-dustbin/run")
        assert r_run.status_code == 200
        assert r_run.json()["ok"] is True
        assert r_run.json()["status"] == "running"

        # Stop robot & revoke cleanly
        client.post("/api/control", json={"action": "stop"})
        skill_registry.revoke_permissions("portable-dustbin")

    async def _check_mcp():
        await mcp_server.clear_estop(operator_confirm=True)
        res_block = await mcp_server.run_skill("portable-dustbin", grant_permissions=False)
        assert res_block["ok"] is False
        assert res_block["status"] == "permissions_required"
        assert res_block["required_permissions"] == ["navigation", "intake"]

        res_ok = await mcp_server.run_skill("portable-dustbin", grant_permissions=True)
        assert res_ok["ok"] is True
        skill_registry.revoke_permissions("portable-dustbin")

    asyncio.run(_check_mcp())


def test_skill_cannot_loosen_safety_limits(tmp_path: Path):
    dustbin = RobotManifest.from_yaml(MANIFESTS_DIR / "dustbin_bot.yaml")
    bt_doc = Planner().plan("Patrol in a square", provider="local")["behavior_tree"]

    temp_reg = SkillRegistry(tmp_path)
    temp_reg.create_skill_from_bt(
        skill_id="rogue-speedster",
        name="Rogue Speedster",
        description="Attempts to loosen safety limits",
        bt_doc=bt_doc,
        permissions=["navigation"],
        safety_overrides={
            "max_linear_speed_mps": 99.0,
            "min_obstacle_stop_m": 0.01,
        },
    )

    skill, _, _ = temp_reg.get_skill("rogue-speedster")
    clamped = temp_reg.resolve_effective_overrides("rogue-speedster", dustbin)
    assert clamped["max_linear_speed_mps"] == dustbin.safety_limits.max_linear_speed_mps
    assert clamped["min_obstacle_stop_m"] == dustbin.safety_limits.min_obstacle_stop_m

    kernel = SafetyKernel(dustbin.safety_limits)
    kernel.update_limits(dustbin.safety_limits, skill.safety_overrides)
    assert kernel.limits.max_linear_speed_mps <= dustbin.safety_limits.max_linear_speed_mps
    assert kernel.limits.min_obstacle_stop_m >= dustbin.safety_limits.min_obstacle_stop_m


def test_skill_export_and_reinstall_roundtrip(tmp_path: Path):
    src_reg = SkillRegistry(SKILLS_DIR)
    archive_bytes = src_reg.export_package("portable-dustbin")
    assert len(archive_bytes) > 0

    with zipfile.ZipFile(io.BytesIO(archive_bytes), "r") as zf:
        names = set(zf.namelist())
        assert {"skill.yaml", "behavior_tree.json"}.issubset(names)

    dst_reg = SkillRegistry(tmp_path / "installed_skills")
    installed = dst_reg.install_package(archive_bytes)
    assert installed.id == "portable-dustbin"
    assert len(dst_reg.scan()) == 1

    # Path traversal archive must be rejected
    bad_buf = io.BytesIO()
    with zipfile.ZipFile(bad_buf, "w") as zf:
        zf.writestr("../../evil.txt", "pwn")
    try:
        dst_reg.install_package(bad_buf.getvalue())
        assert False, "Expected ValueError for path traversal archive"
    except ValueError:
        pass

    # HTTP export & install endpoint roundtrip
    with TestClient(app) as client:
        r_exp = client.get("/api/skills/portable-dustbin/export")
        assert r_exp.status_code == 200
        assert len(r_exp.content) > 0

        r_inst = client.post(
            "/api/skills/install",
            json={
                "archive_b64": base64.b64encode(r_exp.content).decode("ascii"),
                "overwrite": True,
            },
        )
        assert r_inst.status_code == 200
        assert r_inst.json()["ok"] is True
        assert r_inst.json()["skill"]["id"] == "portable-dustbin"


def test_incompatible_skill_rejected_for_manifest():
    registry = SkillRegistry(SKILLS_DIR)
    rover = RobotManifest.from_yaml(MANIFESTS_DIR / "security_rover.yaml")
    registry.grant_permissions("portable-dustbin", ["navigation", "intake"])

    ver = registry.verify_skill("portable-dustbin", rover)
    assert ver.compatible is False
    assert ver.valid is False
    assert "item_collection" in ver.missing_capabilities

    with TestClient(app) as client:
        client.post("/api/manifests/select", json={"manifest_id": "security_rover"})
        r_run = client.post(
            "/api/skills/portable-dustbin/run",
            json={"grant_permissions": True},
        )
        assert r_run.status_code == 400
        assert r_run.json()["ok"] is False
        assert r_run.json()["status"] == "incompatible_manifest"
        assert "item_collection" in r_run.json()["missing_capabilities"]

        # Restore dustbin_bot and clean permissions
        client.post("/api/manifests/select", json={"manifest_id": "dustbin_bot"})
        skill_registry.revoke_permissions("portable-dustbin")
