# DataGuard Agentic System
> Understand -> Simulate -> Verify -> Recover -> Execute -> Safely

Hệ thống Agentic AI đối soát và xử lý sai lệch dữ liệu doanh nghiệp đa nguồn thông qua kiểm soát đặc quyền, mô phỏng trước thực thi và phục hồi kế hoạch có ràng buộc.

## 1. Tổng quan hệ thống

DataGuard hướng đến doanh nghiệp có dữ liệu đơn hàng, thanh toán và doanh thu phân tán giữa CSV, Excel và các cơ sở dữ liệu. Người dùng giao nhiệm vụ bằng ngôn ngữ tự nhiên các Agent, hệ thống đối soát dữ liệu, thu thập bằng chứng và đề xuất kế hoạch xử lý sai lệch.

Khác với AI Agent thông thường chỉ thực thi trực tiếp các tools calling, DataGuard Agentic System sử dụng **Verified Execution Harness** để kiểm soát quyền hạn, mô phỏng tác động và phục hồi kế hoạch không hợp lệ trước khi cho phép cập nhật dữ liệu vận hành.

### Overview Pipeline

```mermaid
flowchart TD
    D["Multi-source Data<br/>CSV · Excel · SQLite"] --> R["Data Reconciliation<br/>Evidence & Provenance"]
    U["Natural Language Task"] --> P["Agent Planner<br/>Policy-scoped MCP Reads"]
    R --> P
    P --> C["Structured Plan DAG & Execution Contract"]
    T["Trusted Policies & Business Rules"] -.-> C

    subgraph H["Verified Execution Harness"]
        G["Policy Enforcement Engine<br/>Dynamic Policy · SMT · Capability Control"]
        S["Stateful Simulation Engine<br/>DB Snapshot · Tool Contracts · Business Verification"]
        E["Evidence-Grounded Policy-Constrained Plan Repair (EPCR)<br/>Violation Analysis · Dependency Analysis · Z3 Optimization"]
        G -->|Authorized| S
        G -->|Repairable policy violation| E
        S -->|Business violation| E
    end

    C --> G
    G -->|Non-repairable denial| X["Safe Stop / Manual Review"]
    E -->|Repaired plan| C
    E -->|No feasible repair / Budget exhausted| X
    S -->|Verified| A{"Human Approval"}
    A -->|Rejected| X
    A -->|Approved| V["State Revalidation & Atomic Transaction"]
    V -->|State drift| N["Invalidate Approval & Refresh Context"]
    N --> P
    V -->|Execution or verification failure| F["Rollback"]
    V -->|Verified commit| O["Updated Database · Report · Audit Trail"]

    classDef policy fill:#e0eaff,stroke:#3865a7,color:#172f52,stroke-width:2px;
    classDef simulation fill:#dff5f0,stroke:#287d70,color:#173e37,stroke-width:2px;
    classDef repair fill:#fff0d8,stroke:#b87928,color:#54350d,stroke-width:2px;
    class G policy;
    class S simulation;
    class E repair;
```

## 2. Thành phần cốt lõi

### 2.1. Policy Enforcement Engine

Kiểm soát AI Agent được phép đọc và thay đổi những dữ liệu nào. Chính sách thực thi được giới hạn theo quyền người dùng, quy định doanh nghiệp và phạm vi tác vụ.

- **Dynamic Policy:** Biên dịch chính sách theo từng tác vụ, mặc định từ chối nếu không được cấp quyền.
- **Fine-grained Privilege Control:** Kiểm tra tool, tham số, bản ghi thực tế và phạm vi chi nhánh.
- **SMT Policy Comparison:** Sử dụng Z3 để kiểm tra chính sách đề xuất có mở rộng đặc quyền hay không.
- **Capability & Provenance Enforcement:** Kiểm tra quyền sử dụng dữ liệu và nguồn bằng chứng theo phạm vi được theo dõi.

```mermaid
flowchart TD
    E[Enterprise Policy] --> C[Task Policy Compiler]
    U[Authenticated User Scope] --> C
    T[Validated Task Scope] --> C
    C --> P[Effective Versioned Policy]
    N[Proposed Policy Restriction] --> Z[Z3: new AND NOT old]
    P -.-> Z
    Z -->|SAT / unknown / timeout| D[Reject Policy Update]
    Z -->|UNSAT| K[Accept Restriction]
    K --> P
    A[Read Call or Proposed Action] --> V[Validate Schema and Resolve Actual Target]
    P --> Q{Policy and evidence checks passed?}
    V --> Q
    EV[Evidence Registry] --> Q
    Q -->|No| X[Structured Denial and Audit]
    X --> EP[EPCR if Repairable / Safe Stop]
    Q -->|Yes| O{Request type}
    O -->|Read| R[Scoped Read Handler]
    O -->|Proposed write| S[Sandbox Only]
    O -->|Approved runtime write| H[Commit Controller Only]
```

### 2.2. Stateful Simulation Engine

Mô phỏng toàn bộ kế hoạch trên bản sao SQLite cô lập để kiểm chứng tác động nghiệp vụ trước khi ghi vào cơ sở dữ liệu vận hành.

- **Stateful Sandbox:** Tạo snapshot nhất quán và thực thi thử bằng cùng logic nghiệp vụ với runtime.
- **Plan DAG & Tool Contracts:** Quản lý quan hệ phụ thuộc, điều kiện trước và sau mỗi hành động.
- **Symbolic Business Verification:** Kiểm tra ràng buộc trạng thái trung gian, trạng thái cuối và mục tiêu nghiệp vụ.
- **State Diff:** Hiển thị những bản ghi và trường dữ liệu thay đổi để phục vụ phê duyệt.

```mermaid
flowchart TD
    D[(Operational SQLite)] --> B[Consistent Snapshot]
    B --> S[(Isolated Sandbox SQLite)]
    P[Authorized Plan DAG] --> K[Topological Scheduler]
    K --> C[Check Dependencies and Preconditions]
    S --> C
    C --> Q{Preconditions valid?}
    Q -->|No| X[Violation Trace and Discard Sandbox]
    Q -->|Yes| H[Execute Typed Handler on Sandbox]
    H --> I{Postconditions and intermediate invariants valid?}
    I -->|No / exception| X
    I -->|Yes| N{More actions?}
    N -->|Yes| C
    N -->|No| F{Final goal, invariants and scope valid?}
    F -->|No| X
    F -->|Yes| DF[Normalized Before-After Data Diff]
    DF --> A[Verified Plan and Approval Package]
    X --> R[EPCR]
```

### 2.3. Evidence-Grounded Policy-Constrained Plan Repair (EPCR)

**EPCR là phương pháp phục hồi kế hoạch đề xuất của DataGuard.** Thay vì chỉ yêu cầu LLM lập kế hoạch lại, EPCR sử dụng phản hồi vi phạm từ hai engine trên, bằng chứng nghiệp vụ và các quan hệ phụ thuộc để tìm phương án sửa kế hoạch có ràng buộc.

- **Violation & Dependency Analysis:** Xác định lỗi, tài nguyên dùng chung và các hành động bị ảnh hưởng.
- **Candidate Generation:** Sinh phương án `REMOVE`, `REPLACE`, `ADJUST`, `DEFER` hoặc `SPLIT` dựa trên bằng chứng.
- **Constraint Optimization:** Dùng Z3 Optimize để chọn phương án khả thi, ưu tiên hoàn thành mục tiêu hợp lệ, sau đó giảm số chỉnh sửa và chi phí.
- **Re-verification:** Kiểm tra lại toàn bộ chính sách và mô phỏng trên snapshot mới; không tự mở rộng quyền.

```mermaid
flowchart TD
    V[Invalid Plan and Structured Violation] --> I[Violation Localization and Dependency Analysis]
    I --> C[Bounded Candidate Generation]
    E[Eligible Evidence and Trusted Policy] --> F[Compile Hard Constraints]
    R[Business Rules and Goal Constraints] --> F
    C --> F
    F --> Z[Z3 Optimize: Goal Coverage, Edits, Cost]
    Z --> Q{Feasible candidate within budget?}
    Q -->|No / timeout| STOP[Needs Review or Safe Stop]
    Q -->|Yes| P[New Plan Revision]
    P --> G{Full Policy Recheck}
    G -->|Authorized| S[Fresh Sandbox Simulation and Verification]
    G -->|Denied| B{Repairable and budget remains?}
    S --> K{Verified?}
    K -->|No| B
    B -->|Yes| V
    B -->|No| STOP
    K -->|Yes| A[Verified Plan and Human Approval]
```

Nếu không tồn tại phương án khả thi trong tập ứng viên và ngân sách phục hồi, hệ thống dừng an toàn hoặc chuyển xác minh thủ công. Kế hoạch đã kiểm chứng vẫn cần được phê duyệt và kiểm tra lại trạng thái trong transaction trước khi commit.

## 3. Cơ sở lý thuyết

DataGuard kết hợp Agentic AI, kiểm soát đặc quyền, mô phỏng trạng thái và lập kế hoạch có ràng buộc theo hướng neuro-symbolic: LLM hiểu yêu cầu và đề xuất kế hoạch; các cơ chế xác định kiểm soát, kiểm chứng và hỗ trợ phục hồi.

| Nghiên cứu / nền tảng | Kỹ thuật tham khảo | Áp dụng dự kiến |
| --- | --- | --- |
| [Progent (2025)](https://arxiv.org/abs/2504.11703) | Fine-grained privilege control, dynamic policies và SMT-based policy comparison | Policy Enforcement Engine |
| [CaMeL (2025)](https://arxiv.org/abs/2503.18813) | Tách luồng điều khiển khỏi dữ liệu không đáng tin cậy; capability và provenance | Kiểm soát nguồn dữ liệu và quyền sử dụng bằng chứng trong phạm vi MVP |
| [AgentSpec (2025)](https://arxiv.org/abs/2503.18666) | Runtime enforcement bằng quy tắc có cấu trúc | Kiểm chứng hành động và phản hồi vi phạm |
| [ToolEmu (2023/2024)](https://arxiv.org/abs/2309.15817) | Sandboxed tool execution để đánh giá rủi ro của Agent | Stateful Simulation Engine sử dụng SQLite thật thay vì LLM-emulated sandbox |
| [LLM+P (2023)](https://arxiv.org/abs/2304.11477) | Kết hợp LLM và classical planning | Nền tảng cho structured planning và EPCR kết hợp solver |

EPCR là thiết kế đề xuất của nhóm, không phải tên một phương pháp đã được chứng minh trong các paper trên.

## 4. Cấu trúc thư mục

Chi tiết và lý do: [docs/adr/0001-repo-layout.md](docs/adr/0001-repo-layout.md).

```
dataguard-agentic-system/
├── AGENTS.md                 # Quy tắc cho thành viên và AI coding assistants
├── backend/
│   ├── configs/              # Enterprise policy, business rules, settings
│   ├── src/dataguard/
│   │   ├── core/             # Shared contracts (BE1 draft, BE4 review)
│   │   ├── db/               # Connection, repositories, migrations/{domain,workflow}
│   │   ├── data_engine/      # BE1: CSV/XLSX/SQLite loaders, mapping, normalize
│   │   ├── reconciliation/   # BE1: matcher, discrepancy, cases
│   │   ├── evidence/         # BE1: evidence registry, provenance graph
│   │   ├── reporting/        # BE1: reports
│   │   ├── identity/         # BE2: principal, session
│   │   ├── policy/           # BE2: DSL, compiler, enforcer, SMT, capability, budgets
│   │   ├── execution/        # BE2: approval, revalidation, atomic commit
│   │   ├── audit/            # BE2: hash-chain audit
│   │   ├── tools/            # BE3: typed tool registry + handlers (simulation & commit)
│   │   ├── simulation/       # BE3: snapshot, scheduler, kernel, diff, resources
│   │   ├── verification/     # BE3: invariants, baseline compare, goals
│   │   ├── planner/          # BE4: intent, LangGraph, LLM adapter, prompts
│   │   ├── mcp/              # BE4: scoped read server + client
│   │   ├── repair/           # BE4: EPCR, 5 operators, Z3 Optimize
│   │   ├── harness/          # BE4: prepare/loop/retry, run store
│   │   ├── api/              # FastAPI app + routers (one per owner)
│   │   └── cli.py            # Local-only seed / reset
│   └── tests/                # unit/, integration/, security/, live/, fixtures/
├── frontend/                 # BE1: React + TypeScript + Vite
├── datasets/                 # Synthetic fixtures, 3 schema variants, scenarios
├── var/                      # Runtime SQLite/uploads (gitignored)
└── docs/                     # Spec, implementation plan, sprints, prompts, adr/
```

Cài đặt môi trường phát triển:

```bash
cd backend
pip install -e ".[dev]"
python -m pytest
```

## 5. Phân công

Công việc được chia theo luồng xử lý của pipeline. Mỗi thành viên phụ trách một phần agent/symbolic control và phần dữ liệu/runtime gắn liền với nó.

| | Thành viên 1: Understand & Authorize | Thành viên 2: Simulate, Repair & Execute |
| --- | --- | --- |
| Agent & Control | `planner/`, `policy/` (Task Policy Compiler, Enforcer, Z3 SMT Policy Comparison, Provenance) | `repair/` (EPCR, Z3 Optimize), `harness.py` |
| Data & Runtime | `ingestion/`, `reconciliation/`, `mcp/` | `simulation/` (Sandbox, Handlers, Verifier, Diff), `execution/`, `audit/` |
| Bàn giao | `Plan`, `Evidence`, policy `Violation` | simulation `Violation`, kế hoạch đã sửa, kết quả commit |

Ranh giới giữa hai phần:

- `core/` là hợp đồng chung; mọi thay đổi cần cả hai thành viên review.
- Tool Contracts và Handlers do Thành viên 2 phụ trách; danh sách tool được thống nhất từ đầu.
- Kế hoạch do EPCR sửa luôn phải đi qua `enforcer.check(plan)` của Thành viên 1; EPCR không tự mở rộng quyền.
- Interface chính: `enforcer.check(plan) -> list[Violation]` và `simulator.run(plan) -> SimulationResult`.

### Lộ trình

| Giai đoạn | Thành viên 1 | Thành viên 2 |
| --- | --- | --- |
| 0. Thống nhất (làm chung) | Chốt schema `core/`, danh sách tool, 3–5 kịch bản trong `data/scenarios/`, hai interface chính | (làm chung) |
| 1. Vertical slice (1 kịch bản) | Dữ liệu mẫu, đối soát, planner cơ bản, enforcer cơ bản | Sandbox, 2–3 handlers, verifier cơ bản, EPCR với `REMOVE` |
| 2. Hoàn thiện | SMT Policy Comparison, provenance, MCP server | Đủ 5 loại edit, Z3 Optimize, repair budget, commit, rollback, state drift |
| 3. Đánh giá & demo (làm chung) | Baseline LLM-only replanning, UI phê duyệt | Chạy EPCR trên benchmark, demo |

Mỗi thành viên dùng stub cho phần của người còn lại ở giai đoạn 1 để làm việc song song. Làm việc trên branch riêng, merge vào `main` qua pull request và cần pass integration test theo kịch bản.


