import { useState, type FormEvent, type ReactNode } from "react";
import decorCorner from "../assets/decor/corner.svg";
import { AppShell, type MenuKey } from "../layout/AppShell";
import { Activity, Button, Card, Empty, Input, PageHeader, PanelSection, ResultIcon } from "../components/ui";
import { navigate } from "../app/router";
import { formatTime } from "../app/format";
import type { TraceEvent } from "../api/types";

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

export function actorOf(actorId: string): { actor: "system" | "agent" | "person"; initials: string } {
  const id = actorId.toLowerCase();
  if (id.includes("agent") || id.includes("planner") || id.includes("epcr")) return { actor: "agent", initials: "AI" };
  if (["system", "policy", "simulation", "harness", "verifier"].some((k) => id.includes(k))) return { actor: "system", initials: "HT" };
  return { actor: "person", initials: actorId.slice(0, 2).toUpperCase() };
}

export function TracePanel({ title = "Trace", events }: { title?: string; events: TraceEvent[] }) {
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
            text={`${ev.event_type} · ${ev.actor_id}`}
            time={`${formatTime(ev.timestamp)} · ${ev.stage}`}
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
    <AppShell crumbs={["DataGuard", code]} active={active}>
      <div className="centered">
        <ResultIcon type={code === "403" ? "warning" : "info"} />
        <h1 className="t-h1">{title}</h1>
        <p className="c-3">{description}</p>
        <Button onClick={() => navigate("/")}>Về Tổng quan</Button>
      </div>
      <img className="decor" src={decorCorner} width={360} height={300} alt="" style={{ position: "fixed", right: 280, bottom: 0 }} />
    </AppShell>
  );
}

export { PageHeader };
