"""
RoboOS 2.0 Multi-Room Skill Benchmark Runner
============================================
Evaluates every installed `.roboskill` package under `skills/` across 5
deterministic randomized rooms using `SimEvalHarness` and generates
`BENCHMARK_REPORT.md` with Success Rate, Avg Completion Time, and Safety Interventions.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.eval_harness import EvalSummary, SimEvalHarness
from backend.hardware_api import RobotManifest, discover_manifests
from backend.skill_registry import SkillManifest, SkillRegistry


def _select_compatible_manifest(
    skill: SkillManifest,
    preferred: RobotManifest,
    catalog: Dict[str, RobotManifest],
) -> RobotManifest:
    if not preferred.missing_capabilities(skill.required_capabilities) and (
        not skill.required_kinematics or preferred.kinematics_type in skill.required_kinematics
    ):
        return preferred
    for candidate in catalog.values():
        if not candidate.missing_capabilities(skill.required_capabilities) and (
            not skill.required_kinematics or candidate.kinematics_type in skill.required_kinematics
        ):
            return candidate
    return preferred


def format_benchmark_markdown(
    rows: List[Dict[str, Any]],
    num_rooms: int,
    seed: int,
) -> str:
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    total_skills = len(rows)
    ready_count = sum(1 for r in rows if r["hardware_ready"])
    avg_success = round(
        (sum(r["success_rate"] for r in rows) / total_skills) * 100.0, 1
    ) if total_skills else 0.0
    avg_time = round(
        sum(r["avg_time_to_goal_s"] for r in rows) / total_skills, 2
    ) if total_skills else 0.0
    total_interventions = sum(r["total_safety_interventions"] for r in rows)
    total_violations = sum(r["total_safety_violations"] for r in rows)

    lines: List[str] = [
        "# RoboOS 2.0 Simulation Benchmark Report",
        "",
        f"- **Generated:** {generated_at}",
        f"- **Skills Evaluated:** {total_skills}",
        f"- **Rooms per Skill:** {num_rooms} (deterministic seed `{seed}`)",
        f"- **Overall Pass Rate:** {avg_success:.1f}% ({ready_count}/{total_skills} Hardware Ready)",
        f"- **Total Safety Interventions / Violations:** {total_interventions} / {total_violations}",
        "",
        "## Skill Summary Table",
        "",
        "| Skill ID | Name | Manifest | Success Rate | Avg Completion Time (s) | Safety Interventions | Safety Violations | Hardware Ready |",
        "|---|---|---|---:|---:|---:|---:|:---:|",
    ]

    for r in rows:
        pct = f"{r['success_rate'] * 100.0:.1f}%"
        ready_badge = "PASS" if r["hardware_ready"] else "NEEDS TUNING"
        lines.append(
            f"| `{r['skill_id']}` | {r['skill_name']} | `{r['manifest_id']}` | "
            f"{pct} | {r['avg_time_to_goal_s']:.2f} | "
            f"{r['total_safety_interventions']} | {r['total_safety_violations']} | {ready_badge} |"
        )

    lines.extend(
        [
            f"| **Aggregate ({total_skills} skills)** | - | - | **{avg_success:.1f}%** | **{avg_time:.2f}** | **{total_interventions}** | **{total_violations}** | **{ready_count}/{total_skills}** |",
            "",
            "## Per-Room Scenario Details",
            "",
            "| Skill ID | Room | Mode | Result | Time (s) | Safety Interventions | Safety Violations |",
            "|---|---|---|:---:|---:|---:|---:|",
        ]
    )

    for r in rows:
        for sc in r["scenario_results"]:
            status = "PASS" if sc["success"] else "FAIL"
            lines.append(
                f"| `{r['skill_id']}` | {sc['room_name']} | `{sc.get('goal_mode', '-')}` | "
                f"{status} | {sc['time_to_goal_s']:.2f} | "
                f"{sc.get('safety_interventions', 0)} | {sc['safety_violations']} |"
            )

    lines.append("")
    return "\n".join(lines)


def run_benchmark(
    skills_dir: Optional[Path] = None,
    manifests_dir: Optional[Path] = None,
    default_manifest_name: str = "dustbin_bot",
    num_rooms: int = 5,
    seed: int = 42,
    output_path: Optional[Path] = None,
    reports_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run SimEvalHarness across all installed skills and write BENCHMARK_REPORT.md."""
    s_dir = skills_dir or (ROOT_DIR / "skills")
    m_dir = manifests_dir or (ROOT_DIR / "manifests")
    out_file = output_path or (ROOT_DIR / "BENCHMARK_REPORT.md")

    registry = SkillRegistry(s_dir)
    skills = registry.scan()
    if not skills:
        raise RuntimeError(f"No .roboskill packages found in {s_dir}")

    catalog = discover_manifests(m_dir)
    if default_manifest_name in catalog:
        preferred = catalog[default_manifest_name]
    elif catalog:
        preferred = next(iter(catalog.values()))
    else:
        raise RuntimeError(f"No robot manifests found in {m_dir}")

    harness = SimEvalHarness(reports_dir=reports_dir)
    rows: List[Dict[str, Any]] = []

    for skill in skills:
        _, bt_doc, _ = registry.get_skill(skill.id)
        manifest = _select_compatible_manifest(skill, preferred, catalog)
        summary: EvalSummary = harness.evaluate_bt(
            bt_doc=bt_doc,
            manifest=manifest,
            skill_id=skill.id,
            num_rooms=num_rooms,
            seed=seed,
            save_report=reports_dir is not None,
        )
        rows.append(
            {
                "skill_id": skill.id,
                "skill_name": skill.name,
                "manifest_id": manifest.robot_id,
                "rooms_tested": summary.rooms_tested,
                "success_rate": summary.success_rate,
                "avg_time_to_goal_s": summary.avg_time_to_goal_s,
                "total_safety_interventions": summary.total_safety_interventions,
                "total_safety_violations": summary.total_safety_violations,
                "hardware_ready": summary.hardware_ready,
                "scenario_results": summary.scenario_results,
            }
        )

    report_md = format_benchmark_markdown(rows, num_rooms=num_rooms, seed=seed)
    out_file.write_text(report_md, encoding="utf-8")

    return {
        "output_path": str(out_file),
        "skills_evaluated": len(rows),
        "rooms_per_skill": num_rooms,
        "seed": seed,
        "all_hardware_ready": all(r["hardware_ready"] for r in rows),
        "rows": rows,
        "markdown": report_md,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run RoboOS 2.0 5-room Sim-Eval across all installed .roboskill packages"
    )
    parser.add_argument("--manifest", default="dustbin_bot", help="Preferred robot manifest key")
    parser.add_argument("--rooms", type=int, default=5, help="Randomized rooms per skill")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic room RNG seed")
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT_DIR / "BENCHMARK_REPORT.md",
        help="Markdown output report path",
    )
    args = parser.parse_args(argv)

    result = run_benchmark(
        default_manifest_name=args.manifest,
        num_rooms=args.rooms,
        seed=args.seed,
        output_path=args.output,
    )

    print(f"Benchmarked {result['skills_evaluated']} skills x {result['rooms_per_skill']} rooms -> {result['output_path']}")
    for r in result["rows"]:
        print(
            f"  - {r['skill_id']:<20} | success={r['success_rate']*100:5.1f}% | "
            f"avg_time={r['avg_time_to_goal_s']:4.2f}s | interventions={r['total_safety_interventions']} | "
            f"violations={r['total_safety_violations']} | ready={r['hardware_ready']}"
        )
    return 0 if result["all_hardware_ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
