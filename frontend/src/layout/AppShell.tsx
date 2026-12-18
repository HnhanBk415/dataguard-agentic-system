import { useRef, useState, type ReactNode } from "react";
import decorSidebar from "../assets/decor/sidebar.svg";
import decorPanel from "../assets/decor/panel.svg";
import { Icon, type IconName } from "../components/Icon";
import { Button, Tag } from "../components/ui";
import { Link } from "../app/router";
import { useSession, type ShellRole } from "../app/session";

export type MenuKey =
  | "dashboard"
  | "new-run"
  | "runs"
  | "inbox"
  | "upload"
  | "imports"
  | "mapping"
  | "cases"
  | "reports"
  | "audit"
  | "rules";

interface MenuItem {
  key: MenuKey;
  label: string;
  icon: IconName;
  to: string;
}

const ITEMS: Record<MenuKey, MenuItem> = {
  dashboard: { key: "dashboard", label: "Tổng quan", icon: "home", to: "/" },
  "new-run": { key: "new-run", label: "Tạo run", icon: "play", to: "/runs/new" },
  runs: { key: "runs", label: "Runs của tôi", icon: "list", to: "/runs" },
  inbox: { key: "inbox", label: "Hộp duyệt", icon: "shield-check", to: "/inbox" },
  upload: { key: "upload", label: "Nạp dữ liệu", icon: "upload", to: "/imports/new" },
  imports: { key: "imports", label: "Lịch sử nạp", icon: "database", to: "/imports" },
  mapping: { key: "mapping", label: "Xác nhận mapping", icon: "link", to: "/imports?view=mapping" },
  cases: { key: "cases", label: "Case cần xem", icon: "inbox", to: "/cases" },
  reports: { key: "reports", label: "Báo cáo", icon: "file-text", to: "/reports" },
  audit: { key: "audit", label: "Nhật ký kiểm toán", icon: "clock", to: "/audit" },
  rules: { key: "rules", label: "Kiểm tra rule", icon: "book", to: "/rules/validate" },
};

/* Menus per role, as in Figma shell templates (Requester / Approver / Admin). */
const MENUS: Record<ShellRole, [string, MenuKey[]][]> = {
  requester: [
    ["Làm việc", ["dashboard", "new-run", "runs"]],
    ["Dữ liệu", ["upload", "imports", "cases"]],
    ["Báo cáo", ["reports", "audit"]],
  ],
  approver: [
    ["Làm việc", ["dashboard", "inbox", "runs"]],
    ["Báo cáo", ["reports", "audit"]],
  ],
  admin: [
    ["Làm việc", ["dashboard", "new-run", "runs", "inbox"]],
    ["Dữ liệu", ["upload", "imports", "mapping", "cases"]],
    ["Kiểm soát", ["reports", "audit", "rules"]],
  ],
};

export function AppShell({
  crumbs,
  active,
  panel,
  wide,
  children,
}: {
  /** The first crumb links back to its list when a target is given. */
  crumbs: [string | { label: string; to: string }, string];
  active?: MenuKey;
  panel?: ReactNode;
  /** Figma 1.4 / 1.5: no right panel. */
  wide?: boolean;
  children: ReactNode;
}) {
  const { user, shellRole, logout } = useSession();
  const [menuOpen, setMenuOpen] = useState(false);
  const menuButton = useRef<HTMLButtonElement>(null);
  const menus = MENUS[shellRole].map(([group, keys]) => [
    group,
    keys.map((k) => (k === "runs" && shellRole !== "requester" ? { ...ITEMS.runs, label: "Runs" } : ITEMS[k])),
  ]) as [string, MenuItem[]][];
  const branches = user?.branch_ids.length ? `Chi nhánh ${user.branch_ids.join(" · ")}` : "Không có chi nhánh";

  return (
    <div className="shell">
      <aside className="sidebar" aria-label="Điều hướng" onKeyDown={(event) => {
        if (menuOpen && event.key === "Escape") {
          setMenuOpen(false);
          menuButton.current?.focus();
        }
      }}>
        <img className="decor" src={decorSidebar} width={212} height={220} alt="" />
        <div className="brand">
          <span className="logo">D</span>
          <span className="t-h3">DataGuard</span>
          <button
            ref={menuButton}
            type="button"
            className="btn btn--text nav-toggle"
            aria-label="Menu điều hướng"
            aria-expanded={menuOpen}
            aria-controls="workspace-nav"
            onClick={() => setMenuOpen(!menuOpen)}
          >
            <Icon name={menuOpen ? "x" : "list"} />
            Menu
          </button>
        </div>
        <nav id="workspace-nav" className={`stack gap-4${menuOpen ? " is-open" : ""}`}>
          {menus.map(([group, items]) => (
            <div key={group} className="stack gap-4">
              <div className="menu-group">{group}</div>
              {items.map((it) => (
                <Link key={it.key} to={it.to} className="menu-item" onClick={() => setMenuOpen(false)} aria-current={active === it.key ? "page" : undefined}>
                  <Icon name={it.icon} />
                  {it.label}
                </Link>
              ))}
            </div>
          ))}
        </nav>
      </aside>

      <div className="main">
        <header className="topbar">
          {typeof crumbs[0] === "string" ? (
            <span className="c-3">{crumbs[0]}</span>
          ) : (
            <Link to={crumbs[0].to} className="crumb c-3">
              {crumbs[0].label}
            </Link>
          )}
          <span className="crumb-sep">/</span>
          <span>{crumbs[1]}</span>
          <span className="grow" />
          <div className="user-chip">
            <span>{user?.username}</span>
            <Tag color="blue">{branches}</Tag>
          </div>
          <Button variant="text" icon="log-out" onClick={logout} aria-label="Đăng xuất" title="Đăng xuất" />
        </header>
        <main className="content">{children}</main>
      </div>

      {!wide && (
        <aside className="rpanel" aria-label="Hoạt động">
          <img className="decor" src={decorPanel} width={280} height={260} alt="" />
          {panel}
        </aside>
      )}
    </div>
  );
}
