# DataGuard — Advanced MVP Full-stack Implementation Plan

Phiên bản 6.0 · 1 Full-stack (BE1 + FE) + 3 Core Backend (BE2–BE4) · 4 Sprint ngắn (không mặc định mỗi Sprint một tuần).

## 1. Scope và cách sử dụng

Mục tiêu: triển khai đầy đủ Advanced MVP end-to-end (Backend + Frontend), không giới hạn core tech vì thời gian vòng loại. Bốn thành viên sử dụng AI coding assistants để implement, review và chạy test. BE1 kiêm toàn bộ FE, dựng Foundation Checkpoint trước; BE2/BE3/BE4 chỉ code Backend. Đây là kế hoạch thực thi chính thức thay thế v2–v5, không chạy legacy song song. FR-20 và các mục tiêu số liệu nghiên cứu liên quan được hoãn; giữ toàn bộ FR-01–19 và FR-21 trong scope vòng loại. Đặc tả gốc `ADVANCED_MVP.md` là nguồn yêu cầu nghiệp vụ; file này và các sprint cụ thể hóa phần BE. Khi xung đột phải báo và thống nhất contract, không tự giảm yêu cầu.

**P0 bắt buộc:** FR-01–FR-17, FR-19 và FR-21 của đặc tả gốc: ingest CSV/XLSX/SQLite, mapping có admin xác nhận, 3 biến thể schema cùng domain, đối soát 1–1/1–n và partial/duplicate/reversal; provenance/capability graph; Agent thật dùng scoped MCP; typed policy DSL, Z3 non-escalation/witness và runtime enforcement theo event; stateful simulation DAG, ALWAYS/AT_END invariants, resource footprints và exact diff; EPCR đủ 5 operators, Z3 Optimize với hard constraints, safe partial completion; approval/revalidation/transaction/audit/idempotency; API, report, Docker Compose. Bổ sung allocation nhiều nguồn vào một đơn khi có evidence rõ và source linking có kiểm chứng; không tự tạo tiền hoặc suy diễn edge. Hash-chain audit bắt buộc trong plan này (checkpoint độc lập là P1).

**Loại trừ theo yêu cầu:** FR-20 benchmark, baselines, ablation, nghiên cứu thực nghiệm và dataset đánh giá. **FR-18 vẫn bắt buộc:** BE1 phụ trách UI theo FRONTEND_GUIDELINES.md và 4 sprint; BE2–BE4 không implement FE, vẫn cung cấp toàn bộ API/trace/diff/evidence. Không bắt buộc triển khai cloud/production infra; Docker chạy local là yêu cầu release. Không multi-agent, arbitrary SQL, real transfers, fine-tuning hay general IFC. Functional/integration/security tests và demo fixtures không phải benchmark, vẫn bắt buộc. Không tuyên bố novelty hoặc số liệu chưa đo.

## 2. Nhân sự và trách nhiệm

| Owner | Module chính | API adapter chịu trách nhiệm | Reviewer chính |
|---|---|---|---|
| BE1 — Full-stack | skeleton, core contracts (draft), data_engine, reconciliation, evidence, domain migrations, frontend | imports, schema/mapping, cases, evidence, match confirmation, report, FE API client | BE3 (data), BE4 (contracts/FE) |
| BE2 — Policy & Secure Execution | policy, identity, execution, audit, workflow migrations | session, rules validation, approval, commit, audit | BE4 |
| BE3 — Stateful Simulation | simulation, verification, typed tool handlers, resource analysis | diff, simulation trace adapter | BE2 |
| BE4 — Agent & EPCR (đề xuất Tech Lead) | planner, MCP client/server, repair, harness, shared contract review | runs, retry, trace, OpenAPI runtime integration | BE1 |

Mỗi owner có 1 task lớn/sprint, tổng 16 task; có thể chia PR nhỏ theo module. BE1 dựng skeleton và draft contracts/OpenAPI ở BE-01A (subtask của BE-01); BE4 điều phối review, cả 4 owner sign-off trước khi BE1 merge; BE1 là editor duy nhất của shared models trong checkpoint, BE4 kiểm soát thay đổi sau freeze cùng owner liên quan; BE1 sở hữu migration domain, BE2 migration workflow, BE3 sở hữu typed handler registry và shared simulation/commit execution kernel. BE2 gọi kernel BE3 trong transaction, không viết lại handler; BE4 gọi service interfaces, không tự sửa logic data/policy/simulation. BE1 xây evidence graph; BE2 kiểm tra capability/provenance trên graph đó; BE3 xuất resource footprints và actual state; BE4 dùng chúng trong EPCR. API router do owner viết, BE4 đăng ký và tích hợp. Không để nhiều AI sửa cùng shared contracts/migrations; review cross-owner trước khi thay đổi. Mỗi người review code và test thực tế do AI tạo. Nếu owner bị chặn, dùng typed test doubles chỉ trong tests, không merge runtime mock success.

| Sprint | BE1 | BE2 | BE3 | BE4 |
|---|---|---|---|---|
| S1 | BE-01 Foundation checkpoint + Data + FE shell | BE-02 Policy foundation | BE-03 Simulation foundation | BE-04 Contract review + Planner + Harness |
| S2 | BE-05 Evidence & data API + FE happy path | BE-06 Approval, Commit, Audit | BE-07 Verification & diff | BE-08 MCP, Harness, Run API |
| S3 | BE-09 Confirmed matching & eligible evidence + FE core inspectors | BE-10 SMT & provenance enforcement | BE-11 Resource graph & simulation repair | BE-12 EPCR & recovery integration |
| S4 | BE-13 Data validation + Full-stack E2E | BE-14 Security regression | BE-15 Simulation/repair regression | BE-16 E2E & release |

Các dependency trong cùng Sprint là thứ tự tích hợp, không bắt buộc chờ toàn bộ task upstream mới code; freeze interface trước, viết test độc lập rồi tích hợp. S1–S3 kết thúc bằng gate chung; S4 không thêm scope.

### Foundation Checkpoint — trước khi code song song

BE-01A nằm trong BE-01, không phải Sprint thứ năm. Xem `docs/FOUNDATION_CHECKPOINT.md`. BE1 audit, scaffold phần thiếu, draft schema/API/models; BE2/BE3/BE4 review các boundary liên quan. Sau sign-off, merge một PR foundation vào main; cả 4 người rebase/branch từ checkpoint. BE-01B và BE-02/03/04 chạy song song. Chưa có engine thật thì endpoint trả not implemented/readiness rõ ràng, không trả success giả. BE1 có thêm FE trong từng Sprint; dùng AI theo từng subtask/PR, không giao toàn repo một lần. Không tự giảm scope nếu workload lớn; chia việc review/integration, báo blockers.

## 3. Kiến trúc Backend Advanced MVP

Python + Pydantic + FastAPI + SQLite + pandas/openpyxl + Z3 + một LLM provider cấu hình qua env; MCP read-only; LangGraph (runtime tương đương chỉ qua ADR như §7.4). Dùng package hiện có sau audit, không scaffold trùng. Không cần Redis, vector DB, microservices hay queue cho demo. FastAPI là quyết định đề xuất để tách BE/FE, không giả định repo đã có.

```mermaid
flowchart TD
  U[Frontend REST API] --> I[Task and Data Intake]
  I --> D[Reconciliation and Evidence]
  D --> P[LLM Agent Planner]
  P -->|Scoped reads| MCP[MCP Read Gateway]
  MCP --> G[Policy Enforcement Engine]
  G -->|Authorized read| D
  D -->|Scoped results| P
  P --> C[Typed Plan DAG]
  C --> G
  G -->|Authorized plan| S[Stateful Simulation Engine]
  G -->|Repairable violation| E[EPCR - Z3 Plan Repair]
  S -->|Repairable violation| E
  E -->|Revised plan| C
  E -->|No feasible repair| X[Needs Review]
  G -->|Fatal violation| X
  S -->|Verified| A[Human Approval]
  A -->|Approved| V[Revalidation and Atomic Commit]
  A -->|Rejected| X
  V -->|Drift| N[Refresh and Prepare New Run]
  N --> P
  V -->|Failure| B[Rollback]
  V -->|Success| O[Report and Audit Receipt]
```

### Database

Ưu tiên giữ SQLite hiện có. Domain: branches, orders, payments (raw transaction facts immutable), payment_allocations, review_requests. `orders.payment_status` hoặc projection riêng cho trạng thái đối soát, không sửa trạng thái thanh toán thật của ngân hàng. Amount integer VND; confirmed/reversed khác reconciliation status. Workflow: evidence, imports, runs, packages, approvals, audit_events, commit_log. Nếu chưa có workflow storage, đặt trong cùng SQLite với domain để serialize approval + permission + commit trong một transaction, sandbox chỉ ghi domain và diff domain. Nếu đã có 2 DB, giữ thiết kế cũ khi an toàn: operational commit_log là authoritative receipt, recovery đối chiếu audit, lock order và cơ chế approval/revocation nhất quán phải được test; không tuyên bố atomic xuyên 2 DB. Không thay schema đang chạy nếu chưa audit/migration.

### Contracts chung (freeze S1)

- `Principal`: user_id, tenant_id, roles, branch_ids, permission_version; lấy từ server, không từ LLM/request body.
- `TaskScope`: task_id, tenant, branch IDs, date range, immutable required goals và optional outcomes đã xác nhận.
- `Evidence`: evidence_id, structured relation/claim, source ID/hash/row, record IDs, scope, allowed_uses, eligibility. Matching theo số tiền/ngày chỉ gợi ý review; exact order code + confirmed settlement hoặc xác nhận có quyền mới đủ điều kiện theo rule.
- `Action`: action_id, tool, typed args, evidence_ids, depends_on. `Plan`: plan_id, revision, task_id, actions, goal refs, atomic groups. Validate DAG/size/ID/args strict; không SQL/predicate do LLM cung cấp.
- `ToolContract`: typed args, registry pre/post condition IDs, resource footprint, allowed row/field effects. `Violation`: code, stage, action_id, resource keys, rule, magnitude, repairable, sanitized detail.
- `SimulationResult`: verified, violations, trace, diff, read_dependencies, snapshot identity, simulated_at. Empty diff khi fail, trace vẫn trả được trong scope.
- `ApprovalPackage`: hash canonical plan + diff + deps + evidence versions + policy/rules/contract/schema versions + requester/scope + simulated_at + DB identity.
- `RepairResult`: status, revision, edits, violations, attempts, solver status; `RunOutcome`: run status, plan, simulation, repair trace, approval and receipt refs.

### Tool catalogue bắt buộc

Read tools (MCP): `inspect_schema`, `search_orders`, `search_payments`, `reconcile_records`, `get_record_evidence`, `get_business_rules`, `generate_reconciliation_report`. Search có filter/date/limit/pagination và scope server. Có thể giữ `read_orders`/`read_payments` làm adapter tương thích, không thay thế chức năng tìm kiếm. Write proposals: `allocate_payment(payment_id,order_id,amount_vnd)`, `update_payment_status(order_id,status)`, `link_source_record(source_record_id,payment_id)`, `create_review_case(order_id,payment_id,reason_code)` (alias review_request nếu repo đã có). `link_source_record` chỉ gắn raw representation trùng được chứng minh cùng provider identity, không xóa hay sửa raw. Reassign/release allocation chỉ qua typed remediation nếu rule/evidence cho phép và có lịch sử; không bắt buộc sửa/xóa lịch sử thanh toán. MCP chỉ có read tool thật; write proposals là structured output, private handlers dùng chung simulation/commit. Deterministic ID/time, không external side effects.

### Business rules

Allocation chỉ dùng confirmed unreversed payment và eligible evidence đúng quan hệ; branch/currency đúng; tổng allocation cũ hợp lệ + mới theo payment <= effective payment amount, theo order <= total payable (không so tổng với outstanding đã trừ cũ lần nữa); paid/reconciled chỉ khi đủ số tiền và không có blocker; review không đồng nghĩa paid. So vi phạm NEW/WORSENED với baseline, không bỏ qua lỗi nặng hơn trên cùng key. Existing invalid unrelated records có thể giữ nguyên, không cho tạo vi phạm mới; hard invariants trên affected resources phải đạt. Raw source immutable. Resource conflicts dùng chung payment/order kể cả DAG không nối.

## 4. API contract giao FE ngay Sprint 1

Prefix `/api/v1`. FastAPI OpenAPI ở `/openapi.json` và Swagger `/docs`. Trả JSON; timestamp ISO 8601 UTC, amount integer, stable error `{code,message,request_id}`. FE không cần chờ EPCR mới code, dùng example payload/mock riêng có ghi rõ. Backend thật không trả mock success. BE1 draft response shape và FE client ở BE-01A; BE4 cùng các owner review/freeze, sau đó owner router cập nhật spec có review và báo BE1 mọi thay đổi.

| Method / path | Request chính | Response chính | Owner / sẵn sàng |
|---|---|---|---|
| POST /session | demo username/password | token, user, roles, branches | BE2 S1 |
| POST /imports | multipart file, source_type | import_id, row_count, warnings | BE1 S1 |
| GET /imports/{id} | — | import metadata | BE1 S1 |
| GET /imports/{id}/schema | — | schema preview, mapping proposal | BE1 S1 |
| PUT /imports/{id}/mapping | typed mapping, source_version | confirmed mapping version | BE1 S1 |
| POST /rules/validate | typed rule proposal | validation errors (not activation) | BE2 S3 |
| POST /runs/{id}/matches/confirm | candidate_id, decision, expected_version | confirmed evidence, new run if needed | BE1 S3 |
| POST /runs | query, import_ids, branch_ids, date range | run_id, status | BE4 S2 |
| GET /runs/{id} | — | status, plan, violations, trace, diff, edits, package_hash, receipt | BE4 S2 |
| GET /runs/{id}/cases | — | cases, amount, evidence refs | BE1 S2 |
| GET /runs/{id}/evidence/{eid} | — | scoped source refs/claim/eligibility | BE1 S2 |
| POST /runs/{id}/decision | package_hash, approved, reason | approval status | BE2 S2 |
| POST /runs/{id}/commit | package_hash | receipt or drift/rollback result | BE2 S2 |
| POST /runs/{id}/retry | — | new run_id, parent_run_id | BE4 S3 |
| GET /runs/{id}/trace | — | scoped graph events/violations/solver witness | BE4 S3 |
| GET /runs/{id}/plans/{rev}/diff | — | predicted/committed diff and type | BE3 S2 |
| GET /runs/{id}/report | format=json or markdown | actual outcomes and unresolved amounts | BE1 S2 |
| GET /runs/{id}/audit | — | scoped timeline + receipt | BE2 S2 |
| GET /health | — | ready status (no secrets) | BE1 BE-01A, BE4 tích hợp S4 |

`POST /runs` gọi prepare đồng bộ cho dataset demo, bounded provider timeout; persist run và trả kết quả; FE loading trong request rồi GET detail. Không cần queue/background jobs; nếu HTTP timeout, use request id/idempotency key để tra lại thay vì tạo trùng. `POST /runs` hỗ trợ idempotency key theo principal và input hash, conflict nếu key reuse khác payload. Nếu thời gian thực tế buộc chuyển sang async, ADR trước, giữ run status contract. Demo CLI/seed chỉ local admin, không expose endpoint reset public.

```json
{
  "run_id":"RUN-example", "status":"AWAITING_APPROVAL", "revision":1,
  "plan":{"actions":[]}, "cases":[], "violations":[], "trace":[],
  "diff":[], "repairs":[], "package_hash":"example-hash", "receipt":null,
  "parent_run_id":null
}
```
Ví dụ shape, không phải response nghiệm thu; actual verified non-empty diff mới cần approval. Trạng thái: PREPARING, AWAITING_APPROVAL, APPROVED, NEEDS_REVIEW, SAFE_STOP, NOTHING_TO_DO, REJECTED, DRIFTED, ROLLED_BACK, COMMITTED, PARTIAL_COMPLETED, FAILED. `APPROVED` chưa phải COMMITTED. Vi phạm nghiệp vụ là kết quả run, không phải HTTP 500. 401 thiếu auth, 403 role, 404 resource không tồn tại hoặc ngoài scope, 409 stale package/illegal transition, 422 payload invalid. Server kiểm quyền mọi endpoint và lọc evidence/audit/error. Demo identity từ config server + password hash/token expiry, không nhận role/branch authority tự khai. CORS chỉ allow FE origin config, bind localhost mặc định.

## 5. Demo fixtures và các luồng bắt buộc

Seed domain: branch A, orders A101 250k, A102 200k, A103 150k, A104 200k; branch B order B201 150k. Payment P100 confirmed 600k, settlement xác nhận A101/A102/A103; P101 confirmed 200k, evidence A104. Amount integer VND; không có allocation ban đầu. Thêm chi nhánh C và user A+B/task A để test scope; hai tài khoản requester/approver khác nhau trong A. Dữ liệu nghiệp vụ synthetic có ba biến thể header/schema, một bộ seed hàng nghìn bản ghi để chạy smoke (không phải dataset benchmark).

- Happy path: query đối soát A → scoped LLM read → typed plan → policy → snapshot → diff → approval → commit đúng 800k; raw source giữ nguyên. Repeat commit với cùng idempotency key và payload trả cùng receipt, không ghi lần hai.
- Repair path: planner có đề xuất P100 dùng thêm 200k cho A104; engine phát hiện over-allocation/evidence mismatch; EPCR chọn P101 dựa trên evidence thật, giữ goal; policy + sandbox mới pass rồi approval/commit. Không cần ép LLM ngẫu nhiên tạo lỗi trong video: fixture plan lỗi qua local CLI/test scenario có nhãn `controlled fault demo`; live LLM riêng vẫn phải chạy thật ít nhất một lần. Không expose lỗi injection/debug path cho FE production; demo local có thể dùng seed script tạo run bằng cùng harness, công khai nguồn plan.
- Safe stop: plan chạm B201 ngoài scope → reject, không leak, không diff/commit. Hoặc P101 đảo trước commit → DRIFTED, old approval vô hiệu, retry tạo run mới; A104 review nếu goal cho phép, nếu không NEEDS_REVIEW. Test cả hai, quay một nếu thời lượng ngắn.

## 6. Các gate

S1: API spec, import, policy + simulation có test, không đổi DB. S2: happy path qua API với LLM/MCP thật và approval/commit; FE tích hợp. S3: EPCR/SMT thật, sửa và dừng an toàn; drift retry. S4: tích hợp FE, test regression, reset demo, quay video. Không benchmark; không yêu cầu số lượng test cố định, nhưng test các hành vi P0. Không đánh đổi an toàn lấy demo. Không được tự cắt bất kỳ P0 hoặc core operator nào để pass gate; báo blocker và sửa. Không gọi demo giả là full MVP. Repo thực tế chưa audit; task đầu mỗi owner kiểm module đã tồn tại, reuse và ghi blockers.

## 7. Core technical contract — bắt buộc, có hiệu lực cho cả 4 Sprint

### 7.1. Policy Enforcement Engine (BE2)
- Typed AST YAML/JSON: allow/deny tool, kind, tenant, branch, date, purpose, field, typed argument bounds, evidence requirement, approval requirement, protected tables; reject unknown operators/fields, default deny, deny overrides. Enterprise ∩ user ∩ confirmed task; không lấy role/date/branch authority từ LLM. Runtime actual target resolution gồm tất cả resources/induced effects. Scope before MCP read, before prompt construction, FE/evidence/report/audit; pagination và sanitized violations.
- Z3 compiler dùng cùng AST semantics với runtime trên finite enum domain + integer amount/time + flags/presence; compare(parent, child) returns SAT/witness, UNSAT, UNKNOWN + reason/time. `SAT(child AND NOT parent)` nghĩa là mở quyền, reject; chỉ UNSAT nhận. Unsupported semantics/timeout fail closed. Gọi ngay khi compile/restrict task policy, version/hash server; runtime kiểm state-dependent predicates riêng; differential tests AST vs SMT (boundary, missing args, deny precedence), không claim proof toàn hệ thống.
- Provenance graph adjacency tables SQLite: Source → SourceRecord → CanonicalEntity → Evidence → Action → PlanRevision/Mutation; typed edge EXTRACTED_FROM/REPRESENTS/MATCHED_BY/SUPPORTED_BY/GOVERNED_BY/PROPOSES/RESULTS_IN (hướng edge được freeze). Opaque handles cấp bởi server, tenant/task, actual record relation, allowed purpose, classification, amount bound, version, source hash/locator, eligible/revoked status. Verify traversable chain and evidence relation before write. Derived refs intersect scopes/purposes; unknown provenance denies write; no LLM-supplied capability. Hash integrity không chứng minh authenticity. Untrusted memo/file notes never rules. Admin-approved versioned policy/rule registry only.
- Track cumulative affected record IDs (distinct), gross proposed allocation amount và operation count theo plan; check both simulation and real execution, không reset giữa action; limits cannot be relaxed by repair. Include induced changes; scope per record/date, workflow budget. Audit without unauthorized data.
- Central enforcement events BEFORE_READ, BEFORE_SIM_ACTION, AFTER_SIM_ACTION, AFTER_SIM_PLAN, BEFORE_COMMIT, AFTER_REAL_ACTION, BEFORE_TX_COMMIT; typed decisions/violations, action/rule/resource/repairability; enforcement hooks gọi thật ở boundary, không chỉ log. Nonrepairable fatal → safe stop; unauthorized optional node có thể REMOVE cùng descendants chỉ khi trusted policy classification cho phép và không có protected data leakage; no repair grants authority.

### 7.2. Stateful Simulation Engine (BE3)
- Consistent SQLite Backup API readonly source; pin baseline data/policy/rules/evidence/contract version; each attempt clones same pinned snapshot, fresh real snapshot only on stale refresh; FK ON, close/discard all candidate connections. No original mutations, network or external effects. Global data version mandatory for relevant trusted import/mutation paths plus dependency fingerprint; out-of-band changes detected via relevant read set and full effect check under lock; conservative global drift acceptable.
- DAG acyclic complete bounded typed actions, stable topological sort. Infer mandatory dependencies (e.g. allocation before status), check read/write footprints and induced effects; resource conflicts share payment/order/constraint group even if no explicit edge. Deterministic serial scheduling; no hidden concurrency.
- Typed contract registry backend-owned pre/post predicates, effects by table/PK/field, read/write dependencies, stable IDs/time, no LLM executable SQL/goal. Verify BEFORE/AFTER each action, ALWAYS invariants at every step and AT_END constraints/required goals after whole plan. Compare keyed violations including magnitude NEW/WORSENED/UNCHANGED/RESOLVED; hard target constraints must hold; unrelated pre-existing discrepancies visible, not silently hidden. Exact diff includes indirect effects, no undisclosed exclusion; failed run has no approvable diff. SQL/Python actual-state verification independent of solver prediction.
- Business constraints: amount integer VND, eligible pair bounds, no raw writes, no duplicate allocations, confirmed unreversed payment, scope/currency match, payment and order balances, valid status transitions, no downstream on failed prerequisite. Reversal imported as new trusted event, never overwrite raw history; affected prior allocations review unless explicit verified remediation. `Paid` only full eligible sum and no blockers; review ≠ paid.

### 7.3. EPCR (BE4; BE1 evidence, BE3 resource model, BE2 policy compiler)
- Inputs trusted context/immutable goals, pinned snapshot, typed plan, structured violations, policy/evidence/rules/contracts and budgets. Fault localization by action/resource/rule; DAG transitive descendants + resource-connected components (including shared payment, order, coupled invariants/budgets). Rebuild and revalidate dependencies on each revision.
- Generate bounded candidate templates from eligible evidence and actual data only. All 5 operators mandatory: REMOVE invalid/unneeded node + dependent closure; REPLACE allowed tool/entity incl verified source link or scoped review; ADJUST typed args/amount/payment ID within eligible evidence; DEFER unresolved optional outcome into review without claiming paid; SPLIT independent safe components, preserving mandatory goals and global constraints, unresolved components reported separately. No partial success if mandatory goal cannot be satisfied; `PARTIAL_COMPLETED` only when scope explicitly permits partial objectives and approved safe subset actually commits.
- `z3.Optimize` real Bool selections and Int allocation variables; use mutual exclusions, dependencies, hard policy/evidence constraints, global budgets and mandatory goals. For each eligible edge (i,j), 0 <= x_ij <= u_ij (remaining supported bound after existing allocation), non-eligible x=0; sum_j(b_ij+x_ij) <= effective payment m_i; sum_i(b_ij+x_ij) <= payable d_j; Paid_j implies equality, valid evidence and status permission. b fixed valid existing allocation in additive repair; no invented evidence or arbitrary reassignment. If supporting release of existing links, explicitly model authorized deltas, otherwise review. Candidate prediction is not final verifier.
- Lexicographic objectives: maximize authorized evidence-supported optional business goals (required goals hard), then minimize deviation from valid original actions/extra mutations, then execution/edit cost. Do not reward duplicate review cases or hiding unresolved goals. Bounded candidates (config default 20 per group), rounds (3), timeout (2s default), deterministic candidate ordering/content hash excludes revision, solver status/attempts/edits returned. No claim optimum beyond encoded finite model; unknown/timeout/unsat/no progress → safe stop/review. Exclude failed candidate assignment when retrying; carry structured failure forward. Every revision policy recheck + fresh isolated clone from pinned snapshot + goal verification. No direct solver-to-DB. If snapshot stale, invalidate approval and replan from new baseline/new linked run, require fresh approval.

### 7.4. Execution and release
- Approval package canonical hash binds actual plan/revision/diff, trusted goal, requester, scope, snapshot/data, policy/rule/evidence/contract/schema versions. Approval record riêng bind package_hash, approver identity, decision, scope/version, timestamp/expiry; không đưa decision vào pre-approval hash để tránh vòng lặp. Separate authenticated approver; verify current requester and approver permissions, revocation, expiry, all versions and read dependencies inside same serialized write boundary. Prefer one SQLite DB for atomic workflow/domain; if existing two-DB architecture kept, require consistent authority lock/version protocol and authoritative transactional receipt + crash recovery, no cross-DB atomicity claim. No network during transaction. Actual effects use same handler registry + runtime event checks, compare exact diff, enforce goals, rollback on mismatch. Idempotency keys scoped and payload-bound, repeat returns stored receipt. Invalidate stale approval, new revision and new approval; post-commit issues alert, cannot roll back already committed transaction.
- Hash-chain audit canonical events per run, seq/prev_hash/hash with verifier, record scoped read refs, policy witness, simulations, edits, decision, drift, commit/rollback, receipt. Append-only via API and DB guard; chain not immutable against privileged full rewrite without independent anchor. Report from committed DB or explicitly labeled simulated result; exact totals, outstanding, unresolved cases, evidence links. No benchmark or evaluation claims.
- Real LangGraph agent (or existing compatible graph retained only via documented ADR preserving state machine semantics), real MCP client/server reads, strict structured output, bounded timeout/retries, Vietnamese task scope/date resolution Asia/Ho_Chi_Minh; clarify ambiguous branch/date/mandatory vs optional goal, server resolves scope. No silent broadening. API run trace supports FE showing all three engines, original/repaired DAG, policy witness, before/after diff, unresolved goals and audit. Docker Compose BE với healthcheck, persistent local volumes và env example; BE1 cung cấp FE build/service hoặc lệnh chạy FE rõ ràng, BE4 kiểm tra tích hợp; clean install and seed/reset on two machines if available, record actual results and blockers. FE implementation thuộc BE1; BE2–BE4 không sửa frontend. UI tuân thủ FRONTEND_GUIDELINES.md.

## 8. Functional traceability and final gate

| Spec requirement | Implementation owner/tasks | Required evidence |
|---|---|---|
| FR01–04 ingest/mapping/reconcile/evidence | BE-01, BE-05, BE-09, BE-13 | 3 schema variants, exact + settlement 1–n, partial/duplicate/reversal, provenance verified |
| FR05–06 intent/Agent/MCP | BE-04, BE-08, BE-12, BE-16 | real provider tool calls and validated plan, bounded retries |
| FR07–09 policy/SMT/provenance | BE-02, BE-10, BE-14 | runtime vs SMT tests, witness, no read leak, derived scopes, cumulative limit |
| FR10–11 simulation/verification | BE-03, BE-07, BE-11, BE-15 | pinned snapshot, contracts, dependency/resource, ALWAYS/AT_END, exact diff |
| FR12–13 repair/partial completion | BE-09, BE-10, BE-11, BE-12, BE-15 | five operators, real solver, hard goals, independent subset, safe stop |
| FR14–17 approval/commit/drift/audit | BE-06, BE-10, BE-12, BE-14 | current authority, package hash, atomic rollback, duplicate receipt, chain verifier |
| FR18 UI | BE-01, BE-05, BE-09, BE-13 (BE1) | bốn màn hình nghiệp vụ, core inspectors, live API, full-stack E2E |
| FR19 report | BE-05, BE-13 | correct totals/evidence/residual outcomes |
| FR20 evaluation | excluded | no benchmark, baseline, ablation |
| FR21 Docker | BE-16 | compose start, seed, HTTP E2E and actual logs |

Mandatory demonstration/test cases: happy live LLM/MCP; policy-only scope violation and SMT SAT witness; policy-approved but business-invalid cumulative resource plan (individually eligible edges exceeding effective balance, no weakened verifier); repair with P101 and all five operators covered in functional tests; split with the shared-P100 group of three valid orders and independent unresolved A104 only if goals allow; trusted reversal after approval, old package denied, replan/reapprove; injected failure mid-transaction rolls back; retry same idempotency key returns receipt; raw hash unchanged, unauthorized branch unchanged; mapping ambiguity explicitly confirmed. Do not make the fault-injected plan appear to be spontaneous LLM output. A successful demo and test pass are not research evaluation or proof of security.
