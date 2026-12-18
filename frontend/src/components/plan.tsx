import { navigate } from "../app/router";
import { formatVnd } from "../app/format";
import type { PlanStep, ResourceEffect, StepTraceStatus } from "../api/planned";
import { Tag, type TagColor } from "./ui";

/* ---------- Pipeline: the six stages of a run (Figma 7.x) ---------- */

export type StageKey = "reconciliation" | "plan" | "policy" | "simulation" | "repair" | "approval";
export interface PipelineStage {
  key: StageKey;
  to: string | null;
  done: boolean;
}
const STAGE_NAME: Record<StageKey, string> = {
  reconciliation: "Đối soát",
  plan: "Kế hoạch",
  policy: "Kiểm tra quyền",
  simulation: "Mô phỏng",
  repair: "Sửa kế hoạch",
  approval: "Duyệt",
};

export function Pipeline({ stages, current }: { stages: PipelineStage[]; current: StageKey }) {
  return (
    <nav className="pipeline" aria-label="Các bước của run">
      {stages.map((s, i) => (
        <button
          key={s.key}
          type="button"
          className={`pipeline__step ${s.done ? "is-done" : ""}`}
          aria-current={s.key === current ? "step" : undefined}
          disabled={!s.to}
          title={s.to ? undefined : "Run này không có bước này"}
          onClick={() => s.to && navigate(s.to)}
        >
          <span className="pipeline__num">{i + 1}</span>
          {STAGE_NAME[s.key]}
        </button>
      ))}
    </nav>
  );
}

/* ---------- Plan steps (Figma component PlanStep, 6 states) ---------- */

export type StepState = "idle" | "running" | "passed" | "violated" | "skipped" | "human";
export const STATE_OF_TRACE: Record<StepTraceStatus, StepState> = {
  PASSED: "passed",
  VIOLATED: "violated",
  SKIPPED: "skipped",
  WAITING_HUMAN: "human",
};
const STATE_TAG: Record<StepState, [TagColor, string]> = {
  idle: ["gray", "Chưa chạy"],
  running: ["blue", "Đang chạy"],
  passed: ["success", "Đạt"],
  violated: ["danger", "Vi phạm"],
  skipped: ["gray", "Không chạy"],
  human: ["warning", "Chờ người"],
};

export interface StepView {
  step: PlanStep;
  state: StepState;
  /** Balances recorded by the simulation after each line; empty while the step has not run. */
  effects: ResourceEffect[];
}

function Balance({ effect }: { effect?: ResourceEffect }) {
  if (!effect) return <span />;
  if (effect.after > effect.limit) return <span className="c-danger t-semibold">Vượt {formatVnd(effect.after - effect.limit)}</span>;
  const left = effect.limit - effect.after;
  return <span className={`c-3 ${left === 0 ? "t-semibold" : ""}`}>Còn {formatVnd(left)}</span>;
}

export function PlanSteps({ views }: { views: StepView[] }) {
  return (
    <div className="plan" role="table" aria-label="Danh sách hành động">
      <div className="plan__head" role="row">
        {["Hành động", "Thay đổi", "Căn cứ", "Trạng thái"].map((h) => (
          <span key={h} role="columnheader">
            {h}
          </span>
        ))}
      </div>
      {views.map(({ step, state, effects }, i) => {
        // Draw the rail only between neighbours that really depend on each other.
        const up = i > 0 && step.depends_on.includes(views[i - 1].step.number);
        const down = i < views.length - 1 && views[i + 1].step.depends_on.includes(step.number);
        const [color, label] = STATE_TAG[state];
        return (
          <div key={step.number} className={`plan__item plan__item--${state}`} role="rowgroup">
            <div className="plan__row" role="row">
              <div className={`plan__rail ${up ? "has-up" : ""} ${down ? "has-down" : ""}`}>
                <span className="plan__badge">{step.number}</span>
              </div>
              <div className="plan__body">
                <div className="stack gap-2" role="cell">
                  <span className="t-h3 plan__title">{step.title}</span>
                  <span className="t-small c-3">{step.target}</span>
                </div>
                <span role="cell" className="plan__change">
                  {step.change}
                </span>
                <span role="cell" className="t-small c-3">
                  {step.basis}
                </span>
                <span role="cell">
                  <Tag color={color}>{label}</Tag>
                </span>
              </div>
            </div>
            {step.lines.length > 0 && (
              <div className="plan__lines-row">
                <div className={`plan__rail ${down ? "is-through" : ""}`} />
                <div className="plan__lines">
                  {step.lines.map((l) => {
                    const effect = effects.find((e) => e.target === l.target);
                    const over = effect !== undefined && effect.after > effect.limit;
                    return (
                      <div key={l.target} className="plan__line" role="row">
                        <span role="cell">{l.target}</span>
                        <span role="cell" className={`t-semibold ${over ? "c-danger" : ""}`}>
                          {formatVnd(l.amount_vnd, true)}
                        </span>
                        <span role="cell" className="c-3">
                          {l.evidence_id ?? "—"}
                        </span>
                        <span role="cell">
                          <Balance effect={effect} />
                        </span>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

export function StepProgress({ views }: { views: StepView[] }) {
  // A hand-off to a person only counts as reached once every automatic step before it has passed.
  const settled = views.every((v) => v.state === "passed" || v.state === "human");
  return (
    <div className="progress" aria-hidden="true">
      {views.map((v) => (
        <span key={v.step.number} className={`progress__bar progress__bar--${v.state === "human" && !settled ? "idle" : v.state}`} />
      ))}
    </div>
  );
}
