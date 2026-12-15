# Sprint 4 — Backend Validation, Integration & Qualification Release

Goal: stabilize all four workstreams; BE1 hoàn thiện FE và full-stack E2E, BE2–BE4 chỉ BE. No benchmark or new research scope.

## BE-13 — Data & Evidence Regression (BE1)

- Fix data/API bugs from FE integration; one seed/reset command for three schema variants and sample inputs with clear schema; reset must be local-only and operate on explicit demo path. Preserve raw hash.
- Run happy and repair fixtures; verify resulting domain data independently with expected amounts, not copy actual output as expected. Test malformed file, unknown ID, allocation conflicts, raw untouched. Provide before/after JSON for FE demo.
Acceptance: reset → import → simulate consistent, fixture business outcome known, no DB corruption on fail.
- Run all three source schemas, 1–1/1–n, partial/reversal/duplicate, mapping confirmation and eligible evidence/report totals; preserve raw hashes. Fix own imports/cases/evidence/report routers and document fixture expectations.

## BE-14 — Execution & Security Regression (BE2)

- Review all endpoints for auth, branch scope and unauthorized access to run/evidence/audit. Test self approval, tampered hash, duplicate commit, drift, rollback, denied read/write, current policy changed; confirm local secret config and token expiry.
- Fix concurrency bugs and provide audit receipt timeline for FE. Verify no write path except typed execution or explicit trusted seed/migration. Demo credentials clearly demo-only; no real data.
Acceptance: critical negative tests pass; correct commit matches approved diff; no unauthorized mutation or stale approval commit; audit shows genuine revisions/events.
- Run SMT differential/witness/unknown, capability intersection, cumulative budget, no leak, stale authority, hash-chain verifier, rollback and idempotency tests. Review BE3 kernel hooks and BE4 read/repair boundaries.

## BE-15 — Stateful Simulation & Repair Regression (BE3)

Dependencies: S3 gate, BE-13 fixtures, BE-14 policy/transaction hooks, BE-12 EPCR.
- Regression pinned baseline, FK, DAG/implicit dependencies/resource conflicts, ALWAYS/AT_END, NEW/WORSENED, unexpected side effects, phantom reads and exact simulated-vs-actual diff. Validate successful and failed repair, SPLIT independent vs coupled groups, no mutation of raw/operational DB from simulation.
- Verify all 5 operators with BE4 via genuine solver and simulator; verify expected domain balances independently from engine output. Fix simulation/diff API bugs. Review BE2 commit reuse of exact typed kernel.
Acceptance: functional negative tests pass; actual expected balances and diffs match, repeatable baseline, no stale/unsafe candidate gets approval.

## BE-16 — API Integration, Docker & Recording Handoff (BE4)

Dependencies: BE-13/14/15 for backend release; FE readiness từ BE-13F cho full-stack release.
- Run backend from clean checkout: dependency install, env, seed, server, Swagger/curl; document actual commands and provider setup. Docker Compose backend bắt buộc, healthcheck, persistent volumes, .env.example, dependency lock; no production deploy requirement. Lock API with FE, fix contract/timeout/CORS errors; BE1/BE2/BE3 fix own routers.
- Execute full HTTP happy path with real provider/MCP; controlled invalid-plan scenario through genuine harness, Z3 and commit; safe stop or drift demonstration. Run pytest/ruff configured, save sanitized actual test summary; no fabricated results.
- Provide `docs/demo.md` (or equivalent) with script: reset, accounts, uploads, NL query, trace, approval, audit; coordinate recording with BE1. Separate actual live provider run from controlled scenario, do not present fault injection as spontaneous LLM output. Final release checkpoint only after team confirms actual demo.
Acceptance: FE can consume BE API and complete both happy/repaired flow; repeat from clean seed; no missing mandatory endpoints; backend instructions work; known limitations documented. If FE not ready, BE Swagger E2E still independently verifiable but video release remains blocked.
- Verify live provider/MCP, all five repair operators, independent SPLIT, safe stop/drift and approved transaction via HTTP with real engines. Docker Compose clean checkout and second machine if available; record actual logs. No benchmark.

### BE-13F — Full-stack Release (BE1, trong BE-13)

- Bỏ mock khỏi production build; hoàn thiện bốn màn hình, core inspectors, loading/error/empty states, responsive desktop cho video; FE build/lint/typecheck/test, ít nhất một browser E2E thật (happy path) và kiểm chứng repair/safe stop/drift theo master demo.
- Kiểm tra login khác role, upload/mapping, plan revisions, evidence, diff, approval, commit, report/audit, reset demo từ clean seed. Cung cấp FE run/build commands và env example, tích hợp Docker hoặc hướng dẫn chạy FE với BE Compose.
- Acceptance: video-ready UI dùng API thật; happy và repaired path chạy lại được; lỗi/drift không thành success; known limitations được ghi. BE4 xác nhận full-stack release; không có UI thì chỉ BE gate pass, chưa đủ video gate.

## Exit gate

- Backend gate: all §7 P0 and FR mapping in §8, end-to-end live upload/plan/policy/simulation/approval/commit/audit, actual EPCR repair, safe stop, drift and rollback, repeat commit; all functional/security/integration tests and configured lint pass. Docker runs from clean checkout, seed/reset repeatable, OpenAPI stable.
- Video gate: FE connected and happy/repaired path reproducible if UI recording required; Swagger/curl can demonstrate BE independently. Record actual command results, no benchmark. Disclose demo identity, one retail domain, three schema variants, bounded candidate space, controlled fault injection, no real transfer/production claims. If FE unavailable, report video integration blocker without marking UI done. No core requirement may be silently waived.
