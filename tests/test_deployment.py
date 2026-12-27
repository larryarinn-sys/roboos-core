"""Deployment readiness & CLI utility tests (offline fallback, serial hardware test, benchmark)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from backend.planner import Planner
from scripts.hardware_test import run_hardware_test
from scripts.run_benchmark import run_benchmark

ROOT_DIR = Path(__file__).resolve().parent.parent


def test_env_example_and_offline_llm_fallback(monkeypatch):
    env_file = ROOT_DIR / ".env.example"
    assert env_file.exists(), ".env.example must exist"
    content = env_file.read_text(encoding="utf-8")
    assert "ROBOOS_LLM_PROVIDER=ollama" in content
    assert "OLLAMA_MODEL=qwen2.5-coder:7b" in content
    assert "deepseek" in content and "gemini" in content and "openai" in content

    # Verify offline fallback succeeds even when Ollama or cloud endpoints are unreachable
    monkeypatch.setenv("ROBOOS_LLM_PROVIDER", "ollama")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("OLLAMA_MODEL", "qwen2.5-coder:7b")

    planner = Planner()
    res = asyncio.run(planner.plan_async("Follow me at 1.5m and collect trash"))
    assert res["accepted"] is True
    assert res["valid"] is True
    assert res["provider"] == "local"
    assert "behavior_tree" in res

    monkeypatch.setenv("ROBOOS_LLM_PROVIDER", "openai")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    res_cloud = asyncio.run(planner.plan_async("Patrol the perimeter"))
    assert res_cloud["accepted"] is True
    assert res_cloud["valid"] is True
    assert res_cloud["provider"] == "local"


def test_hardware_test_mock_serial_under_100ms():
    result = run_hardware_test(use_mock=True, max_latency_ms=100.0, pings=5)
    assert result["passed"] is True, f"Hardware test failed: {result}"
    assert result["mode"] == "mock_virtual_serial"
    assert result["heartbeat_max_ms"] < 100.0
    assert result["estop_latency_ms"] < 100.0
    assert result["safety_clamp_ok"] is True
    assert result["estop_blocked_ok"] is True


def test_run_benchmark_generates_clean_report(tmp_path: Path):
    out_report = tmp_path / "BENCHMARK_REPORT.md"
    result = run_benchmark(num_rooms=5, seed=42, output_path=out_report)
    assert result["skills_evaluated"] >= 6
    assert result["all_hardware_ready"] is True
    assert out_report.exists()

    md = out_report.read_text(encoding="utf-8")
    assert "| Skill ID | Name | Manifest | Success Rate | Avg Completion Time (s) | Safety Interventions |" in md
    assert "portable-dustbin" in md
    assert "autonomous-sweeper" in md
