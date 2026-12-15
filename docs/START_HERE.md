# DataGuard v6.0 — Hướng dẫn bắt đầu

4 người: BE1 Full-stack (Data Intelligence + Foundation + FE), BE2 Policy & Secure Execution, BE3 Stateful Simulation, BE4 Agent & EPCR/Tech Lead. Full Advanced MVP end-to-end; không benchmark/baseline/ablation. 4 Sprint, giữ BE-01…BE-16, FE là subtask của BE1, không thêm người.

1. Giải nén vào thư mục gốc repo, review diff trước khi ghi đè AGENTS/plan cũ. `docs/ADVANCED_MVP.md` là bản yêu cầu gốc giữ nguyên; roadmap/roles/benchmark gốc không phải task hiện hành. `docs/IMPLEMENTATION_PLAN.md` v6.0 và `docs/sprints/` là execution plan chính thức. Không chạy bản v2–v5/legacy đồng thời. Nếu repo đã có đặc tả gốc khác, đối chiếu trước khi thay.
2. BE1 mở `docs/prompts/BE1.md`, dùng prompt Foundation BE-01A trước. Các owner còn lại review draft bằng prompt trong file của mình, không scaffold cạnh tranh. Merge checkpoint có sign-off.
3. Mỗi người branch từ checkpoint, dùng prompt đúng task/Sprint, đọc AGENTS + master §7–8. BE1 làm BE-01B/C, BE2 BE-02, BE3 BE-03, BE4 BE-04. AI có thể code song song trên clone/worktree riêng, không dùng chung working tree.
4. Mỗi PR nhỏ: task ID, dependencies, actual tests, acceptance PASS/FAIL, blockers. Reviewer khác author, shared contracts cần review của BE4 và owner liên quan. Không tự push/merge nếu chưa được yêu cầu. CI green không tự động đồng nghĩa full MVP.
5. Qua gate mỗi Sprint mới mở Sprint tiếp; BE1 thay mock bằng API thật theo roadmap. S4 clean-checkout backend + browser full-stack demo. Nếu FE/BE chưa ready, ghi blocker, không giả output.

| Người | S1 | S2 | S3 | S4 |
|---|---|---|---|---|
| BE1 | BE-01A foundation → 01B data → 01C FE | BE-05 + 05F | BE-09 + 09F | BE-13 + 13F |
| BE2 | BE-02 | BE-06 | BE-10 | BE-14 |
| BE3 | BE-03 | BE-07 | BE-11 | BE-15 |
| BE4 | BE-04 (review checkpoint trước) | BE-08 | BE-12 | BE-16 |

Final gate: full FR01–19/21 trong scope vòng loại, three core tech thật, 5 repair operators, live provider/MCP, policy/SMT, simulation, EPCR, approval, commit, drift, audit, UI thật. Không tự hạ scope. Functional tests không phải benchmark. Đây là tài liệu kế hoạch, chưa audit hay implement repo thực tế.
