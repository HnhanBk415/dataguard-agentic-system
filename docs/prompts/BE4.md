# Prompts — BE4: Agent & EPCR / Tech Lead

Copy từng prompt đúng Sprint vào AI coding assistant. Không gửi tất cả prompt để AI chạy một lượt.

## Foundation review (trước khi code)

Bạn là BE4 (Agent & EPCR / Tech Lead). Đọc AGENTS.md, docs/IMPLEMENTATION_PLAN.md và docs/FOUNDATION_CHECKPOINT.md, audit draft BE-01A và các contracts liên quan tới master §7.3–7.4 và toàn §8. Review schema, security boundary, method signatures, error/version semantics, migrations và dependencies. Trả feedback cụ thể, test cần có và blockers; không sửa repo hoặc tự scaffold. Chỉ xác nhận sign-off khi đã xem code/contract thật. BE1 sửa và merge khi team duyệt.

## Sprint 1 — BE-04 Contract Review, Planner & Harness

Bạn là BE4 (Agent & EPCR / Tech Lead) của DataGuard Advanced MVP v6.0. Task hiện tại: BE-04 Contract Review, Planner & Harness. Đọc AGENTS.md, docs/ADVANCED_MVP.md, docs/IMPLEMENTATION_PLAN.md (§7–8 bắt buộc), docs/sprints/sprint-1.md và master §7.3–7.4 và toàn §8. Chỉ làm phạm vi task này. Xác nhận foundation/Sprint trước đã qua gate, git status, dependencies, shared contract và code thực tế; reuse thay vì rewrite.

Không code FE hay viết lại ba domain engines; dùng service contracts, Z3 Optimize thật đủ 5 operators, recheck/re-sim, integrate API. Không benchmark, không baseline/ablation, không giảm core tech. Không runtime mock, hardcode demo, sửa/xóa test cho pass hay tự sửa shared models. Nếu thiếu dependency, dùng typed doubles trong test; báo blocker và phối hợp owner. Chia implementation thành PR nhỏ, code thật, unit/integration/security tests theo acceptance, cập nhật API/contract docs nếu thuộc ownership, chạy lint/test/build thực tế.

Bàn giao: files modified, public interfaces, commands + exit codes, tests, acceptance PASS/FAIL từng mục, known limitations, dependencies/blockers, diff review. Không tự commit/push/merge khi chưa được yêu cầu; dừng tại review/gate.

## Sprint 2 — BE-08 Live MCP, Harness & Run API

Bạn là BE4 (Agent & EPCR / Tech Lead) của DataGuard Advanced MVP v6.0. Task hiện tại: BE-08 Live MCP, Harness & Run API. Đọc AGENTS.md, docs/ADVANCED_MVP.md, docs/IMPLEMENTATION_PLAN.md (§7–8 bắt buộc), docs/sprints/sprint-2.md và master §7.3–7.4 và toàn §8. Chỉ làm phạm vi task này. Xác nhận foundation/Sprint trước đã qua gate, git status, dependencies, shared contract và code thực tế; reuse thay vì rewrite.

Không code FE hay viết lại ba domain engines; dùng service contracts, Z3 Optimize thật đủ 5 operators, recheck/re-sim, integrate API. Không benchmark, không baseline/ablation, không giảm core tech. Không runtime mock, hardcode demo, sửa/xóa test cho pass hay tự sửa shared models. Nếu thiếu dependency, dùng typed doubles trong test; báo blocker và phối hợp owner. Chia implementation thành PR nhỏ, code thật, unit/integration/security tests theo acceptance, cập nhật API/contract docs nếu thuộc ownership, chạy lint/test/build thực tế.

Bàn giao: files modified, public interfaces, commands + exit codes, tests, acceptance PASS/FAIL từng mục, known limitations, dependencies/blockers, diff review. Không tự commit/push/merge khi chưa được yêu cầu; dừng tại review/gate.

## Sprint 3 — BE-12 Full EPCR, Z3 & Recovery

Bạn là BE4 (Agent & EPCR / Tech Lead) của DataGuard Advanced MVP v6.0. Task hiện tại: BE-12 Full EPCR, Z3 & Recovery. Đọc AGENTS.md, docs/ADVANCED_MVP.md, docs/IMPLEMENTATION_PLAN.md (§7–8 bắt buộc), docs/sprints/sprint-3.md và master §7.3–7.4 và toàn §8. Chỉ làm phạm vi task này. Xác nhận foundation/Sprint trước đã qua gate, git status, dependencies, shared contract và code thực tế; reuse thay vì rewrite.

Không code FE hay viết lại ba domain engines; dùng service contracts, Z3 Optimize thật đủ 5 operators, recheck/re-sim, integrate API. Không benchmark, không baseline/ablation, không giảm core tech. Không runtime mock, hardcode demo, sửa/xóa test cho pass hay tự sửa shared models. Nếu thiếu dependency, dùng typed doubles trong test; báo blocker và phối hợp owner. Chia implementation thành PR nhỏ, code thật, unit/integration/security tests theo acceptance, cập nhật API/contract docs nếu thuộc ownership, chạy lint/test/build thực tế.

Bàn giao: files modified, public interfaces, commands + exit codes, tests, acceptance PASS/FAIL từng mục, known limitations, dependencies/blockers, diff review. Không tự commit/push/merge khi chưa được yêu cầu; dừng tại review/gate.

## Sprint 4 — BE-16 E2E, Docker & Release

Bạn là BE4 (Agent & EPCR / Tech Lead) của DataGuard Advanced MVP v6.0. Task hiện tại: BE-16 E2E, Docker & Release. Đọc AGENTS.md, docs/ADVANCED_MVP.md, docs/IMPLEMENTATION_PLAN.md (§7–8 bắt buộc), docs/sprints/sprint-4.md và master §7.3–7.4 và toàn §8. Chỉ làm phạm vi task này. Xác nhận foundation/Sprint trước đã qua gate, git status, dependencies, shared contract và code thực tế; reuse thay vì rewrite.

Không code FE hay viết lại ba domain engines; dùng service contracts, Z3 Optimize thật đủ 5 operators, recheck/re-sim, integrate API. Không benchmark, không baseline/ablation, không giảm core tech. Không runtime mock, hardcode demo, sửa/xóa test cho pass hay tự sửa shared models. Nếu thiếu dependency, dùng typed doubles trong test; báo blocker và phối hợp owner. Chia implementation thành PR nhỏ, code thật, unit/integration/security tests theo acceptance, cập nhật API/contract docs nếu thuộc ownership, chạy lint/test/build thực tế.

Bàn giao: files modified, public interfaces, commands + exit codes, tests, acceptance PASS/FAIL từng mục, known limitations, dependencies/blockers, diff review. Không tự commit/push/merge khi chưa được yêu cầu; dừng tại review/gate.
