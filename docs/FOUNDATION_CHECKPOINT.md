# BE-01A — Foundation Checkpoint (Sprint 1)

Owner: BE1 (Full-stack). Review: BE2 policy/auth/transaction, BE3 tool/schema/simulation, BE4 plan/repair/API integration. Đây là subtask đầu tiên của BE-01, không thêm Sprint. Đọc IMPLEMENTATION_PLAN §3–4 và §7–8, ADVANCED_MVP.md. Các quyết định rollout v6.0 ưu tiên hơn roadmap/benchmark cũ trong đặc tả gốc; không thay đổi core requirements.

## 1. Audit và scaffold

- Kiểm git status, repo tree, pyproject/requirements, package.json, schema/migrations, tests, README, existing APIs. Chạy baseline tests hiện có; ghi command, exit code và blockers. Không rewrite hoặc xóa code đang hoạt động.
- Tạo phần còn thiếu: FastAPI bootstrap, typed settings/env example, local SQLite path + migration entry point, React/TypeScript/Vite shell, CI lint/test/build, test config. Pin versions đã kiểm tương thích. Không đưa API key hoặc DB thật vào git.
- Đường dẫn đề xuất nếu repo mới: `backend/src/dataguard/{core,api,data_engine,reconciliation,evidence,policy,execution,audit,simulation,verification,planner,mcp,repair,harness}`; `backend/tests`, `frontend/src`, `docs`, `data/scenarios`. Nếu repo đã khác, giữ và ghi bảng mapping; không tạo module trùng. BE1 chỉ tạo package boundaries của engine người khác nếu cần, không code engine.

## 2. Shared contracts — draft, review, freeze

| Contract / boundary | BE1 draft | Reviewer bắt buộc |
|---|---|---|
| Principal, TaskScope, EffectivePolicy, capability, PolicyDecision | strict typed models, server-derived authority, immutable goals | BE2, BE4 |
| Evidence, source locator, eligible link, provenance edges | record/source/version/scope/purpose/bounds | BE2, BE3, BE4 |
| Action, Plan, ToolContract, Violation | stable ID, revision, typed args, DAG, predicate IDs, rule/resource/magnitude | BE2, BE3, BE4 |
| SimulationResult, ResourceFootprint, RowChange, ReadDependency | snapshot/version, exact diff, read/predicate set, trace | BE3, BE2 |
| ApprovalPackage, Receipt, RunStatus | package hash/version, approval separate, idempotency, status transitions | BE2, BE4 |
| RepairResult, PlanEdit, RunOutcome, TraceEvent | solver status, violations, edits, revision lineage, safe stop | BE4, BE3, BE2 |

Interfaces cần ký nhận (tên method có thể reuse interface hiện có nếu tương đương): scoped reconciliation/evidence read; policy compile/check/authorize_read/runtime hook; simulator.run + shared execute_plan kernel không sở hữu transaction; repair(plan, context, violations, baseline); harness prepare/load/retry và delegate decide/commit. Định nghĩa input/output/error, connection/transaction ownership, scope/trusted fields, stable serialization và versioning. Không tạo implementation giả. Chưa có service thật trả lỗi chưa sẵn sàng rõ ràng; test doubles chỉ trong tests.

## 3. Domain và workflow storage

- BE1 tạo domain migrations và seed: branch, order, payment facts, allocations, review, import/source, settlement/evidence. Ba schema variants, branch A/B/C; P100/P101, A101–104, B201 theo master §5; giữ integer VND, raw source immutable, source hash và row locator. Chốt FK, unique constraints và indexes, rule/version/dependency keys với BE3.
- BE2 sở hữu workflow migration (runs/packages/approvals/audit/receipts, authority) ở task BE-02/06. BE1 chỉ thiết lập migration mechanism và draft interface/storage design, không viết trùng. Nếu repo có hai DB, chốt locking/receipt protocol trước code commit; không claim atomic xuyên hai DB.
- Chốt registry tool names, strict args, tool owner, read/write footprints; BE3 implement handlers, BE2 implement enforcement. BE4 planner/MCP không tự tạo write handler.

## 4. API handoff cho chính BE1 (FE)

- Draft đầy đủ endpoints/response/error ở master §4, gồm endpoints Sprint 2–3 chưa có runtime. Export OpenAPI snapshot (ví dụ `docs/openapi.json`) và ghi readiness từng endpoint. FastAPI runtime OpenAPI là nguồn chuẩn sau implementation; cập nhật snapshot và regenerate TS types khi contract thay đổi. Chưa implement không trả 200 giả; skeleton có health thật và có thể trả 501 cho route placeholder. Không expose debug mutation/reset endpoint.
- BE1 tạo typed API client từ schema, example payloads có nhãn synthetic cho FE mock dev/test; session/CORS, auth failure, idempotency/revision/hash, run states; không chứa secret. Reviewer kiểm schema/authority/versions và nội dung không leak dữ liệu.

## 5. Exit gate trước code song song

- [ ] Repo audit và commands thực tế ghi vào `docs/foundation-status.md` (hoặc tương đương).
- [ ] BE health chạy, FE build, config/env example, migration/seed và baseline CI test được; nêu rõ phần chưa implement.
- [ ] Shared models validate strict payload; test reject extra fields, cyclic DAG, invalid amount, unknown status, tampered scope. Chốt serialization/nullable/IDs/version.
- [ ] OpenAPI draft/TS types/example payloads thống nhất; owner và availability theo master §4.
- [ ] Cả BE2/BE3/BE4 review phần phụ thuộc, BE1 xử lý góp ý; BE4 xác nhận contract gate. Không tự approve PR.
- [ ] Merge foundation PR khi được duyệt; ghi commit SHA. Tất cả tạo branch từ commit chung. BE1 tiếp tục BE-01B/C; ba BE còn lại bắt đầu BE-02/03/04. Trước merge dependent PR phải dùng code thật, không runtime mock.

## 6. Quy tắc thay đổi sau freeze

Chỉ một editor cho shared contract tại một thời điểm. Nếu cần đổi: mở PR/ADR nhỏ, nêu breaking change, migration và consumer impact; BE4 và owner bị ảnh hưởng review, BE1 regenerate FE types. Không tự thêm model trùng tên, không merge contract lệch giữa engine. Dùng worktree/clone riêng và PR nhỏ, tránh sửa chung migrations/router bootstrap. Nếu blocker thực tế, ghi rõ; không bỏ core tech để qua gate.
