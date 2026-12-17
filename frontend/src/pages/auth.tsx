import { useState, type FormEvent } from "react";
import { AuthLayout } from "../layout/AuthLayout";
import { Alert, ApiGapTag } from "../components/ui";
import { useSession } from "../app/session";
import { describeError } from "../app/format";
import { Link, navigate } from "../app/router";

function PasswordInput({ value, onChange, placeholder, id }: { value: string; onChange: (v: string) => void; placeholder: string; id: string }) {
  const [show, setShow] = useState(false);
  return (
    <div className="pw">
      <input
        id={id}
        className="input input--lg"
        type={show ? "text" : "password"}
        placeholder={placeholder}
        aria-label={placeholder}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        autoComplete="current-password"
      />
      <button type="button" className="link-btn" onClick={() => setShow((s) => !s)}>
        {show ? "Ẩn" : "Hiện"}
      </button>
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
        <input
          className="input input--lg"
          placeholder="Tên đăng nhập"
          aria-label="Tên đăng nhập"
          autoComplete="username"
          value={username}
          onChange={(e) => setUsername(e.target.value)}
        />
        <PasswordInput id="password" placeholder="Mật khẩu" value={password} onChange={setPassword} />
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

/* Figma 1.7 / 1.8 / 1.9 — invite activation. Backend has no endpoint yet, so submit stays disabled. */
export function ActivatePage() {
  const [code, setCode] = useState("");
  const [username, setUsername] = useState("");
  const [pw, setPw] = useState("");
  const [pw2, setPw2] = useState("");
  const mismatch = pw2.length > 0 && pw !== pw2;
  const tooShort = pw.length > 0 && pw.length < 10;

  return (
    <AuthLayout>
      <div className="row gap-12 wrap">
        <h1 className="t-display">Chào mừng!</h1>
        <ApiGapTag />
      </div>
      <p className="auth__lead">Kích hoạt tài khoản bằng mã mời quản trị viên gửi cho bạn.</p>
      <form className="auth__fields" onSubmit={(e) => e.preventDefault()}>
        <Alert type="info" title="Chưa thể kích hoạt trên bản này">
          Backend chưa có API kích hoạt tài khoản. Liên hệ quản trị viên để được cấp tài khoản.
        </Alert>
        <input className="input input--lg" placeholder="Mã mời" aria-label="Mã mời" value={code} onChange={(e) => setCode(e.target.value)} />
        <input className="input input--lg" placeholder="Tên đăng nhập" aria-label="Tên đăng nhập" value={username} onChange={(e) => setUsername(e.target.value)} />
        <PasswordInput id="pw-new" placeholder="Mật khẩu mới" value={pw} onChange={setPw} />
        <input
          className="input input--lg"
          type="password"
          placeholder="Nhập lại mật khẩu"
          aria-label="Nhập lại mật khẩu"
          aria-invalid={mismatch}
          value={pw2}
          onChange={(e) => setPw2(e.target.value)}
        />
        <p className="t-small c-3">
          {mismatch
            ? "Hai mật khẩu chưa khớp."
            : tooShort
              ? "Mật khẩu tối thiểu 10 ký tự."
              : "Vai trò và chi nhánh do quản trị viên gán, bạn không tự chọn. Mật khẩu tối thiểu 10 ký tự."}
        </p>
        <button type="submit" className="btn btn--lg btn--block" disabled title="Cần API kích hoạt tài khoản">
          Kích hoạt tài khoản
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
