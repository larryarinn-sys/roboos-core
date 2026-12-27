"""Automated test suite for RoboOS Core."""

import asyncio
import io
from pathlib import Path
import unittest
import zipfile

from fastapi.testclient import TestClient

from backend.ai_translator import explain_code, translate_idea
from backend.main import CodeRequest, app, explain_script, export_hardware_bundle, get_status
from backend.maps import MAPS
from backend.pathfinder import GridPathfinder
from backend.presets import PRESETS
from backend.sandbox import compile_sandboxed_script, validate_ast
from backend.simulator import RoomSimulator


class RoboOSTestSuite(unittest.TestCase):
    def test_sandbox_blocks_dangerous_code(self):
        dangerous = [
            "import os\ndef run_step(r, s): os.system('ls')",
            "import subprocess\ndef run_step(r, s): pass",
            "from sys import exit\ndef run_step(r, s): pass",
            "def run_step(r, s): eval('1+1')",
            "def run_step(r, s): open('/etc/passwd')",
            "def run_step(r, s): ().__class__.__bases__",
            "def wrong_fn(r, s): pass",
            "def run_step(r): pass",
        ]
        for script in dangerous:
            res = validate_ast(script)
            self.assertFalse(res.valid, f"Should have blocked: {script}")
            self.assertIsNotNone(res.error)
            self.assertIsNotNone(res.line)

    def test_pathfinder_routes_around_walls(self):
        cfg = MAPS["smart_home"]
        pf = GridPathfinder(cfg["room_width"], cfg["room_height"], cfg["obstacles"])
        # Direct path from (1.3, 1.3) to (7.8, 1.3) is blocked by Hall Wall (y=0..2.5)
        path = pf.find_path(1.3, 1.3, 7.8, 1.3)
        self.assertGreaterEqual(len(path), 2, "Should route around Hall Wall through doorway")
        self.assertAlmostEqual(path[-1][0], 7.8, delta=0.4)
        self.assertAlmostEqual(path[-1][1], 1.3, delta=0.4)

    def test_all_presets_run_and_dock_charging_works(self):
        for preset in PRESETS:
            sim = RoomSimulator(map_id="studio_lab")
            fn, val = compile_sandboxed_script(preset["code"], lambda m: sim.add_log("SCRIPT", m))
            self.assertTrue(val.valid, f"Preset {preset['id']} invalid: {val.error}")
            self.assertIsNotNone(fn)
            sim.active_fn = fn
            sim.state = "RUNNING"
            if preset["id"] == "perimeter_guard":
                sim.move_user(7.1, 4.5)
            for _ in range(80):
                sim.step()
            self.assertEqual(sim.state, "RUNNING", f"Preset {preset['id']} errored: {sim.last_error}")

        # Regression: Autonomous Sweeper on Smart Home (must cross Hall Wall via A* without hitting tracer limit)
        sweeper = next(p for p in PRESETS if p["id"] == "autonomous_sweeper")
        sh_sim = RoomSimulator(map_id="smart_home")
        fn, val = compile_sandboxed_script(sweeper["code"], lambda m: sh_sim.add_log("SCRIPT", m))
        self.assertTrue(val.valid)
        sh_sim.active_fn = fn
        sh_sim.state = "RUNNING"
        for _ in range(220):
            sh_sim.step()
        self.assertEqual(sh_sim.state, "RUNNING", f"Smart Home sweeper errored: {sh_sim.last_error}")
        self.assertGreaterEqual(sh_sim.collected_count, 2)

        # Infinite loop inside user script must still abort cleanly
        bad_fn, bad_val = compile_sandboxed_script("def run_step(robot, sensors):\n    while True:\n        pass\n")
        self.assertTrue(bad_val.valid)
        sh_sim.active_fn = bad_fn
        sh_sim.state = "RUNNING"
        sh_sim.step()
        self.assertEqual(sh_sim.state, "ERROR")
        self.assertIn("infinite loop", sh_sim.last_error or "")

        # Charging dock replenishment test
        sim = RoomSimulator()
        sim.battery = 50.0
        dock = sim.charging_dock
        sim.move_robot(dock["x"], dock["y"])
        sim.manual_drive(0.0, 0.0)
        self.assertTrue(sim.is_docked)
        self.assertGreater(sim.battery, 50.0)

        # Custom obstacle placement & removal test
        obs = sim.add_obstacle(5.0, 5.0)
        self.assertIsNotNone(obs)
        self.assertTrue(sim.remove_obstacle_at(5.0, 5.0))

    def test_compositional_ai_compiler_and_explainer(self):
        prompts = [
            "Follow me at 2m, collect trash, and return to dock when battery < 30%",
            "Patrol in a triangle with red LED at slow speed",
            "Sweep all trash then return to dock",
            "Guard the perimeter and say 'Area Clear'",
            "Go to dock",
        ]

        async def _run():
            for p in prompts:
                out = await translate_idea(p)
                self.assertTrue(out["valid"], f"Failed prompt {p}: {out}")
                self.assertGreaterEqual(len(out["traits"]), 1)
                exp = explain_code(out["code"])
                self.assertTrue(exp["valid"])
                self.assertGreaterEqual(len(exp["bullets"]), 1)

        asyncio.run(_run())

    def test_api_handlers_and_hardware_bundle(self):
        async def _run():
            status = await get_status()
            self.assertEqual(len(status["maps"]), 4)
            self.assertEqual(len(status["presets"]), 6)

            exp = await explain_script(CodeRequest(code=PRESETS[0]["code"]))
            self.assertTrue(exp["valid"])

            resp = await export_hardware_bundle()
            chunks = []
            async for chunk in resp.body_iterator:
                chunks.append(chunk)
            raw = b"".join(chunks)
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                names = set(zf.namelist())
                self.assertTrue(
                    {"control_loop.py", "deploy_runner.py", "hardware_api.py", "hardware_drivers.py"}.issubset(names)
                )

        asyncio.run(_run())

    def test_frontend_modular_assets_served(self):
        root_dir = Path(__file__).resolve().parent.parent
        self.assertFalse((root_dir / "frontend" / "app.js").exists())

        with TestClient(app) as client:
            index_resp = client.get("/")
            self.assertEqual(index_resp.status_code, 200)
            html = index_resp.text
            self.assertIn("src/main.js", html)
            self.assertIn('type="module"', html)
            self.assertNotIn("app.js", html)

            legacy_resp = client.get("/static/app.js")
            self.assertEqual(legacy_resp.status_code, 404)

            module_paths = [
                "/static/src/main.js",
                "/static/src/api/ws_client.js",
                "/static/src/components/TopBar.js",
                "/static/src/components/WindowFrame.js",
                "/static/src/apps/CommandTerminal.js",
                "/static/src/apps/ViewportApp.js",
                "/static/src/apps/InspectorApp.js",
                "/static/src/apps/HardwareManager.js",
                "/static/src/apps/SkillStoreApp.js",
            ]
            for asset_path in module_paths:
                resp = client.get(asset_path)
                self.assertEqual(resp.status_code, 200, f"Failed to fetch {asset_path}")
                content_type = resp.headers.get("content-type", "").lower()
                self.assertTrue(
                    "application/javascript" in content_type or "text/javascript" in content_type,
                    f"Unexpected content-type for {asset_path}: {content_type}",
                )

    def test_end_to_end_http_and_websocket_flow(self):
        with TestClient(app) as client:
            status_resp = client.get("/api/status")
            self.assertEqual(status_resp.status_code, 200)
            status_data = status_resp.json()
            self.assertIn("maps", status_data)
            self.assertIn("safety_status", status_data)

            manifests_resp = client.get("/api/manifests")
            self.assertEqual(manifests_resp.status_code, 200)
            manifests_data = manifests_resp.json()
            self.assertIn("manifests", manifests_data)
            self.assertGreaterEqual(len(manifests_data["manifests"]), 3)

            skills_resp = client.get("/api/skills")
            self.assertEqual(skills_resp.status_code, 200)
            skills_data = skills_resp.json()
            self.assertIn("skills", skills_data)
            self.assertGreaterEqual(len(skills_data["skills"]), 1)

            gen_resp = client.post(
                "/api/generate",
                json={"prompt": "Follow me at 1.5m", "provider": "local"},
            )
            self.assertEqual(gen_resp.status_code, 200)
            gen_data = gen_resp.json()
            self.assertTrue(gen_data.get("valid"), f"Unexpected generate response: {gen_data}")

            eval_resp = client.post(
                "/api/eval/run",
                json={"skill_id": "portable-dustbin", "num_rooms": 5, "seed": 42},
            )
            self.assertEqual(eval_resp.status_code, 200)
            eval_data = eval_resp.json()
            self.assertEqual(eval_data.get("rooms_tested"), 5)
            self.assertIn("success_rate", eval_data)
            self.assertIn("hardware_ready", eval_data)
            self.assertEqual(len(eval_data.get("scenario_results", [])), 5)

            with client.websocket_connect("/ws") as ws:
                frame = ws.receive_json()
                self.assertIn("safety_status", frame)
                self.assertIn("bt_trace", frame)


if __name__ == "__main__":
    unittest.main()
