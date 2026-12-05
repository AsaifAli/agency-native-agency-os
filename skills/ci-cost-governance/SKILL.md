---
name: ci-cost-governance
description: Review CI workflows for reliability, runner cost, concurrency, cache correctness, bounded execution, and visible failure reporting before changing pipeline configuration.
---

# CI Cost and Reliability Governance

Use this skill when reviewing or changing CI/CD workflows.

## Required review

1. Identify every workflow trigger, job, matrix, runner class, dependency, artifact, cache, and external service.
2. Estimate recurring and worst-case runner minutes from configured schedules, matrix fan-out, retries, and concurrency. Mark unknown pricing as unknown; do not invent savings.
3. Prefer free or lower-cost hosted runners for deterministic lint, type checks, unit tests, and lightweight security checks when platform limits and trust boundaries permit.
4. Keep heavy integration, mutation, browser, and performance suites separate where doing so reduces total cost without weakening release gates.
5. Use concurrency groups and cancellation only when cancelling an in-flight run cannot corrupt shared state or hide a required release verification.
6. Check cache keys for correctness and volatility. Never let a cache become a source of truth or cross trust boundaries.
7. Detect sleeps on paid runners, unbounded retries, excessive matrix fan-out, silent-zero scripts, truncated pagination, and missing failure propagation.
8. Keep credentials scoped to the minimum job and step. Use OIDC/short-lived credentials where supported; never print secrets.
9. Preserve required checks. A cost optimization must not silently skip security, migration, tenant-isolation, or release tests.
10. Record the before/after workflow behavior and validate with workflow lint/static checks plus an actual CI run.

## Guardrails

- Do not change repository branch protections, required status checks, billing settings, or deployment permissions.
- Do not add scheduled workflows without explicit owner intent and a documented operational need.
- Do not automatically delete caches, artifacts, environments, or runners.
- Do not treat an external CI audit result as approval to merge or deploy.
- If the impact on correctness, isolation, or release confidence is uncertain, retain the existing gate and report the trade-off.

## Output

Return a concise report containing workflow paths, observed risks, measured or explicitly unknown cost drivers, proposed changes, validation evidence, and rollback steps.
