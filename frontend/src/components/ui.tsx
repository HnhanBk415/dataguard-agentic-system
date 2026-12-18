import {
  useEffect,
  useId,
  useRef,
  type ButtonHTMLAttributes,
  type InputHTMLAttributes,
  type ReactNode,
  type SelectHTMLAttributes,
  type TextareaHTMLAttributes,
} from "react";
import type { RunStatus } from "../api/types";
import { GROUP_COLOR, STATUS_META, describeError } from "../app/format";
import { isMockMode } from "../app/api";
import { Icon, type IconName } from "./Icon";

/* Figma: Components › Button (38:3652) — Type × State; states come from CSS (:hover/:active/:disabled). */
type ButtonType = "primary" | "secondary" | "outline" | "text" | "danger";
export function Button({
  variant = "secondary",
  icon,
  block,
  className = "",
  children,
  type = "button",
  ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: ButtonType; icon?: IconName; block?: boolean }) {
  return (
    <button type={type} className={`btn btn--${variant} ${block ? "btn--block" : ""} ${className}`} {...rest}>
      {icon && <Icon name={icon} />}
      {children}
    </button>
  );
}

/* Figma: Tag (38:3714). Text stays text/1; color lives in background and dot only. */
export type TagColor = "gray" | "blue" | "turquoise" | "success" | "warning" | "danger";
export function Tag({ color = "gray", children }: { color?: TagColor; children: ReactNode }) {
  const dot = color === "success" || color === "warning" || color === "danger";
  return (
    <span className={`tag tag--${color}`}>
      {dot && <span className="dot" />}
      {children}
    </span>
  );
}

export function ApiGapTag() {
  return <Tag color="warning">Cần bổ sung API</Tag>;
}

/* Figma: Run Status Badge (38:3751) — 5 color groups. */
export function StatusBadge({ status }: { status: RunStatus }) {
  const meta = STATUS_META[status];
  return (
    <span className="status" title={status}>
      <span className="dot" style={{ background: GROUP_COLOR[meta.group] }} />
      {meta.label}
    </span>
  );
}

export function MockBadge() {
  return isMockMode() ? (
    <span className="mock-badge" title="Dữ liệu giả lập cho dev, không phải backend thật">
      MOCK
    </span>
  ) : null;
}

/* Figma: Alert (42:3588). */
type AlertType = "info" | "success" | "warning" | "error";
const ALERT_ICON: Record<AlertType, IconName> = { info: "info", success: "check", warning: "alert", error: "x" };
export function Alert({ type = "info", title, children }: { type?: AlertType; title: ReactNode; children?: ReactNode }) {
  return (
    <div className={`alert alert--${type}`} role={type === "error" ? "alert" : "status"}>
      <Icon name={ALERT_ICON[type]} />
      <div className="stack gap-2 grow">
        <div className="alert__title">{title}</div>
        {children && <div className="alert__desc">{children}</div>}
      </div>
    </div>
  );
}

export function ErrorAlert({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const info = describeError(error);
  return (
    <Alert type={info.status === 501 ? "info" : "error"} title={info.title}>
      <span>{info.detail}</span>
      {onRetry && info.status !== 501 && (
        <div style={{ marginTop: 8 }}>
          <Button variant="outline" onClick={onRetry}>
            Thử lại
          </Button>
        </div>
      )}
    </Alert>
  );
}

/* Figma: Input / Select / Textarea (38:3698). */
export function Field({
  label,
  hint,
  error,
  children,
  badge,
}: {
  label: ReactNode;
  hint?: ReactNode;
  error?: ReactNode;
  children: (id: string) => ReactNode;
  badge?: ReactNode;
}) {
  const id = useId();
  return (
    <div className="field">
      <div className="row gap-8">
        <label className="field__label" htmlFor={id}>
          {label}
        </label>
        {badge}
      </div>
      {children(id)}
      {error ? <div className="field__error">{error}</div> : hint ? <div className="field__hint">{hint}</div> : null}
    </div>
  );
}

export function Input({ className = "", ...props }: InputHTMLAttributes<HTMLInputElement>) {
  return <input className={`input ${className}`} {...props} />;
}

export function Textarea({ className = "", ...props }: TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return <textarea className={`input ${className}`} {...props} />;
}

export function Select({ children, ...props }: SelectHTMLAttributes<HTMLSelectElement>) {
  return (
    <div className="select-wrap">
      <select className="input" {...props}>
        {children}
      </select>
      <Icon name="chevron-down" />
    </div>
  );
}

export function Checkbox({
  label,
  checked,
  disabled,
  onChange,
}: {
  label: ReactNode;
  checked: boolean;
  disabled?: boolean;
  onChange?: (v: boolean) => void;
}) {
  return (
    <label className={`check ${disabled ? "check--disabled" : ""}`}>
      <input type="checkbox" checked={checked} disabled={disabled} onChange={(e) => onChange?.(e.target.checked)} />
      {label}
    </label>
  );
}

export function Radio({
  label,
  name,
  checked,
  onChange,
}: {
  label: ReactNode;
  name: string;
  checked: boolean;
  onChange: () => void;
}) {
  return (
    <label className="check">
      <input type="radio" name={name} checked={checked} onChange={onChange} />
      {label}
    </label>
  );
}

export function Switch({ label, checked, onChange }: { label: ReactNode; checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <label className="switch">
      <input type="checkbox" role="switch" checked={checked} onChange={(e) => onChange(e.target.checked)} />
      <span className="switch__track" />
      {label}
    </label>
  );
}

/* Surfaces */
export function Card({
  title,
  icon,
  extra,
  plain,
  children,
}: {
  title?: ReactNode;
  icon?: IconName;
  extra?: ReactNode;
  plain?: boolean;
  children: ReactNode;
}) {
  return (
    <section className={`card ${plain ? "card--plain" : ""}`}>
      {title && (
        <div className="card__head">
          {icon && <Icon name={icon} />}
          <h3 className="t-h3">{title}</h3>
          {extra && <div className="grow row gap-8" style={{ justifyContent: "flex-end" }}>{extra}</div>}
        </div>
      )}
      {children}
    </section>
  );
}

export function PageHeader({
  title,
  subtitle,
  badge,
  actions,
}: {
  title: ReactNode;
  subtitle?: ReactNode;
  badge?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <header className="page-head">
      <div className="stack gap-4 grow">
        <div className="row gap-8 wrap">
          <h1 className="t-h1">{title}</h1>
          {badge}
          <MockBadge />
        </div>
        {subtitle && <p className="c-3">{subtitle}</p>}
      </div>
      {actions && <div className="row gap-8">{actions}</div>}
    </header>
  );
}

/* Figma: Statistic Card (40:3651) — tints Blue / Turquoise / Surface. */
export function Stat({
  title,
  value,
  hint,
  tint = "blue",
}: {
  title: ReactNode;
  value: ReactNode;
  hint?: ReactNode;
  tint?: "blue" | "turquoise" | "surface";
}) {
  return (
    <div className={`stat stat--${tint}`}>
      <div className="t-h3">{title}</div>
      <div className="stat__value">{value}</div>
      {hint && <div className="t-small c-3">{hint}</div>}
    </div>
  );
}

/* Figma 5.6 / 7.5 — completed checks, one per line or spread across a row. */
export function CheckList({ items, inline }: { items: { label: ReactNode; passed?: boolean }[]; inline?: boolean }) {
  return (
    <ul className={`checks ${inline ? "checks--inline" : ""}`}>
      {items.map((it, i) => (
        <li key={i} className={it.passed === false ? "c-danger" : ""}>
          <Icon name={it.passed === false ? "x" : "check"} />
          {it.label}
        </li>
      ))}
    </ul>
  );
}

/* Figma: Descriptions Row (42:3647). */
export function Descriptions({ items }: { items: [ReactNode, ReactNode, boolean?][] }) {
  return (
    <dl className="desc">
      {items.map(([label, value, mono], i) => (
        <div className="desc__row" key={i}>
          <dt className="desc__label">{label}</dt>
          <dd className={`desc__value ${mono ? "t-mono" : ""}`} style={{ margin: 0 }}>
            {value}
          </dd>
        </div>
      ))}
    </dl>
  );
}

/* Figma: Tab (40:3578). */
export function Tabs<T extends string>({
  items,
  value,
  onChange,
}: {
  items: { id: T; label: ReactNode }[];
  value: T;
  onChange: (id: T) => void;
}) {
  return (
    <div className="tabs" role="tablist">
      {items.map((it) => (
        <button
          key={it.id}
          type="button"
          role="tab"
          className="tab"
          aria-selected={it.id === value}
          onClick={() => onChange(it.id)}
        >
          {it.label}
        </button>
      ))}
    </div>
  );
}

/* Figma: Steps Item (40:3611). */
export type StepStatus = "finish" | "process" | "wait" | "error";
export function Steps({ items }: { items: { status: StepStatus; title: ReactNode; description?: ReactNode }[] }) {
  return (
    <ol className="steps" style={{ listStyle: "none", margin: 0, padding: 0 }}>
      {items.map((s, i) => (
        <li key={i} className={`step step--${s.status}`}>
          <span className="step__icon">
            {s.status === "finish" ? <Icon name="check" size={14} /> : s.status === "error" ? <Icon name="x" size={14} /> : i + 1}
          </span>
          <span className="step__body">
            <span className="step__title">{s.title}</span>
            <span className="t-small c-3">{s.description ?? "—"}</span>
          </span>
          {i < items.length - 1 && <span className="step__tail" />}
        </li>
      ))}
    </ol>
  );
}

/* Figma: Activity Item (40:3670) — right panel audit/trace feed. */
export function Activity({
  actor,
  initials,
  text,
  time,
}: {
  actor: "system" | "agent" | "person";
  initials: string;
  text: ReactNode;
  time: ReactNode;
}) {
  return (
    <div className="activity">
      <span className={`activity__avatar activity__avatar--${actor}`}>{initials}</span>
      <div className="stack gap-2 grow">
        <span>{text}</span>
        <span className="t-small c-3">{time}</span>
      </div>
    </div>
  );
}

export function PanelSection({ title, children }: { title: ReactNode; children: ReactNode }) {
  return (
    <section className="stack gap-8">
      <h2 className="t-h3">{title}</h2>
      {children}
    </section>
  );
}

/* Figma: Table Cell (40:3635). Amounts right-aligned, IDs mono. */
export interface Column<T> {
  header: ReactNode;
  width?: number;
  align?: "left" | "right";
  mono?: boolean;
  render: (row: T) => ReactNode;
}
export function Table<T>({
  columns,
  rows,
  rowKey,
  onRowClick,
  empty,
}: {
  columns: Column<T>[];
  rows: T[];
  rowKey: (row: T) => string;
  onRowClick?: (row: T) => void;
  empty?: ReactNode;
}) {
  if (rows.length === 0 && empty) return <>{empty}</>;
  return (
    <table className="table">
      <colgroup>
        {columns.map((c, i) => (
          <col key={i} style={c.width ? { width: c.width } : undefined} />
        ))}
      </colgroup>
      <thead>
        <tr>
          {columns.map((c, i) => (
            <th key={i} className={c.align === "right" ? "num" : ""}>
              {c.header}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr
            key={rowKey(r)}
            className={onRowClick ? "is-link" : ""}
            onClick={onRowClick ? () => onRowClick(r) : undefined}
            tabIndex={onRowClick ? 0 : undefined}
            onKeyDown={onRowClick ? (e) => e.key === "Enter" && onRowClick(r) : undefined}
          >
            {columns.map((c, i) => (
              <td key={i} className={`${c.align === "right" ? "num" : ""} ${c.mono ? "mono" : ""}`}>
                {c.render(r)}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/* Figma: Result Icon (42:3688). */
export function ResultIcon({ type }: { type: "success" | "warning" | "error" | "info" }) {
  const name: IconName = type === "success" ? "check" : type === "warning" ? "alert" : type === "error" ? "x" : "info";
  return (
    <span className={`result-icon result-icon--${type}`}>
      <Icon name={name} size={24} />
    </span>
  );
}

export function Empty({ title, children }: { title: ReactNode; children?: ReactNode }) {
  return (
    <div className="empty">
      <ResultIcon type="info" />
      <div className="t-h3" style={{ color: "var(--color-text-1)" }}>
        {title}
      </div>
      {children}
    </div>
  );
}

export function Loading({ label = "Đang tải…" }: { label?: string }) {
  return (
    <div className="empty" role="status" aria-live="polite">
      {label}
    </div>
  );
}

/* Figma: Modal (42:3689) — native overlay with focus on open and Esc to close. */
export function Modal({
  title,
  subtitle,
  onClose,
  footer,
  width,
  children,
}: {
  title: ReactNode;
  subtitle?: ReactNode;
  onClose: () => void;
  footer: ReactNode;
  width?: number;
  children?: ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  useEffect(() => ref.current?.focus(), []);
  return (
    <div className="overlay" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal" role="dialog" aria-modal="true" aria-label={typeof title === "string" ? title : undefined} tabIndex={-1} ref={ref} style={width ? { maxWidth: width } : undefined}>
        <div className="modal__head">
          <h2 className="t-h2">{title}</h2>
          {subtitle && <p className="c-3">{subtitle}</p>}
        </div>
        {children && <div className="modal__body">{children}</div>}
        <div className="modal__foot">{footer}</div>
      </div>
    </div>
  );
}

/* Figma: Message (42:3605). */
export function Toast({ type = "success", children, onDone }: { type?: "success" | "error"; children: ReactNode; onDone: () => void }) {
  useEffect(() => {
    const t = window.setTimeout(onDone, 3500);
    return () => window.clearTimeout(t);
  }, [onDone]);
  return (
    <div className={`toast toast--${type}`} role="status">
      <Icon name={type === "success" ? "check" : "x"} />
      {children}
    </div>
  );
}
