# Frontend Guidelines — BE1 / Full-stack

Scope: FR18 và API integration cho video vòng loại. FE do BE1 sở hữu; BE2/3/4 chỉ cung cấp BE services/API. Không benchmark tab hay dashboard số liệu nghiên cứu. UI tối giản enterprise, tiếng Việt dễ hiểu, technical labels tiếng Anh khi cần. Reuse frontend hiện có; nếu mới, React + TypeScript + Vite, React Flow cho DAG, Tailwind/shadcn/ui và TanStack Query/MSW tùy phù hợp; không đổi stack chỉ để scaffold lại.

## 1. Bốn màn hình bắt buộc

| Screen | Nội dung và hành động | Trạng thái đặc biệt |
|---|---|---|
| Data Sources | Upload CSV/XLSX/SQLite, preview mapping, source metadata, confirm mapping, approved rules; validate rule proposal nếu role cho phép | invalid file, warnings, version conflict, ambiguous mapping, access denied |
| Agent Workspace | Vietnamese task input, branch/date scope, discrepancies, evidence references, live run state, DAG và trace; xác nhận candidate khi được phép | loading, clarification, safe stop, needs review, nothing to do, failed |
| Simulation & Approval | Plan revision selector, before-after diff, payment allocation graph, inspector Policy/Simulation/EPCR, exact package hash, separate approver decision, authorized commit | predicted vs actual, stale approval, rejected, rollback, partial completion |
| Report & Audit | Committed results, unresolved amounts, original evidence, audit events, hash-chain verification status nếu API trả, export | empty, failed run, simulated-only label, partial result |

Giao diện login demo là bước vào workspace. Sidebar bốn nhóm, inspector bên phải hoặc tabs; không dựng trang trang trí. Kế toán và quản lý là hai session riêng. Không cho UI tự khai role/branch hoặc chuyển role bằng một toggle bypass auth.

## 2. Trực quan hóa ba core technologies

- Policy Enforcement: hiển thị effective scope, tool/argument/record check, sanitized violations, SMT SAT counterexample (non-escalation rejected), UNSAT (restriction accepted) hoặc UNKNOWN (fail closed), capability/provenance và cumulative budgets từ API. Không tự đánh giá quyền.
- Stateful Simulation: interactive Plan DAG nodes/edges theo backend IDs, actual trace, resource dependencies, pre/post/ALWAYS/AT_END check, snapshot/version và before/after diff; label rõ simulated, verified và committed. Failed simulation không có approvable diff. Không tự tính kết quả simulation.
- EPCR: chọn revision gốc và bản sửa, hiển thị structured violation, fault/resource groups, evidence, edits REMOVE/REPLACE/ADJUST/DEFER/SPLIT, solver status, attempts và re-authorization/re-simulation result. Safe stop và unresolved goals không được tô thành success; SPLIT chỉ partial completed sau commit thật. Không fake solver output.
- Các node/edges lấy từ response thật; luồng sửa quay lại Policy → Simulation. Không render vòng EPCR như bước bắt buộc nếu plan đã valid. Không dùng timer giả lập agent đang suy nghĩ; hiển thị loading khi synchronous POST đang chạy và trace đã lưu sau response. Không tự phát SSE/WebSocket nếu chưa có ADR/API.

## 3. API và state handling

Nguồn chuẩn: IMPLEMENTATION_PLAN §4 + OpenAPI đã freeze; TS types regenerate, không tự thêm field không có trong schema. Owner router BE sửa backend. Base URL/CORS từ env; không expose LLM key tới browser. Dùng session token theo BE2, clear state/cache khi logout/đổi user; không log tokens, sanitize untrusted file text và markdown, không render arbitrary HTML.

| Status | FE behavior |
|---|---|
| PREPARING | loading + request context; không cho approve/commit |
| AWAITING_APPROVAL | show verified revision, diff, unresolved goals; đúng role mới hiển thị decision |
| APPROVED | show approval receipt; commit vẫn là action riêng |
| COMMITTED / PARTIAL_COMPLETED | actual diff/receipt/report; partial phải show phần unresolved |
| DRIFTED | mark package stale, disable commit, explicit retry → new run id, new approval |
| REJECTED / SAFE_STOP / NEEDS_REVIEW / NOTHING_TO_DO / FAILED / ROLLED_BACK | show exact reason; no success mutation claim |

- POST /runs và /commit dùng idempotency key theo backend contract; retry cùng key/payload chỉ khi request cũ chưa rõ outcome, không gửi key mới để bypass. Nếu timeout/network loss tra cứu theo run ID hoặc retry cùng key theo API; không tự suy ra commit thành công. Disable duplicate buttons nhưng BE vẫn phải idempotent.
- decision và commit bind đúng package_hash/revision; server mới là nguồn authorization. 401 yêu cầu login, 403 role, 404 resource không tồn tại/ngoài scope (không suy diễn), 409 stale/conflict → refetch, 422 field error; business violation là run outcome, không generic 500. Reload lấy server state, không chỉ local session state.
- Mock dev/test dùng cùng schema, nhãn MOCK rõ, không ship vào production build; recording phải gọi backend thật. Fixture controlled plan phải có label nguồn, không giả thành live LLM.

## 4. FE theo 4 Sprint (tất cả thuộc BE1)

| Sprint / subtask | Implement | Handoff / acceptance |
|---|---|---|
| S1 BE-01A/C | foundation, client/types, session, layout, import/mapping; mock shell cho run/inspectors | login/import/mapping API thật; FE build/typecheck/lint; mock phần chưa implement được ghi rõ |
| S2 BE-05F | live run, cases/evidence, DAG, diff, decision, commit, report/audit | two sessions + real provider/MCP HTTP happy path trên browser; reload/error/reject xử lý đúng |
| S3 BE-09F | confirmed matches, SMT/provenance inspector, resource graph, EPCR revisions/edits, safe stop/drift/retry/partial | repair trace thật, hash/version thay đổi đúng, no runtime mocks, all main states readable |
| S4 BE-13F | final polish, responsive desktop, full-stack regression, deployment docs, recording | clean seed → real UI happy/repaired path, safe stop/drift, build/test, no mock in release |

## 5. Tests và demo

Component/API client tests cho loading/error/authorization visibility (không thay server tests); ít nhất một browser E2E happy path thật, thêm repair, stale approval và safe stop checks theo khả năng runner. Ghi command + exit code, actual screenshot/video chỉ khi chạy thật. Không benchmark. Verify FE render totals từ BE report; never recalculate reconciliation to decide success. S4 chạy FE với BE Docker hoặc documented separate dev/production build; clean checkout, .env example, demo seed/reset local only.

Demo: (1) live task → real MCP → verify → approver → commit/report; (2) controlled fault plan → policy/simulation violation → EPCR with Z3 → reverify → fresh approval → commit; (3) out-of-scope or drift → safe stop/new run. Dùng synthetic data; ghi rõ controlled case, không tuyên bố tất cả scenario là spontaneous LLM. Không quay số liệu benchmark hoặc claim security tuyệt đối.
