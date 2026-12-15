# Prompts — BE3: Stateful Simulation

Copy từng prompt đúng Sprint vào AI coding assistant. Không gửi tất cả prompt để AI chạy một lượt.

## Foundation review (trước khi code)

Bạn là BE3 (Stateful Simulation). Đọc AGENTS.md, docs/IMPLEMENTATION_PLAN.md và docs/FOUNDATION_CHECKPOINT.md, audit draft BE-01A và các contracts liên quan tới master §7.2, §7.3 resource model. Review schema, security boundary, method signatures, error/version semantics, migrations và dependencies. Trả feedback cụ thể, test cần có và blockers; không sửa repo hoặc tự scaffold. Chỉ xác nhận sign-off khi đã xem code/contract thật. BE1 sửa và merge khi team duyệt.

## Sprint 1 — BE-03 Simulation Foundation

Bạn là BE3 (Stateful Simulation) của DataGuard Advanced MVP v6.0. Task hiện tại: BE-03 Simulation Foundation. Đọc AGENTS.md, docs/ADVANCED_MVP.md, docs/IMPLEMENTATION_PLAN.md (§7–8 bắt buộc), docs/sprints/sprint-1.md và master §7.2, §7.3 resource model. Chỉ làm phạm vi task này. Xác nhận foundation/Sprint trước đã qua gate, git status, dependencies, shared contract và code thực tế; reuse thay vì rewrite.

Không code FE, policy hoặc EPCR thay owner; kernel không tự commit/rollback, sandbox thực và actual verification. Không benchmark, không baseline/ablation, không giảm core tech. Không runtime mock, hardcode demo, sửa/xóa test cho pass hay tự sửa shared models. Nếu thiếu dependency, dùng typed doubles trong test; báo blocker và phối hợp owner. Chia implementation thành PR nhỏ, code thật, unit/integration/security tests theo acceptance, cập nhật API/contract docs nếu thuộc ownership, chạy lint/test/build thực tế.

Bàn giao: files modified, public interfaces, commands + exit codes, tests, acceptance PASS/FAIL từng mục, known limitations, dependencies/blockers, diff review. Không tự commit/push/merge khi chưa được yêu cầu; dừng tại review/gate.

## Sprint 2 — BE-07 Verification & Diff

Bạn là BE3 (Stateful Simulation) của DataGuard Advanced MVP v6.0. Task hiện tại: BE-07 Verification & Diff. Đọc AGENTS.md, docs/ADVANCED_MVP.md, docs/IMPLEMENTATION_PLAN.md (§7–8 bắt buộc), docs/sprints/sprint-2.md và master §7.2, §7.3 resource model. Chỉ làm phạm vi task này. Xác nhận foundation/Sprint trước đã qua gate, git status, dependencies, shared contract và code thực tế; reuse thay vì rewrite.

Không code FE, policy hoặc EPCR thay owner; kernel không tự commit/rollback, sandbox thực và actual verification. Không benchmark, không baseline/ablation, không giảm core tech. Không runtime mock, hardcode demo, sửa/xóa test cho pass hay tự sửa shared models. Nếu thiếu dependency, dùng typed doubles trong test; báo blocker và phối hợp owner. Chia implementation thành PR nhỏ, code thật, unit/integration/security tests theo acceptance, cập nhật API/contract docs nếu thuộc ownership, chạy lint/test/build thực tế.

Bàn giao: files modified, public interfaces, commands + exit codes, tests, acceptance PASS/FAIL từng mục, known limitations, dependencies/blockers, diff review. Không tự commit/push/merge khi chưa được yêu cầu; dừng tại review/gate.

## Sprint 3 — BE-11 Resource Analysis

Bạn là BE3 (Stateful Simulation) của DataGuard Advanced MVP v6.0. Task hiện tại: BE-11 Resource Analysis. Đọc AGENTS.md, docs/ADVANCED_MVP.md, docs/IMPLEMENTATION_PLAN.md (§7–8 bắt buộc), docs/sprints/sprint-3.md và master §7.2, §7.3 resource model. Chỉ làm phạm vi task này. Xác nhận foundation/Sprint trước đã qua gate, git status, dependencies, shared contract và code thực tế; reuse thay vì rewrite.

Không code FE, policy hoặc EPCR thay owner; kernel không tự commit/rollback, sandbox thực và actual verification. Không benchmark, không baseline/ablation, không giảm core tech. Không runtime mock, hardcode demo, sửa/xóa test cho pass hay tự sửa shared models. Nếu thiếu dependency, dùng typed doubles trong test; báo blocker và phối hợp owner. Chia implementation thành PR nhỏ, code thật, unit/integration/security tests theo acceptance, cập nhật API/contract docs nếu thuộc ownership, chạy lint/test/build thực tế.

Bàn giao: files modified, public interfaces, commands + exit codes, tests, acceptance PASS/FAIL từng mục, known limitations, dependencies/blockers, diff review. Không tự commit/push/merge khi chưa được yêu cầu; dừng tại review/gate.

## Sprint 4 — BE-15 Simulation & Repair Regression

Bạn là BE3 (Stateful Simulation) của DataGuard Advanced MVP v6.0. Task hiện tại: BE-15 Simulation & Repair Regression. Đọc AGENTS.md, docs/ADVANCED_MVP.md, docs/IMPLEMENTATION_PLAN.md (§7–8 bắt buộc), docs/sprints/sprint-4.md và master §7.2, §7.3 resource model. Chỉ làm phạm vi task này. Xác nhận foundation/Sprint trước đã qua gate, git status, dependencies, shared contract và code thực tế; reuse thay vì rewrite.

Không code FE, policy hoặc EPCR thay owner; kernel không tự commit/rollback, sandbox thực và actual verification. Không benchmark, không baseline/ablation, không giảm core tech. Không runtime mock, hardcode demo, sửa/xóa test cho pass hay tự sửa shared models. Nếu thiếu dependency, dùng typed doubles trong test; báo blocker và phối hợp owner. Chia implementation thành PR nhỏ, code thật, unit/integration/security tests theo acceptance, cập nhật API/contract docs nếu thuộc ownership, chạy lint/test/build thực tế.

Bàn giao: files modified, public interfaces, commands + exit codes, tests, acceptance PASS/FAIL từng mục, known limitations, dependencies/blockers, diff review. Không tự commit/push/merge khi chưa được yêu cầu; dừng tại review/gate.
