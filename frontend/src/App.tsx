import { useEffect } from "react";
import { SessionProvider, useSession } from "./app/session";
import { match, navigate, useLocation } from "./app/router";
import { ActivatePage, LoginPage } from "./pages/auth";
import { ImportDetailPage, ImportHistoryPage, UploadPage } from "./pages/imports";
import { DashboardPage, NewRunPage, RunDetailPage, RunsListPage } from "./pages/runs";
import { CasesLookupPage, CasesPage, EvidencePage } from "./pages/cases";
import { AuditPage, ReportLookupPage, ReportPage, RuleValidatePage } from "./pages/reports";
import { ErrorPage } from "./pages/shared";

const PUBLIC = ["/login", "/activate"];

function Routes() {
  const { user, can } = useSession();
  const { route, path, query } = useLocation();

  // 401 / no session → login, keeping where the user wanted to go.
  useEffect(() => {
    if (!user && !PUBLIC.includes(path)) {
      navigate(`/login?next=${encodeURIComponent(route)}`, true);
    }
  }, [user, path, route]);

  if (!user) {
    if (path === "/activate") return <ActivatePage />;
    return <LoginPage next={query.get("next") ?? "/"} />;
  }

  const forbidden = <ErrorPage code="403" title="Bạn không có quyền xem trang này" description={`Thao tác cần vai trò khác, hoặc dữ liệu thuộc chi nhánh ngoài phạm vi của tài khoản ${user.username}.`} />;
  let m: Record<string, string> | null;

  if (path === "/" || path === "/login" || path === "/activate") return <DashboardPage />;
  if (path === "/runs/new") return can("requester") ? <NewRunPage /> : forbidden;
  if (path === "/runs") return <RunsListPage inbox={false} />;
  if (path === "/inbox") return can("approver") ? <RunsListPage inbox /> : forbidden;
  if ((m = match("/runs/:id", path))) return <RunDetailPage runId={m.id} />;
  if ((m = match("/runs/:id/cases", path))) return <CasesPage runId={m.id} />;
  if ((m = match("/runs/:id/evidence/:eid", path))) return <EvidencePage runId={m.id} evidenceId={m.eid} />;
  if ((m = match("/runs/:id/report", path))) return <ReportPage runId={m.id} />;
  if ((m = match("/runs/:id/audit", path))) return <AuditPage runId={m.id} />;
  if (path === "/imports/new") return can("requester") || can("admin") ? <UploadPage /> : forbidden;
  if (path === "/imports") return <ImportHistoryPage mappingView={query.get("view") === "mapping"} />;
  if ((m = match("/imports/:id", path))) return <ImportDetailPage importId={m.id} justUploaded={query.get("uploaded") === "1"} />;
  if (path === "/cases") return <CasesLookupPage />;
  if (path === "/reports") return <ReportLookupPage audit={false} />;
  if (path === "/audit") return <ReportLookupPage audit />;
  if (path === "/rules/validate") return can("admin") ? <RuleValidatePage /> : forbidden;
  return <ErrorPage code="404" title="Không tìm thấy trang" description="Đường dẫn sai, hoặc mục này không thuộc phạm vi của bạn." />;
}

export function App() {
  return (
    <SessionProvider>
      <Routes />
    </SessionProvider>
  );
}
