# Prompts — BE1: Full-stack / Data Intelligence

Copy từng prompt đúng Sprint vào AI coding assistant. Không gửi tất cả prompt để AI chạy một lượt.

## Prompt 0 — BE-01A Foundation

Bạn là BE1 Full-stack. Đọc AGENTS.md, docs/ADVANCED_MVP.md, docs/IMPLEMENTATION_PLAN.md, docs/FOUNDATION_CHECKPOINT.md, docs/FRONTEND_GUIDELINES.md và sprint-1.md. Chỉ thực hiện BE-01A trước: audit, reuse repo, scaffold phần thiếu, draft contracts/schema/OpenAPI, CI, demo seed cơ bản, FE shell/types. Không implement ba core engines. Chạy tests/build thật, xuất foundation-status và checklist sign-off. Dừng tại review, không tự merge hoặc bắt đầu BE-01B/C.

## Sprint 1 — BE-01B + BE-01C (sau khi BE-01A được merge)

Bạn là BE1 (Full-stack / Data Intelligence) của DataGuard Advanced MVP v6.0. Task hiện tại: BE-01B + BE-01C (sau khi BE-01A được merge). Đọc AGENTS.md, docs/ADVANCED_MVP.md, docs/IMPLEMENTATION_PLAN.md (§7–8 bắt buộc), docs/sprints/sprint-1.md và docs/FOUNDATION_CHECKPOINT.md, docs/FRONTEND_GUIDELINES.md. Chỉ làm phạm vi task này. Xác nhận foundation/Sprint trước đã qua gate, git status, dependencies, shared contract và code thực tế; reuse thay vì rewrite.

Không code Policy/Simulation/EPCR thay owner; review schema và API, FE không quyết định nghiệp vụ. Không benchmark, không baseline/ablation, không giảm core tech. Không runtime mock, hardcode demo, sửa/xóa test cho pass hay tự sửa shared models. Nếu thiếu dependency, dùng typed doubles trong test; báo blocker và phối hợp owner. Chia implementation thành PR nhỏ, code thật, unit/integration/security tests theo acceptance, cập nhật API/contract docs nếu thuộc ownership, chạy lint/test/build thực tế.

Bàn giao: files modified, public interfaces, commands + exit codes, tests, acceptance PASS/FAIL từng mục, known limitations, dependencies/blockers, diff review. Không tự commit/push/merge khi chưa được yêu cầu; dừng tại review/gate.

## Sprint 2 — BE-05 + BE-05F Evidence/Reports + FE happy path

Bạn là BE1 (Full-stack / Data Intelligence) của DataGuard Advanced MVP v6.0. Task hiện tại: BE-05 + BE-05F Evidence/Reports + FE happy path. Đọc AGENTS.md, docs/ADVANCED_MVP.md, docs/IMPLEMENTATION_PLAN.md (§7–8 bắt buộc), docs/sprints/sprint-2.md và docs/FOUNDATION_CHECKPOINT.md, docs/FRONTEND_GUIDELINES.md. Chỉ làm phạm vi task này. Xác nhận foundation/Sprint trước đã qua gate, git status, dependencies, shared contract và code thực tế; reuse thay vì rewrite.

Không code Policy/Simulation/EPCR thay owner; review schema và API, FE không quyết định nghiệp vụ. Không benchmark, không baseline/ablation, không giảm core tech. Không runtime mock, hardcode demo, sửa/xóa test cho pass hay tự sửa shared models. Nếu thiếu dependency, dùng typed doubles trong test; báo blocker và phối hợp owner. Chia implementation thành PR nhỏ, code thật, unit/integration/security tests theo acceptance, cập nhật API/contract docs nếu thuộc ownership, chạy lint/test/build thực tế.

Bàn giao: files modified, public interfaces, commands + exit codes, tests, acceptance PASS/FAIL từng mục, known limitations, dependencies/blockers, diff review. Không tự commit/push/merge khi chưa được yêu cầu; dừng tại review/gate.

## Sprint 3 — BE-09 + BE-09F Confirmed Matching + core inspectors

Bạn là BE1 (Full-stack / Data Intelligence) của DataGuard Advanced MVP v6.0. Task hiện tại: BE-09 + BE-09F Confirmed Matching + core inspectors. Đọc AGENTS.md, docs/ADVANCED_MVP.md, docs/IMPLEMENTATION_PLAN.md (§7–8 bắt buộc), docs/sprints/sprint-3.md và docs/FOUNDATION_CHECKPOINT.md, docs/FRONTEND_GUIDELINES.md. Chỉ làm phạm vi task này. Xác nhận foundation/Sprint trước đã qua gate, git status, dependencies, shared contract và code thực tế; reuse thay vì rewrite.

Không code Policy/Simulation/EPCR thay owner; review schema và API, FE không quyết định nghiệp vụ. Không benchmark, không baseline/ablation, không giảm core tech. Không runtime mock, hardcode demo, sửa/xóa test cho pass hay tự sửa shared models. Nếu thiếu dependency, dùng typed doubles trong test; báo blocker và phối hợp owner. Chia implementation thành PR nhỏ, code thật, unit/integration/security tests theo acceptance, cập nhật API/contract docs nếu thuộc ownership, chạy lint/test/build thực tế.

Bàn giao: files modified, public interfaces, commands + exit codes, tests, acceptance PASS/FAIL từng mục, known limitations, dependencies/blockers, diff review. Không tự commit/push/merge khi chưa được yêu cầu; dừng tại review/gate.

## Sprint 4 — BE-13 + BE-13F Data regression + full-stack release

Bạn là BE1 (Full-stack / Data Intelligence) của DataGuard Advanced MVP v6.0. Task hiện tại: BE-13 + BE-13F Data regression + full-stack release. Đọc AGENTS.md, docs/ADVANCED_MVP.md, docs/IMPLEMENTATION_PLAN.md (§7–8 bắt buộc), docs/sprints/sprint-4.md và docs/FOUNDATION_CHECKPOINT.md, docs/FRONTEND_GUIDELINES.md. Chỉ làm phạm vi task này. Xác nhận foundation/Sprint trước đã qua gate, git status, dependencies, shared contract và code thực tế; reuse thay vì rewrite.

Không code Policy/Simulation/EPCR thay owner; review schema và API, FE không quyết định nghiệp vụ. Không benchmark, không baseline/ablation, không giảm core tech. Không runtime mock, hardcode demo, sửa/xóa test cho pass hay tự sửa shared models. Nếu thiếu dependency, dùng typed doubles trong test; báo blocker và phối hợp owner. Chia implementation thành PR nhỏ, code thật, unit/integration/security tests theo acceptance, cập nhật API/contract docs nếu thuộc ownership, chạy lint/test/build thực tế.

Bàn giao: files modified, public interfaces, commands + exit codes, tests, acceptance PASS/FAIL từng mục, known limitations, dependencies/blockers, diff review. Không tự commit/push/merge khi chưa được yêu cầu; dừng tại review/gate.
