import { useEffect, useState } from "react";
import { apiClient, DataGuardApiError } from "./api/client";
import type { HealthResponse } from "./api/types";

const WORKSPACE_SECTIONS = [
  { id: "data-sources", label: "Data Sources", sprint: "BE-01C" },
  { id: "agent-workspace", label: "Agent Workspace", sprint: "BE-05F" },
  { id: "simulation-approval", label: "Simulation & Approval", sprint: "BE-05F / BE-09F" },
  { id: "report-audit", label: "Report & Audit", sprint: "BE-05F / BE-09F" },
] as const;

export function App() {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState<boolean>(true);

  useEffect(() => {
    let active = true;
    apiClient
      .getHealth()
      .then((res) => {
        if (active) {
          setHealth(res);
          setError(null);
        }
      })
      .catch((err: unknown) => {
        if (!active) return;
        if (err instanceof DataGuardApiError) {
          setError(`${err.code} (${err.status}): ${err.message}`);
        } else {
          setError("Backend chưa chạy hoặc không kết nối được tới /api/v1/health.");
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  return (
    <div style={{ display: "flex", minHeight: "100vh", fontFamily: "system-ui, sans-serif" }}>
      <aside
        style={{
          width: 240,
          background: "#0f172a",
          color: "#e2e8f0",
          padding: 20,
          display: "flex",
          flexDirection: "column",
          gap: 12,
        }}
      >
        <div>
          <strong style={{ fontSize: 18 }}>DataGuard AI</strong>
          <div style={{ fontSize: 12, color: "#94a3b8", marginTop: 4 }}>
            BE-01A Foundation Shell
          </div>
        </div>
        <nav style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 12 }}>
          {WORKSPACE_SECTIONS.map((sec) => (
            <div
              key={sec.id}
              style={{
                padding: "8px 10px",
                borderRadius: 6,
                background: "#1e293b",
                fontSize: 13,
              }}
            >
              <div>{sec.label}</div>
              <div style={{ fontSize: 11, color: "#94a3b8" }}>Planned: {sec.sprint}</div>
            </div>
          ))}
        </nav>
      </aside>

      <main style={{ flex: 1, padding: 28, background: "#f8fafc", color: "#0f172a" }}>
        <h1 style={{ marginTop: 0, fontSize: 22 }}>
          Foundation Checkpoint — Backend API Readiness
        </h1>
        <p style={{ color: "#475569", maxWidth: 720 }}>
          Shell UI này kết nối thật tới <code>GET /api/v1/health</code> và sử dụng typed client khớp{" "}
          <code>docs/openapi.json</code>. Các màn hình nghiệp vụ đầy đủ sẽ được triển khai ở{" "}
          <code>BE-01C</code> → <code>BE-13F</code>.
        </p>

        {loading && <p>Đang kiểm tra trạng thái backend...</p>}
        {error && (
          <div
            style={{
              padding: 12,
              background: "#fef2f2",
              border: "1px solid #fecaca",
              borderRadius: 6,
              color: "#991b1b",
              maxWidth: 720,
            }}
          >
            {error}
          </div>
        )}
        {health && (
          <section style={{ marginTop: 16 }}>
            <div style={{ display: "flex", gap: 16, flexWrap: "wrap", marginBottom: 16 }}>
              <span>
                Status: <strong>{health.status}</strong>
              </span>
              <span>
                DB reachable: <strong>{String(health.db_reachable)}</strong>
              </span>
              <span>
                Schema: <strong>{health.schema_version}</strong>
              </span>
            </div>
            <table
              style={{
                borderCollapse: "collapse",
                width: "100%",
                maxWidth: 860,
                background: "#ffffff",
                border: "1px solid #e2e8f0",
                fontSize: 13,
              }}
            >
              <thead>
                <tr style={{ background: "#f1f5f9", textAlign: "left" }}>
                  <th style={{ padding: 8, borderBottom: "1px solid #e2e8f0" }}>Endpoint</th>
                  <th style={{ padding: 8, borderBottom: "1px solid #e2e8f0" }}>Owner</th>
                  <th style={{ padding: 8, borderBottom: "1px solid #e2e8f0" }}>Planned</th>
                  <th style={{ padding: 8, borderBottom: "1px solid #e2e8f0" }}>Status</th>
                </tr>
              </thead>
              <tbody>
                {health.endpoints.map((ep) => (
                  <tr key={ep.path}>
                    <td style={{ padding: 8, borderBottom: "1px solid #f1f5f9" }}>
                      <code>{ep.path}</code>
                    </td>
                    <td style={{ padding: 8, borderBottom: "1px solid #f1f5f9" }}>{ep.owner}</td>
                    <td style={{ padding: 8, borderBottom: "1px solid #f1f5f9" }}>
                      {ep.planned_sprint}
                    </td>
                    <td style={{ padding: 8, borderBottom: "1px solid #f1f5f9" }}>{ep.status}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
        )}
      </main>
    </div>
  );
}
