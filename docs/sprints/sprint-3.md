# Sprint 3 — Full Advanced Core: Provenance, SMT, Stateful Simulation & EPCR

Goal: full §7 mandatory; actual Z3 SMT and Optimize, safe partial completion, state drift recovery. Dependency: S2 gate.

## BE-09 — Confirmed Matching & Evidence Graph Completion (BE1)

Dependencies: BE-05, BE-02/10 policy contracts, BE-11 resource adapter.
- Complete evidence graph source→record→evidence→eligible action relation, typed links, source hash, version, origin and allowed uses. Expose immutable eligible payment–order edge bounds, confirmed/reversed amounts, residuals and candidate list; do not mint authority.
- `POST /runs/{id}/matches/confirm`: authorized user chooses only existing candidate, expected version check, audit confirmation/rejection; create confirmed evidence if rule allows, refresh run via BE4, old approval invalidated via BE2. Unmatched/unrecorded transaction remains review, no fabricated payment.
- Provide controlled P100/P101 repair, no evidence, reversal and independent/unresolved fixtures; evidence must exist regardless of demo IDs. Report residuals/partial outcomes accurately.
Acceptance: wrong candidate, stale confirmation and outside-scope record rejected; exact provenance traversable; reversal removes eligibility; ambiguous stays review; no raw mutation.

## BE-10 — SMT Policy Restriction & Provenance Enforcement (BE2)

- `is_restriction(old,new)` dùng Z3 solver với `new AND NOT old`; chỉ UNSAT chấp nhận. DSL hữu hạn tool/branch/typed supported argument constraints/evidence requirement; unsupported change/unknown/timeout reject. Compiler cập nhật version chỉ khi restriction hợp lệ. Runtime check vẫn authoritative cho state-dependent facts.
- Evidence exact record links, allowed use, origin/version; không dùng LLM suggestion làm quyền/evidence, heuristic chỉ review. Check policy before MCP read và mọi revised/approved write. Cross-branch thật mặc định fatal; nếu trusted classification cho phép REMOVE optional node thì bỏ cả descendant closure, không đọc/lộ record ngoài scope; wrong declared branch in scope có thể sửa nếu actual relation đủ điều kiện.
- Audit repair revision, policy violation code, no leak; commit kiểm policy/evidence/rule hiện hành và invalidate stale approval.
Acceptance: restriction nhận; mở tool/branch/bỏ evidence denied; unknown fail closed; wrong evidence and cross-branch denied, no scope expansion in repair.
- Full AST↔SMT, SAT witness/UNSAT/UNKNOWN, differential runtime tests, deny precedence/argument presence; apply non-escalation task compile/restriction and repair. Enforce graph links and capability intersection on BE1 graph, cumulative record/amount/operation limits, runtime hooks in both engines. Rules validation cannot self activate.

## BE-11 — Resource Analysis & Simulation Repair Support (BE3)

- Export actual resource graph/read footprint của actions, balances, outstanding, evidence-backed candidate links. Detect same payment/order conflict dù DAG không nối. Violation có action/resource/rule/magnitude.
- Fresh sandbox clone từ pinned baseline mỗi revision; preserve goals và compare actual effect; support candidate replacing allocation P100→P101 nếu evidence phù hợp. Không tự sinh thanh toán. Fixture controlled invalid plan + expected diff, safe stop/no evidence fixture, drift reversal fixture.
- Review BE4 candidate solver với invariant thật; tests resource conflict, ambiguous match, fresh snapshot, no raw mutation.
Acceptance: invalid plan P100 >600k và wrong relation có trace đúng; repaired plan P101 passes fresh sandbox; if reversed/missing evidence fails. Fixture không được hardcode vào engine.
- Dependencies: BE-07 kernel, BE-09 eligible edges, BE-10 policy. Resource graph includes shared payment/order/global limits, mandatory edges, ALWAYS/AT_END and independent fresh clone each revision. Test shared-resource groups NOT independent; pin baseline across repairs; report scope-sanitized violations and footprints. No solver prediction substitutes actual simulation.

## BE-12 — Full EPCR, Recovery Loop & API Integration (BE4)

Dependencies: BE-09 evidence, BE-11 resource footprint, BE-10 enforcer contract (có thể code song song, tích hợp sau).
- Fault localization: action violation + DAG dependent closure + shared payment/order groups. Fatal/nonrepairable → NEEDS_REVIEW.
- Generate finite candidates: ADJUST (eligible payment/amount/args), REPLACE (review if allowed goal), REMOVE (with dependent closure), DEFER (optional goal only). SPLIT bắt buộc: tách component độc lập dựa trên DAG + shared resources + global constraints; chỉ giữ subset khi immutable goal cho phép partial, report residual và phê duyệt subset. Candidate data chỉ từ DB/evidence, no new facts. Max 20 candidates/group, max 3 repair rounds, solver timeout config (e.g. 2s).
- `z3.Optimize`: Bool selection edits, integer allocation amounts bắt buộc; mutually exclusive conflicting edits, dependency closure, eligible edges, confirmed available payment balances, order outstanding, required goals, hard policy; no change goal/policy. Lexicographic maximize allowed optional business completion, preserve valid actions, minimize edits/cost. Solver feasible only within encoded candidate set; timeout/unknown/unsat fail safe. No hardcoded fixture repair.
- Pure apply_edits retains plan_id, revision++, content hash loop detection; return edits and structured reason.
Acceptance: real solver selects evidence-backed P101; no eligible payment returns safe stop; policy forbidden target cannot be selected; conflict and required goal tests; timeout/unknown fail closed. Test with actual Z3, not mocked solver except fault-path unit test.

### Recovery integration
Dependencies: BE-09/10/11. BE1/BE2/BE3 assist API tests and review.
- Harness bounded loop: enforcer → simulation → EPCR if repairable → fresh authorization and sandbox clone từ pinned baseline; every revision logged; never directly solver→commit. Verified nonempty diff → new package; empty verified → NOTHING_TO_DO; failure → NEEDS_REVIEW.
- `POST /runs/{id}/retry` on DRIFTED/eligible review only: refresh data/evidence/policy, new plan and run linked parent, new approval mandatory; no auto commit. Limit retry depth for demo. GET run contains sanitized repair trace/edits, revisions, status.
- Controlled invalid plan scenario via local trusted seed CLI/harness for reproducible video; label source, no public bypass. Live planner smoke remains separate.
Acceptance: repaired plan approved and committed only after new simulation; stale approval rejected; fatal branch plan stops; drift creates new run; prior S2 tests pass.
- All 5 operators mandatory, Bool edits and Int allocation variables, existing b and eligible bound, global budgets, hard goals and lexicographic priorities per master §7.3. Test each operator, actual solver, unknown/timeout, duplicate candidate, independent SPLIT vs hard-goal failure. Failed candidate assignment excluded in subsequent attempt. Scoped trace endpoint; PARTIAL_COMPLETED only after approved commit.

### BE-09F — FE Advanced Core Inspectors (BE1, trong BE-09)

- Hiển thị confirmed matching và residual cases, provenance (source/sheet/row/version), policy events/SMT SAT witness hoặc UNSAT/UNKNOWN, plan DAG revisions, resource dependencies, ALWAYS/AT_END verification, before/after diff, 5 repair operators, solver status/edits và re-simulation trace.
- Render theo response thật, không tự suy luận authorization/solver/verification; safe stop, partial result, stale approval và retry/new run phải phân biệt. Evidence/trace chỉ theo scope backend.
- Acceptance: controlled repair qua UI đọc được original/repaired plan, violation, evidence, solver status, approval package mới; safe stop/drift/partial completion thể hiện đúng; không runtime mock. Test cả loading/empty/error.

## Exit gate

- All 3 real core engines integrated; §7 and FR07–17 mandatory. Real repair, no feasible repair, policy-only violation, business-only violation, independent SPLIT and hard-goal failure, drift/reapprove all tested. No direct solver-to-DB; no mock solver or UI-only trace.
