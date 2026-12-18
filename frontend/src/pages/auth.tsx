import { useId, useState, type FormEvent, type InputHTMLAttributes } from "react";
import { AuthLayout } from "../layout/AuthLayout";
import { Alert, ApiGapTag, ResultIcon } from "../components/ui";
import { api } from "../app/api";
import { useSession } from "../app/session";
import { describeError, isNotImplemented } from "../app/format";
import { Link, navigate } from "../app/router";
import type { AcceptInvitationResponse } from "../api/planned";
import type { Role } from "../api/types";

function FloatField({ label, value, onChange, secret, ...rest }: { label: string; value: string; onChange: (v: string) => void; secret?: boolean } & Omit<InputHTMLAttributes<HTMLInputElement>, "value" | "onChange">) {
  const id = useId();
  const [show, setShow] = useState(false);
  return (
    <div className={`float ${secret ? "float--action" : ""}`}>
      <input id={id} placeholder=" " value={value} onChange={(e) => onChange(e.target.value)} {...rest} type={secret && !show ? "password" : "text"} />
      <label htmlFor={id} className="float__label">
        {label}
      </label>
      {secret && (
        <button type="button" className="link-btn" onClick={() => setShow((s) => !s)}>
          {show ? "Ẩn" : "Hiện"}
        </button>
      )}
    </div>
  );
}

/* Figma 1.1 / 1.2 / 1.3 / 1.6 — real POST /session. */
export function LoginPage({ next }: { next: string }) {
  const { login, expired } = useSession();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [forgot, setForgot] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await login(username.trim(), password);
      navigate(next || "/", true);
    } catch (err) {
      const info = describeError(err);
      // One generic message for bad credentials: never reveal which field is wrong.
      setError(info.status === 401 || info.status === 422 ? "Sai tên đăng nhập hoặc mật khẩu" : info.title);
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthLayout>
      <h1 className="t-display">{expired ? "Đăng nhập lại" : "Chào mừng trở lại!"}</h1>
      <p className="auth__lead">Đăng nhập để tiếp tục đối soát.</p>
      <form className="auth__fields" onSubmit={submit} noValidate>
        {error && <Alert type="error" title={error} />}
        {expired && !error && (
          <Alert type="info" title="Phiên đăng nhập đã hết hạn">
            Đăng nhập lại để tiếp tục. Thao tác chưa gửi ở màn trước không được giữ.
          </Alert>
        )}
        <FloatField label="Tên đăng nhập" autoComplete="username" value={username} onChange={setUsername} />
        <FloatField label="Mật khẩu" secret autoComplete="current-password" value={password} onChange={setPassword} />
        <div className="row" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="link-btn" onClick={() => setForgot((f) => !f)}>
            Quên mật khẩu?
          </button>
        </div>
        {forgot && <Alert type="info" title="Liên hệ quản trị viên để đặt lại mật khẩu." />}
        <button type="submit" className="btn btn--lg btn--block" disabled={busy || !username || !password} style={{ marginTop: 16 }}>
          {busy ? "Đang đăng nhập…" : "Đăng nhập"}
        </button>
      </form>
      <div className="auth__switch">
        <span>Chưa có tài khoản?</span>
        <Link to="/activate" className="t-semibold">
          Kích hoạt bằng mã mời
        </Link>
      </div>
      <div className="demo-accounts t-small c-3">
        Tài khoản demo:
        <code>accountant_a</code>
        <code>manager_a</code>
        <code>admin</code>
      </div>
    </AuthLayout>
  );
}

const ROLE_LABEL: Record<Role, string> = { requester: "Người gửi yêu cầu", approver: "Người duyệt", admin: "Quản trị viên", auditor: "Kiểm toán" };
const MIN_PASSWORD = 10;

/* Figma 1.7 / 1.8 / 1.9 — POST /auth/invitations/{code}/accept. Role and branches come from the invitation. */
export function ActivatePage() {
  const [code, setCode] = useState("");
  const [username, setUsername] = useState("");
  const [pw, setPw] = useState("");
  const [pw2, setPw2] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [account, setAccount] = useState<AcceptInvitationResponse | null>(null);
  const mismatch = pw2.length > 0 && pw !== pw2;
  const tooShort = pw.length > 0 && pw.length < MIN_PASSWORD;
  const ready = code.trim() && username.trim() && pw.length >= MIN_PASSWORD && pw === pw2;
  const unavailable = isNotImplemented(error);
  const info = error === null ? null : describeError(error);
  const badCode = info?.status === 410 || info?.status === 404;

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!ready || busy) return;
    setBusy(true);
    setError(null);
    try {
      setAccount(await api.acceptInvitation(code.trim(), { username: username.trim(), password: pw }));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  if (account) {
    return (
      <AuthLayout>
        <ResultIcon type="success" />
        <h1 className="t-display" style={{ marginTop: 24, fontSize: 44 }}>
          Tài khoản đã sẵn sàng
        </h1>
        <p className="auth__lead">Bạn có thể đăng nhập bằng tên và mật khẩu vừa đặt.</p>
        <div className="account">
          <div>
            <span className="c-3">Tên đăng nhập</span>
            <span className="t-mono">{account.username}</span>
          </div>
          <div>
            <span className="c-3">Vai trò</span>
            <span className="t-h3">{account.roles.map((r) => ROLE_LABEL[r]).join(", ")}</span>
          </div>
          <div>
            <span className="c-3">Chi nhánh</span>
            <span className="t-h3">{account.branch_ids.join(" · ")}</span>
          </div>
        </div>
        <button type="button" className="btn btn--lg btn--block" style={{ marginTop: 32 }} onClick={() => navigate("/login")}>
          Đăng nhập
        </button>
      </AuthLayout>
    );
  }

  return (
    <AuthLayout>
      <div className="row gap-12 wrap">
        <h1 className="t-display">Chào mừng!</h1>
        {unavailable && <ApiGapTag />}
      </div>
      <p className="auth__lead">Kích hoạt tài khoản bằng mã mời quản trị viên gửi cho bạn.</p>
      <form className="auth__fields" onSubmit={submit} noValidate>
        {unavailable ? (
          <Alert type="info" title="Chưa thể kích hoạt trên bản này">
            Backend chưa mở API kích hoạt tài khoản. Liên hệ quản trị viên để được cấp tài khoản.
          </Alert>
        ) : (
          info && (
            <Alert type="error" title={badCode ? "Mã mời đã hết hạn hoặc đã được dùng" : info.title}>
              {badCode ? "Liên hệ quản trị viên để nhận mã mới." : info.detail}
            </Alert>
          )
        )}
        <FloatField
          label="Mã mời"
          autoComplete="off"
          value={code}
          aria-invalid={badCode}
          onChange={(v) => {
            setCode(v);
            setError(null);
          }}
        />
        <FloatField label="Tên đăng nhập" autoComplete="username" value={username} onChange={setUsername} />
        <FloatField label="Mật khẩu mới" secret autoComplete="new-password" value={pw} aria-invalid={tooShort} onChange={setPw} />
        <FloatField label="Nhập lại mật khẩu" secret autoComplete="new-password" value={pw2} aria-invalid={mismatch} onChange={setPw2} />
        <p className="t-small c-3">
          {mismatch
            ? "Hai mật khẩu chưa khớp."
            : tooShort
              ? "Mật khẩu tối thiểu 10 ký tự."
              : "Vai trò và chi nhánh do quản trị viên gán, bạn không tự chọn. Mật khẩu tối thiểu 10 ký tự."}
        </p>
        <button type="submit" className="btn btn--lg btn--block" disabled={!ready || busy} style={{ marginTop: 12 }}>
          {busy ? "Đang kích hoạt…" : "Kích hoạt tài khoản"}
        </button>
      </form>
      <div className="auth__switch">
        <span>Đã có tài khoản?</span>
        <Link to="/login" className="t-semibold">
          Đăng nhập
        </Link>
      </div>
    </AuthLayout>
  );
}
