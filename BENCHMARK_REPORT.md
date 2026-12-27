# RoboOS 2.0 Simulation Benchmark Report

- **Generated:** 2026-12-27 11:44 UTC
- **Skills Evaluated:** 6
- **Rooms per Skill:** 5 (deterministic seed `42`)
- **Overall Pass Rate:** 100.0% (6/6 Hardware Ready)
- **Total Safety Interventions / Violations:** 6 / 0

## Skill Summary Table

| Skill ID | Name | Manifest | Success Rate | Avg Completion Time (s) | Safety Interventions | Safety Violations | Hardware Ready |
|---|---|---|---:|---:|---:|---:|:---:|
| `auto-dock-rover` | Auto-Dock Rover | `dustbin-bot-v1` | 100.0% | 2.00 | 0 | 0 | PASS |
| `autonomous-sweeper` | Autonomous Sweeper | `dustbin-bot-v1` | 100.0% | 4.89 | 0 | 0 | PASS |
| `perimeter-guard` | Perimeter Guard | `dustbin-bot-v1` | 100.0% | 2.00 | 0 | 0 | PASS |
| `portable-dustbin` | Portable Dustbin | `dustbin-bot-v1` | 100.0% | 3.17 | 0 | 0 | PASS |
| `proximity-sentry` | Proximity Sentry | `dustbin-bot-v1` | 100.0% | 2.00 | 0 | 0 | PASS |
| `square-patrol` | Square Patrol | `dustbin-bot-v1` | 100.0% | 2.00 | 6 | 0 | PASS |
| **Aggregate (6 skills)** | - | - | **100.0%** | **2.68** | **6** | **0** | **6/6** |

## Per-Room Scenario Details

| Skill ID | Room | Mode | Result | Time (s) | Safety Interventions | Safety Violations |
|---|---|---|:---:|---:|---:|---:|
| `auto-dock-rover` | Eval Room #1 (Seed 42) | `patrol` | PASS | 2.00 | 0 | 0 |
| `auto-dock-rover` | Eval Room #2 (Seed 42) | `patrol` | PASS | 2.00 | 0 | 0 |
| `auto-dock-rover` | Eval Room #3 (Seed 42) | `patrol` | PASS | 2.00 | 0 | 0 |
| `auto-dock-rover` | Eval Room #4 (Seed 42) | `patrol` | PASS | 2.00 | 0 | 0 |
| `auto-dock-rover` | Eval Room #5 (Seed 42) | `patrol` | PASS | 2.00 | 0 | 0 |
| `autonomous-sweeper` | Eval Room #1 (Seed 42) | `sweeper` | PASS | 5.15 | 0 | 0 |
| `autonomous-sweeper` | Eval Room #2 (Seed 42) | `sweeper` | PASS | 4.00 | 0 | 0 |
| `autonomous-sweeper` | Eval Room #3 (Seed 42) | `sweeper` | PASS | 5.70 | 0 | 0 |
| `autonomous-sweeper` | Eval Room #4 (Seed 42) | `sweeper` | PASS | 5.40 | 0 | 0 |
| `autonomous-sweeper` | Eval Room #5 (Seed 42) | `sweeper` | PASS | 4.20 | 0 | 0 |
| `perimeter-guard` | Eval Room #1 (Seed 42) | `patrol` | PASS | 2.00 | 0 | 0 |
| `perimeter-guard` | Eval Room #2 (Seed 42) | `patrol` | PASS | 2.00 | 0 | 0 |
| `perimeter-guard` | Eval Room #3 (Seed 42) | `patrol` | PASS | 2.00 | 0 | 0 |
| `perimeter-guard` | Eval Room #4 (Seed 42) | `patrol` | PASS | 2.00 | 0 | 0 |
| `perimeter-guard` | Eval Room #5 (Seed 42) | `patrol` | PASS | 2.00 | 0 | 0 |
| `portable-dustbin` | Eval Room #1 (Seed 42) | `follow_user` | PASS | 4.20 | 0 | 0 |
| `portable-dustbin` | Eval Room #2 (Seed 42) | `follow_user` | PASS | 4.15 | 0 | 0 |
| `portable-dustbin` | Eval Room #3 (Seed 42) | `follow_user` | PASS | 2.35 | 0 | 0 |
| `portable-dustbin` | Eval Room #4 (Seed 42) | `follow_user` | PASS | 1.60 | 0 | 0 |
| `portable-dustbin` | Eval Room #5 (Seed 42) | `follow_user` | PASS | 3.55 | 0 | 0 |
| `proximity-sentry` | Eval Room #1 (Seed 42) | `sentry` | PASS | 2.00 | 0 | 0 |
| `proximity-sentry` | Eval Room #2 (Seed 42) | `sentry` | PASS | 2.00 | 0 | 0 |
| `proximity-sentry` | Eval Room #3 (Seed 42) | `sentry` | PASS | 2.00 | 0 | 0 |
| `proximity-sentry` | Eval Room #4 (Seed 42) | `sentry` | PASS | 2.00 | 0 | 0 |
| `proximity-sentry` | Eval Room #5 (Seed 42) | `sentry` | PASS | 2.00 | 0 | 0 |
| `square-patrol` | Eval Room #1 (Seed 42) | `patrol` | PASS | 2.00 | 1 | 0 |
| `square-patrol` | Eval Room #2 (Seed 42) | `patrol` | PASS | 2.00 | 1 | 0 |
| `square-patrol` | Eval Room #3 (Seed 42) | `patrol` | PASS | 2.00 | 2 | 0 |
| `square-patrol` | Eval Room #4 (Seed 42) | `patrol` | PASS | 2.00 | 1 | 0 |
| `square-patrol` | Eval Room #5 (Seed 42) | `patrol` | PASS | 2.00 | 1 | 0 |
