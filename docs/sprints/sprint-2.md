# Sprint 2 — Reliable Execution & Real API End-to-End

Goal: upload → real LLM/MCP → plan → policy → simulation → approval → commit → report/audit qua HTTP. Dependency: S1 exit gate.

## BE-05 — Evidence, Cases & Reporting API (BE1)

Dependencies: BE-01/04, BE-02 scope adapter; phối hợp BE-07 diff, BE-06 receipt.
- Scoped cases/evidence graph endpoints, exact source file/row locator, origin/version/digest adapter BE2; data access kiểm scope trước read. Không lộ ngoài branch.
- Derived report totals from predicted vs committed state (label rõ), partial/unmatched/reversed residuals. Confirmed evidence version changes invalidate old packages qua BE2.
- Seed/reset deterministic local, sao kê/settlement/DB sample ba schema variants; expose read-only domain services cho toàn bộ MCP read catalogue. Không duplicate SQL ở router, không ghi raw source.
Acceptance: cases/evidence/report APIs đúng scope, source refs thật, totals independent expected, seed repeatable; BE4 gọi read services và FE đọc được.

## BE-06 — Human Approval, Drift, Atomic Commit & Audit (BE2)

Dependencies: BE-01/02/03/04 contracts; BE-05 evidence and BE-07 execution kernel.
- Persistent runs/packages/approvals/audit/receipt, authoritative commit_log. Approval hash plan+diff+dependencies+evidence/rules/contract/policy/schema versions+scope+requester/time/DB identity. Chỉ verified nonempty diff; approver khác requester, role và scope server; reject có reason; immutable decisions; recheck current permission/approval.
- `BEGIN IMMEDIATE` trong operational DB; check idempotency receipt, package/hash, current authority/versions, predicate dependencies; chạy exact approved plan với `simulated_at`; verify actual diff/invariants; persist receipt, data version, audit và commit; rollback mọi lỗi. Nếu 2 DB, recover audit theo receipt, không claim atomic 2 DB. Không network/LLM khi transaction mở.
- Decision, commit và audit API; transitions APPROVED/COMMITTED/REJECTED/DRIFTED/ROLLED_BACK. Repeat commit trả persisted receipt, không tạo thêm allocation. Drift invalidates old approval, S2 dừng; S3 retry.
Acceptance: success đúng diff; reject/no approval/stale approval không ghi; self approval denied; state drift do update/new row detected; handler failure rollback all; retry same receipt; crash recovery audit nếu 2 DB.
- Permission/approval expiry/revocation serialized, hash-chain verifier, current requester/approver authority, runtime hooks precommit/after each actual action; state version and receipt persisted transactionally. Test crash and permission change. No partial success without approval.

## BE-07 — Simulation Completeness & Diff API (BE3)

Dependencies: BE-03, BE-05 evidence and BE-06 transaction interface (parallel integration).
- Hoàn thiện read dependencies: all related allocations/payments/orders/reviews, predicate results kể cả empty; phantom insert/delete and global data version; exact row/field diff stable, verify induced effects and unexpected changes.
- Export snapshot/read_set/diff; run same typed handlers in BE2 transaction with approved simulated_at; no internal transaction ownership. ALWAYS/AT_END + independent actual-state verification. No external side effects.
- `GET /runs/{id}/plans/{rev}/diff`: scoped predicted/actual diff, label and revision. Trace adapter cung cấp BE4 và report service BE1, không lộ ngoài scope.
Acceptance: sandbox và transactional dry run exact diff; existing violation worsened detected; phantom dependency detected; no approvable diff on failure, injected failure leaves DB unchanged after rollback by BE2.

## BE-08 — Live Agent MCP, Harness & Run API (BE4)

Dependencies: BE-04, BE-05/06/07 public interfaces; có thể triển khai song song rồi tích hợp.
- MCP read server + client scoped tools (inspect_schema/search_orders/search_payments/reconcile_records/get_record_evidence/get_business_rules/generate_reconciliation_report); principal/task context trusted server side, không nhận branch authority từ model; check trước read; validate response & bounded tool loop. Tích hợp provider thật gọi ít nhất một read tool rồi sinh typed plan; test offline FakeLLM, live smoke opt-in.
- Harness `prepare/run`, `load`, `decide`, `commit` delegation; persist status/trace/violations/diff; nonempty verified → AWAITING_APPROVAL; fail → NEEDS_REVIEW/FAILED; empty → NOTHING_TO_DO.
- `POST /runs`, `GET /runs/{id}` + idempotency; bounded synchronous prepare; domain errors stable; Swagger/curl happy path với requester + approver. CORS config cho FE. Không duplicate policy/SQL ở router.
Acceptance: live provider + MCP actual call evidence, upload → run → inspect diff → approve → commit → audit qua HTTP; restart app load run; no direct mutation endpoint; fake result không được coi live pass.
- Actual LangGraph/MCP catalogue, tool budgets/pagination/timeout and provenance-scoped context; persist run lifecycle/trace. Live provider smoke natural NL task, no raw secrets or unscoped results.

### BE-05F — FE happy path (BE1, trong BE-05)

- Tích hợp session, import/mapping, POST/GET runs, cases/evidence, plan DAG, diff predicted, decision/commit, report/audit. BE3 cung cấp diff, BE2 cung cấp auth/approval/commit; BE4 run API. Dùng mock dev khi chưa có API, thay bằng thật trước gate.
- Requester và approver là hai session thật khác nhau. Gửi package_hash chính xác, idempotency key theo contract; APPROVED chưa COMMITTED. Handle errors/timeout/refetch, không fake progress.
- Acceptance: browser đi hết happy path với provider/MCP thật, reload vẫn lấy run state; deny/rollback/drift không hiển thị thành công; build/lint/typecheck pass. Nếu lỗi BE, owner sửa router của mình.

## Exit gate

- Real HTTP happy path and live LLM/MCP call, approval before mutation, report/diff/audit available; test reject, stale state, rollback, repeat commit. Restart loads run. FE happy path kết nối API thật; BE2–BE4 không code UI; no benchmark.
