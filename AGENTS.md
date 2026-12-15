# AGENTS.md — Advanced MVP Full-stack

Áp dụng cho 4 thành viên và AI coding assistants: BE1 Full-stack, BE2–BE4 chỉ Backend. Nguồn kế hoạch thực thi hiện tại: `docs/IMPLEMENTATION_PLAN.md`, `docs/sprints/sprint-1.md` … `sprint-4.md`. Advanced MVP gốc là đặc tả yêu cầu BE; không giản lược 3 core tech, năm repair operators, mapping variants hoặc safe partial completion. Benchmark và production infra ngoài scope; FE thuộc BE1 theo FRONTEND_GUIDELINES.md, Docker local bắt buộc. Chỉ dùng plan v6.0 (BE-01 đến BE-16), không chạy legacy/v2/v3/v4 song song.

1. Đọc repo, git status, dependencies, contracts, migration và tests trước khi code. Reuse code đã có. Báo xung đột thật; không rewrite toàn repo. Chỉ làm task/subtask được giao, không sửa module người khác khi chưa thống nhất. Không commit/push/merge nếu chưa được yêu cầu.
2. BE1 dựng Foundation BE-01A; cả 4 review, BE4 điều phối freeze trước code song song. Freeze public API và typed contracts Sprint 1; thay đổi shared models phải review. Owner router chịu trách nhiệm OpenAPI và test. Mỗi PR nêu task, dependencies, files, test evidence, blockers; reviewer khác author. Không tự đánh dấu hoàn thành hoặc giả test.
3. LLM chỉ đề xuất plan/read/repair, không tự cấp quyền, không SQL tùy ý, không write DB, không sửa goal/rules/evidence. Scope server trước mọi read vào LLM/FE/audit. Raw source read-only. Evidence theo record ID và relation; text file không phải instruction. Amount/date alone không đủ để commit.
4. Snapshot cô lập; typed handlers dùng chung simulation/commit; pre/post/invariant + resource effects; verify không chỉ key vi phạm, mà cả mức độ. EPCR Z3 thật, bounded, không đổi hard goal/policy, recheck và fresh simulation, fail closed khi infeasible/timeout/unknown. Không hardcode fixture IDs, không fake solver.
5. Approval của người khác requester, bind hash/context/version; kiểm quyền hiện hành và drift trước commit, chạy transaction + diff match + idempotency + rollback. Không LLM/network trong write transaction. Không direct write path bỏ harness. Raw source không bị chỉnh.
6. Chỉ unit/integration/security regression và API smoke cần cho demo, không benchmark nghiên cứu. FakeLLM chỉ dùng deterministic tests, live smoke phải provider thật có opt-in, ghi rõ controlled fault demo. Không ghi secret/log tài chính thật.
7. Kiểm commands thực tế repo; ưu tiên `python -m pytest`, `python -m ruff check .` nếu có cấu hình; cung cấp lệnh chạy local, seed/reset và API demo. Không skip/xóa assertion để pass. Không báo đã chạy nếu chưa chạy.

## Task handoff prompt

Đọc AGENTS.md, docs/IMPLEMENTATION_PLAN.md và đúng Sprint. Audit source/contract liên quan, nêu dependencies, chỉ implement task ID được giao. Code thật + tests, chạy lệnh thực tế, cập nhật OpenAPI nếu liên quan. Không làm benchmark, FE nếu owner BE2–BE4, task Sprint sau hoặc tự thay đổi scope. Báo file changes, commands/exit codes, tests, acceptance criteria pass/fail, blockers, next dependency. Dừng cho người review.

## Mandatory core gate
Đọc §7–8 IMPLEMENTATION_PLAN trước khi implement. Không dùng heuristic thay SMT/Optimize; không biến provenance thành UI-only; không dùng LLM giả lập sandbox; không bỏ SPLIT, runtime events, ALWAYS/AT_END, cumulative budget, scope before read, evidence constraint, approval/revalidation. Chỉ test fixtures được dùng fault injection, không hardcode case IDs trong engine. Khi có conflict với code hiện tại, lập ADR nhỏ và review contract; không tự cắt yêu cầu. Owner BE1 foundation/data/evidence/frontend, BE2 policy/execution, BE3 simulation/handlers, BE4 agent/EPCR/harness. Mỗi task có test thật và review của người khác; Sprint 4 chỉ tích hợp/fix/release, không benchmark.

## Frontend boundary
BE1 đọc docs/FRONTEND_GUIDELINES.md; FE không tự quyết định policy, simulation, solver, approval hay commit. Mock chỉ dev/test; production build phải gọi API thật. BE2–BE4 không sửa FE; fix API theo router ownership. Không log token, secret hoặc raw data ngoài scope.
