import type { ReactNode } from "react";
import decorAuth from "../assets/decor/auth.svg";

/* Figma: 1.x auth screens — Blue Mobile UI kit adapted to web (white page, corner capsule clusters). */
export function AuthLayout({ children }: { children: ReactNode }) {
  return (
    <div className="auth">
      <img className="decor" src={decorAuth} width={1440} height={1024} alt="" />
      <div className="auth__brand">
        <span className="logo">D</span>
        <span className="t-h3">DataGuard</span>
      </div>
      <main className="auth__col">{children}</main>
      <div className="auth__footer t-small c-3">Bản demo nội bộ · dữ liệu tổng hợp</div>
    </div>
  );
}
