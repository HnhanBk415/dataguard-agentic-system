# Sprint 1 — Foundation: Data, Policy, Simulation & Agent

Goal: BE1 dựng Foundation Checkpoint BE-01A, cả team review; sau đó 4 owner code song song, BE1 kiêm FE. FE nhận OpenAPI sớm. Chưa commit thật, chưa EPCR.

## BE-01 — Foundation, Data Intelligence & FE (BE1)

### BE-01A — Foundation Checkpoint (thực hiện trước)

Thực hiện toàn bộ `docs/FOUNDATION_CHECKPOINT.md`: audit hiện trạng, BE/FE skeleton, config, CI, draft typed contracts/API, migration domain và demo seed cơ bản. BE2/BE3/BE4 review; BE4 duyệt contract integration, BE1 merge khi được phép. Không implement logic ba engine. Gate này phải pass trước dependent merges.

### BE-01B — Data Intelligence Foundation

Dependencies: BE-01A approved shared contracts; phối hợp BE-03 về domain schema và BE-02 về source scope.
- Audit canonical schema, migrations, fixtures; giữ tương thích dữ liệu cũ. Seed A/B/C, P100/P101 như master §5.
- Parse CSV/XLSX/SQLite read-only; validate schema; preview mapping qua synonyms/LLM structured suggestion, admin confirm version cho 3 biến thể schema, integer VND, time normalization, duplicate import fingerprint/provider identity, invalid rows; immutable staging/source_records/payment_source_links/settlement/evidence_edges. Lưu raw hash/row refs.
- Deterministic reconciliation exact order reference, settlement 1–n, partial/duplicate/reversal/ambiguous; case + structured evidence, eligible links, ambiguity chỉ review. Rulebook Markdown → admin-confirmed typed rule config phối hợp BE2, không chạy free text.
- Imports/schema/mapping API; export `reconcile(scope, imports)`, read adapters, evidence registry; cung cấp DB schema và trusted predicates cho BE2/BE3. Không sửa raw hay tự ghi remediation.
Acceptance: seed ba schema/ba branch, imports/mapping confirmation hoạt động; P100 khớp ba đơn đúng, ambiguous/reversal/duplicate có case; source hash unchanged, malformed source fail rõ ràng.

## BE-02 — Policy Enforcement & Demo Identity (BE2)

Dependency: core models, tool registry BE3 + DB read adapter BE1; BE-01A approved shared contracts (stub chỉ test interface trong lúc chờ).
- Trusted principal từ demo accounts config + server-issued expiring token; role requester/approver, scope branch, tenant. Session API. Không cho client tự set authority.
- Effective policy = giao enterprise/user/task; deny thắng allow, default deny. Enforcer kiểm typed args, tool, actual DB resource branch, evidence eligibility, resource scope; structured violation, sanitize feedback. `check(plan,context,conn)` và `authorize_read(...)`.
- Registry predicates và evidence capability cơ bản; không nhận SQL hoặc policy từ LLM. Policy check trước mọi read; write chỉ proposal.
- Chuẩn bị workflow storage schema và API error auth dependencies; typed policy AST, runtime events và cumulative budgets ngay Sprint 1; SMT comparison đầy đủ Sprint 3.
Acceptance: valid A allowed; B denied không leak; forged branch arg denied; missing/sai evidence denied; empty policy deny; requester không tự khai approver; tests cả read/write.
- Versioned policy/rule registry, per-record actual tenant/branch/date, cumulative distinct record/amount limits, capability schema và runtime hooks before-read/sim; test contract với BE3.

## BE-03 — Stateful Simulation Foundation (BE3)

Dependencies: BE-01A approved shared contracts; BE-01 canonical schema/evidence adapter; BE-02 policy hooks. Code với typed fixtures trước khi tích hợp.
- Own typed domain handlers (allocate/status/source-link/review), pre/post contract registry, resource footprint, allowed row/field effects. Dùng registry backend-owned, strict Pydantic args, deterministic time/ID.
- Snapshot mode=ro + SQLite backup, FK ON, isolated clone; DAG scheduler, infer mandatory dependencies, stable ordering; check ALWAYS/AT_END invariants, NEW/WORSENED/UNCHANGED/RESOLVED, hard target constraints, actual effects. Reject cycles/invalid args; no approvable diff on fail.
- Export `Simulator.run(plan, context)` và `execute_plan(conn, ...)` không tự commit/rollback; BE2 dùng cùng kernel S2. Exact diff, initial read dependencies; policy hooks before/after actions. No network/external effects.
Acceptance: P100 allocation 600k passes; >600k denied by actual business verifier even with individually eligible edges; wrong evidence/goal fail; raw/DB gốc hash unchanged; same baseline/time gives same diff.

## BE-04 — Contract Review, Planner & Harness (BE4)

Dependency: review BE-01A cùng BE2/BE3, sau merge checkpoint mới implement planner/harness song song.
- Audit planner và runtime hiện có; review draft BE-01A (strict DAG, immutable goals, errors, run states, OpenAPI examples). BE1 sở hữu bootstrap/config trong checkpoint; BE4 chỉ tích hợp router/runtime sau freeze, không scaffold trùng.
- Planner adapter/provider thật (một provider), FakeLLM test; build typed Plan DAG từ scoped evidence; schema validation, bounded retries, safe error; không cung cấp raw text không scope. LangGraph state graph thật; nếu giữ runtime sẵn có, ADR phải chứng minh semantic tương đương.
- Full read catalogue MCP theo master plan thống nhất BE1/BE2/BE3; live tool loop S2, skeleton/test adapter S1. Harness `prepare` bước policy → simulation với hand-written plan và planner result. Tích hợp health endpoint do BE1 tạo, sử dụng pytest/lint đã thiết lập.
Acceptance: OpenAPI handoff có endpoint/response/error shape; health chạy; planner valid structured output và invalid tool/args rejected; integration với BE1/BE2/BE3 happy path và denied path; FakeLLM ghi rõ test-only.
- TaskIntent tiếng Việt, date range/branch/clarification, immutable goal refs backend-owned; freeze OpenAPI gồm mapping, match confirm, trace, diff, report.

### BE-01C — Frontend Sprint 1 (BE1, sau BE-01A)

- React + TypeScript + Vite hoặc reuse FE hiện có; routing, layout workspace, API client typed từ OpenAPI, session UI, imports/schema preview/mapping. Mock API chỉ trong dev/test, nhãn rõ, không fake runtime BE.
- Dựng shell cho Agent Workspace, Simulation & Approval, Report & Audit; mock các trạng thái chính từ master §4. Không tự tính logic nghiệp vụ. Xem FRONTEND_GUIDELINES.md S1.
- Acceptance: FE build/lint/typecheck theo config; login và upload/mapping gọi API thật cuối S1; phần chưa sẵn sàng ghi rõ mock/development. Chốt API type generation và CORS với owner.

## Exit gate

- 4 owner ký nhận contracts và OpenAPI trước dependent merges, migrations/seed chạy; chưa implement endpoint thì báo rõ, không fake success.
- Input → plan → policy → sandbox → verified diff; DB gốc không đổi. Scope và allocation negative tests pass. Mọi P0 §7 tương ứng S1 được giữ.
