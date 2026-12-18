import { useState, type FormEvent, type ReactNode } from "react";
import decorCorner from "../assets/decor/corner.svg";
import { AppShell, type MenuKey } from "../layout/AppShell";
import { Activity, Button, Card, Empty, Input, PageHeader, PanelSection, ResultIcon } from "../components/ui";
import { navigate } from "../app/router";
import { formatRelative, formatTime, isNotImplemented } from "../app/format";
import { api } from "../app/api";
import { useApi } from "../app/useApi";
import type { TraceEventView } from "../api/planned";

/** List endpoints do not exist yet: open a run by ID instead of faking a list. */
export function RunLookup({ target, label = "Mở run theo mã" }: { target: (runId: string) => string; label?: string }) {
  const [id, setId] = useState("");
  function go(e: FormEvent) {
    e.preventDefault();
    if (id.trim()) navigate(target(id.trim()));
  }
  return (
    <form className="row gap-8" onSubmit={go} style={{ maxWidth: 520 }}>
      <Input placeholder="Ví dụ: run_7f3a2c" aria-label={label} value={id} onChange={(e) => setId(e.target.value)} />
      <Button type="submit" variant="primary" disabled={!id.trim()}>
        {label}
      </Button>
    </form>
  );
}

export function ListApiGap({ what, endpoint, lookup }: { what: string; endpoint: string; lookup?: ReactNode }) {
  return (
    <Card plain>
      <Empty title={`Chưa có API liệt kê ${what}`}>
        <p>
          Backend mới có API lấy theo mã. Cần bổ sung <code className="t-mono">{endpoint}</code> để hiện danh sách ở đây.
        </p>
        {lookup}
      </Empty>
    </Card>
  );
}

/** accountant_a → AA, manager_a → MA, admin → AD. */
function initialsOf(id: string): string {
  const parts = id.split(/[_.\s-]+/).filter(Boolean);
  return (parts.length > 1 ? parts[0][0] + parts[parts.length - 1][0] : id.slice(0, 2)).toUpperCase();
}

export function actorOf(actorId: string): { actor: "system" | "agent" | "person"; initials: string } {
  const id = actorId.toLowerCase();
  if (id.includes("agent") || id.includes("planner") || id.includes("epcr")) return { actor: "agent", initials: "AI" };
  if (["system", "policy", "simulation", "harness", "verifier", "reconcil"].some((k) => id.includes(k))) return { actor: "system", initials: "HT" };
  return { actor: "person", initials: initialsOf(actorId) };
}

/** Recent events inside the caller's tenant and branches (GET /activity). */
export function ActivityPanel({ title = "Hoạt động", limit = 3, about }: { title?: string; limit?: number; about?: string }) {
  const feed = useApi(() => api.getActivity(), []);
  const items = (feed.data?.items ?? []).filter((it) => !about || it.text.includes(about)).slice(0, limit);
  return (
    <PanelSection title={title}>
      {feed.error !== null && <p className="t-small c-3">{isNotImplemented(feed.error) ? "Backend chưa mở nhật ký hoạt động." : "Không tải được hoạt động."}</p>}
      {feed.data && items.length === 0 && <p className="t-small c-3">Chưa có hoạt động.</p>}
      {items.map((it) => (
        <Activity key={it.event_id} {...actorOf(it.actor_id)} text={it.text} time={formatRelative(it.timestamp, ", ")} />
      ))}
    </PanelSection>
  );
}

/** "What happens next" list in the right panel (2.1, 4.2). */
export function NextSteps({ title, items }: { title: string; items: [string, string][] }) {
  return (
    <section className="stack gap-12">
      <h2 className="t-h3">{title}</h2>
      {items.map(([a, b]) => (
        <div key={a} className="stack gap-2">
          <span>{a}</span>
          <span className="t-small c-3">{b}</span>
        </div>
      ))}
    </section>
  );
}

export function TracePanel({ title = "Trace", events }: { title?: string; events: TraceEventView[] }) {
  return (
    <PanelSection title={title}>
      {events.length === 0 && <p className="t-small c-3">Chưa có sự kiện.</p>}
      {events.map((ev) => {
        const a = actorOf(ev.actor_id);
        return (
          <Activity
            key={ev.event_id}
            actor={a.actor}
            initials={a.initials}
            text={ev.description || `${ev.event_type} · ${ev.actor_id}`}
            time={ev.description ? formatTime(ev.timestamp) : `${formatTime(ev.timestamp)} · ${ev.stage}`}
          />
        );
      })}
    </PanelSection>
  );
}

export function ErrorPage({
  code,
  title,
  description,
  active,
}: {
  code: string;
  title: string;
  description: string;
  active?: MenuKey;
}) {
  return (
    <AppShell crumbs={["DataGuard", code]} active={active} wide>
      <div className="centered">
        <ResultIcon type={code === "403" ? "warning" : "info"} />
        <h1 className="t-h1">{title}</h1>
        <p className="c-3">{description}</p>
        <Button onClick={() => navigate("/")}>Về Tổng quan</Button>
      </div>
      <img className="decor" src={decorCorner} width={360} height={300} alt="" style={{ position: "fixed", right: 0, bottom: 0 }} />
    </AppShell>
  );
}

export { PageHeader };
