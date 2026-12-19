import { useCallback, useEffect, useRef, useState, type DragEvent, type KeyboardEvent } from "react";
import { AppShell } from "../layout/AppShell";
import { Alert, ApiGapTag, Button, Card, Descriptions, ErrorAlert, Field, Input, Loading, PageHeader, PanelSection, Select, Tag } from "../components/ui";
import { Icon } from "../components/Icon";
import { api } from "../app/api";
import { dataErrorText } from "../app/dataErrors";
import { saveDraft } from "../app/draft";
import { describeError, formatDate, formatRelative, isNotImplemented, newIdempotencyKey } from "../app/format";
import { Link, navigate } from "../app/router";
import { useApi } from "../app/useApi";
import { useSession } from "../app/session";
import { DataGuardApiError } from "../api/client";
import type { FileSummary, IntakeAttachment, IntakeMessage, IntakeSession } from "../api/planned";
import type { ImportSourceType } from "../api/types";
import { ActivityPanel, NextSteps } from "./shared";

const SOURCE_BY_EXT: Record<string, ImportSourceType> = { csv: "csv", xlsx: "xlsx", sqlite: "sqlite", sqlite3: "sqlite", db: "sqlite" };
const sourceTypeOf = (name: string): ImportSourceType | undefined => SOURCE_BY_EXT[name.split(".").pop()?.toLowerCase() ?? ""];

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} byte`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function FileChip({ name, detail, rejected, onRemove }: { name: string; detail: string; rejected?: boolean; onRemove?: () => void }) {
  return (
    <span className={`file-chip ${rejected ? "file-chip--rejected" : ""}`}>
      <Icon name={rejected ? "x" : "file-text"} />
      <span className="t-mono">{name}</span>
      <span className="c-3">{detail}</span>
      {onRemove && (
        <button type="button" aria-label={`Bỏ tệp ${name}`} onClick={onRemove}>
          <Icon name="x" size={12} />
        </button>
      )}
    </span>
  );
}

function FileFacts({ file }: { file: FileSummary }) {
  const branch = file.branch_ids.join(", ") || "—";
  return (
    <div className="chat__facts">
      <Descriptions
        items={[
          ["Tệp", file.filename],
          ["Sheet", file.sheet ?? "—"],
          ["Dòng tên cột", file.header_row ? String(file.header_row) : "—"],
          ["Số dòng", file.row_count.toLocaleString("vi-VN")],
        ]}
      />
      <Descriptions
        items={[
          ["Chi nhánh", file.branch_column ? `${branch} · từ cột ${file.branch_column}` : branch],
          ["Nguồn", file.source_name ?? "Chưa rõ"],
          ["Kỳ dữ liệu", file.period_start && file.period_end ? `${formatDate(file.period_start)} – ${formatDate(file.period_end)}` : "Chưa rõ"],
        ]}
      />
    </div>
  );
}

/** Import errors in the words of UC-03; the generic 409 text talks about stale data, not duplicate files. */
function describeImportError(err: unknown): { title: string; detail?: string } {
  if (!(err instanceof DataGuardApiError)) return describeError(err);
  const message = dataErrorText(err.message).replace(/\.$/, "");
  switch (err.status) {
    case 403:
      return { title: "Tệp có chi nhánh ngoài quyền của bạn", detail: `${message}. Tệp không được lưu.` };
    case 409:
      return { title: "Tệp này đã được nạp trước đó", detail: `${message}. Hệ thống không lưu lại; xem ở Lịch sử nạp.` };
    case 422: {
      const columns = err.details?.columns;
      return { title: "Tệp sai cột hoặc sai kiểu dữ liệu", detail: Array.isArray(columns) ? `${message}. Cột lỗi: ${columns.join(", ")}.` : `${message}.` };
    }
    default:
      return describeError(err);
  }
}

function UserTurn({ text, attachments }: { text: string; attachments: IntakeAttachment[] }) {
  return (
    <div className="chat__turn chat__turn--user">
      {attachments.map((a) => (
        <FileChip
          key={a.filename}
          name={a.filename}
          rejected={Boolean(a.rejected_reason)}
          detail={a.rejected_reason ?? [a.size_bytes ? formatSize(a.size_bytes) : "", a.sheet_count ? `${a.sheet_count} sheet` : ""].filter(Boolean).join(" · ")}
        />
      ))}
      {text && <div className="chat__bubble">{text}</div>}
    </div>
  );
}

/**
 * Figma component ChatMessage. All text is rendered as plain text.
 * Suggested answers are shortcuts for the newest question only; older ones just show what was picked.
 */
function AgentTurn({ message, split, canSuggest, onSuggest, onSession }: { message: IntakeMessage; split: IntakeSession | null; canSuggest: boolean; onSuggest: (optionId: string, label: string) => void; onSession: (next: IntakeSession) => void }) {
  const q = message.question;
  const options = q?.options.filter((o) => canSuggest || o.option_id === q.selected_option_id) ?? [];
  const text = [message.text, q?.text].filter(Boolean).join("\n");
  return (
    <div className="chat__turn">
      <div className="chat__agent">
        <span className="chat__avatar">AI</span>
        <span>{text}</span>
      </div>
      {(message.files?.length || options.length > 0 || split) && (
        <div className="chat__content">
          {(message.files ?? []).map((f) => (
            <FileFacts key={f.filename} file={f} />
          ))}
          {options.length > 0 && (
            <div className="row gap-8 wrap">
              {options.map((o) => (
                <button key={o.option_id} type="button" className="choice" aria-pressed={q?.selected_option_id === o.option_id} disabled={!canSuggest} onClick={() => onSuggest(o.option_id, o.label)}>
                  {q?.selected_option_id === o.option_id && <Icon name="check" />}
                  {o.label}
                </button>
              ))}
            </div>
          )}
          {split && <SplitCards session={split} onSession={onSession} />}
        </div>
      )}
    </div>
  );
}

/** The sheet and header row were recognized automatically; the sender can correct both before submitting. */
function FileSource({ sessionId, file, onSession }: { sessionId: string; file: FileSummary; onSession: (next: IntakeSession) => void }) {
  const [row, setRow] = useState(String(file.header_row ?? 1));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  useEffect(() => setRow(String(file.header_row ?? 1)), [file.header_row, file.sheet]);
  async function change(next: { sheet?: string; header_row?: number }) {
    setBusy(true);
    setError(null);
    try {
      onSession(await api.updateIntakeFile(sessionId, file.file_id!, next));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }
  const info = error === null ? null : describeImportError(error);
  const wanted = Number(row);
  return (
    <>
      <div className="grid-2">
        {(file.sheets?.length ?? 0) > 1 && (
          <Field label="Sheet">
            {(id) => (
              <Select id={id} aria-label={`Sheet của ${file.filename}`} value={file.sheet ?? ""} disabled={busy} onChange={(e) => void change({ sheet: e.target.value })}>
                {file.sheets!.map((s) => (
                  <option key={s}>{s}</option>
                ))}
              </Select>
            )}
          </Field>
        )}
        <Field label="Dòng tên cột">
          {(id) => (
            <span className="row gap-8">
              <Input id={id} aria-label={`Dòng tên cột của ${file.filename}`} type="number" min={1} max={1000} value={row} disabled={busy} onChange={(e) => setRow(e.target.value)} />
              {wanted !== file.header_row && Number.isInteger(wanted) && wanted > 0 && (
                <Button disabled={busy} onClick={() => void change({ header_row: wanted })}>
                  Đổi
                </Button>
              )}
            </span>
          )}
        </Field>
      </div>
      {info && (
        <Alert type="error" title={info.title}>
          {info.detail} Vẫn dùng lựa chọn cũ.
        </Alert>
      )}
    </>
  );
}

function SplitCards({ session, onSession }: { session: IntakeSession; onSession: (next: IntakeSession) => void }) {
  const { user } = useSession();
  const imported = session.data_status === "imported";
  const draft = session.draft;
  function openNewRun() {
    if (!user || !draft) return;
    saveDraft({ username: user.username, query: draft.query, sessionId: session.session_id, importIds: session.import_ids ?? [] });
    navigate("/runs/new");
  }
  return (
    <div className="chat__split">
      <section className="chat__part">
        <div className="row gap-8">
          <Icon name="database" />
          <h3 className="t-h3 grow">Dữ liệu</h3>
          <Tag color={imported ? "success" : "warning"}>{imported ? "Đã nạp" : "Chờ nạp"}</Tag>
        </div>
        {session.files.map((f) => (
          <div key={f.file_id ?? f.filename}>
            <p>
              {f.filename} · {f.row_count.toLocaleString("vi-VN")} dòng
            </p>
            {!imported && f.file_id && f.source_type !== "sqlite" && <FileSource sessionId={session.session_id} file={f} onSession={onSession} />}
          </div>
        ))}
        <p className="t-small c-3">Nạp tệp, admin xác nhận mapping, rồi đối soát với các nguồn đã nạp.</p>
      </section>
      {draft && (
        <section className="chat__part">
          <div className="row gap-8">
            <Icon name="bot" />
            <h3 className="t-h3 grow">Yêu cầu cho agent</h3>
            <Tag color={draft.status === "waiting_for_data" ? "gray" : "success"}>{draft.status === "waiting_for_data" ? "Chờ dữ liệu" : draft.status === "ready" ? "Sẵn sàng" : "Đã tạo run"}</Tag>
          </div>
          <p>{draft.query}</p>
          {draft.status === "ready" ? (
            <div>
              <Button onClick={openNewRun}>Sang Tạo run</Button>
            </div>
          ) : (
            <p className="t-small c-3">Agent chỉ lập kế hoạch khi dữ liệu đã đối soát xong.</p>
          )}
        </section>
      )}
    </div>
  );
}

interface Outgoing {
  text: string;
  files: File[];
  optionId?: string;
}
const samePayload = (a: Outgoing, b: Outgoing) => a.text === b.text && a.optionId === b.optionId && a.files.length === b.files.length && a.files.every((f, i) => f === b.files[i]);
const sessionRoute = (id: string) => `/imports/new?session=${encodeURIComponent(id)}`;

/**
 * Figma 2.1 / UC-03 — a free, multi-turn chat with a read-only agent (/intake/sessions/*). The sender may write
 * anything, attach files on any turn and keep correcting the request after the agent has summed it up. The session
 * id lives in the URL, so a conversation can be reopened.
 *
 * While the backend has no intake API the same screen still imports through POST /imports: there is no agent
 * reply, files are sent one by one, and the typed request is only carried over to "Tạo run".
 */
export function UploadPage({ sessionId }: { sessionId: string | null }) {
  const { user } = useSession();
  const [mode, setMode] = useState<"starting" | "chat" | "direct">("starting");
  const [session, setSession] = useState<IntakeSession | null>(null);
  const [startError, setStartError] = useState<unknown>(null);
  const [attempt, setAttempt] = useState(0);
  const [text, setText] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [tables, setTables] = useState<Record<string, string>>({});
  const [over, setOver] = useState(false);
  const [pending, setPending] = useState<Outgoing | null>(null);
  const [submitting, setSubmitting] = useState(false);
  /** Enter pressed while the conversation was still opening: send as soon as it is ready. */
  const [queued, setQueued] = useState(false);
  const [sendError, setSendError] = useState<unknown>(null);
  const [submitError, setSubmitError] = useState<unknown>(null);
  const [skipped, setSkipped] = useState<string[]>([]);
  const [results, setResults] = useState<{ name: string; importId?: string; message?: string }[]>([]);
  const history = useApi(() => api.listIntakeSessions(), []);
  const inputRef = useRef<HTMLInputElement>(null);
  const threadRef = useRef<HTMLDivElement>(null);
  const composerRef = useRef<HTMLTextAreaElement>(null);
  /** The conversation on screen; a reply that arrives after the user moved elsewhere is ignored. */
  const shownId = useRef<string | null>(null);
  const unsent = useRef<{ message: Outgoing; id: string } | null>(null);

  const show = useCallback((next: IntakeSession | null) => {
    shownId.current = next?.session_id ?? null;
    setSession(next);
  }, []);
  const clearComposer = useCallback(() => {
    setText("");
    setFiles([]);
    setTables({});
    setResults([]);
    setSkipped([]);
    setSendError(null);
    setSubmitError(null);
    setPending(null);
    setQueued(false);
  }, []);

  // Follow the URL: open that conversation, or an empty one when there is no id.
  const historyKnown = history.data !== null || history.error !== null;
  const noHistoryApi = isNotImplemented(history.error);
  useEffect(() => {
    if (!historyKnown || (sessionId && sessionId === shownId.current)) return;
    let active = true;
    const leaving = shownId.current !== null;
    show(null);
    if (leaving) clearComposer();
    setStartError(null);
    const fail = (err: unknown) => {
      if (!active) return;
      if (isNotImplemented(err)) setMode("direct");
      else setStartError(err);
    };
    if (sessionId) {
      setMode("starting");
      api.getIntakeSession(sessionId).then((s) => {
        if (!active) return;
        show(s);
        setMode("chat");
      }, fail);
    } else if (noHistoryApi) {
      // Without the list endpoint, opening a session is the only way to learn whether the chat exists at all.
      api.createIntakeSession().then((s) => {
        if (!active) return;
        show(s);
        setMode("chat");
      }, fail);
    } else {
      // The session itself is created with the first message, so empty chats never fill the history.
      setMode("chat");
    }
    return () => {
      active = false;
    };
  }, [sessionId, historyKnown, noHistoryApi, attempt, show, clearComposer]);

  const messages = session?.messages ?? [];
  useEffect(() => {
    const el = threadRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages.length, pending, sendError]);

  const direct = mode === "direct";
  const busy = pending !== null || submitting;

  function attach(list: FileList | File[]) {
    const all = Array.from(list);
    setSkipped(all.filter((f) => !sourceTypeOf(f.name)).map((f) => f.name));
    const ok = all.filter((f) => sourceTypeOf(f.name));
    setFiles((prev) => [...prev.filter((p) => !ok.some((f) => f.name === p.name)), ...ok]);
  }

  function onDrop(e: DragEvent) {
    e.preventDefault();
    setOver(false);
    attach(e.dataTransfer.files);
  }

  async function send(raw: Outgoing) {
    const message = { ...raw, text: raw.text.trim() };
    if (mode !== "chat" || busy || (!message.text && message.files.length === 0)) return;
    const typed = !message.optionId;
    setPending(message);
    setSendError(null);
    setSubmitError(null);
    if (typed) {
      setText("");
      setFiles([]);
    }
    composerRef.current?.focus();
    const id = unsent.current && samePayload(unsent.current.message, message) ? unsent.current.id : newIdempotencyKey("msg");
    const startedOn = shownId.current;
    let current = session;
    try {
      if (!current) {
        current = await api.createIntakeSession();
        if (shownId.current !== startedOn) return;
        show(current);
      }
      await api.sendIntakeMessage(current.session_id, { ...message, clientMessageId: id });
      unsent.current = null;
      const next = await api.getIntakeSession(current.session_id);
      if (shownId.current !== current.session_id) return;
      setSession(next);
      setPending(null);
      navigate(sessionRoute(current.session_id), true);
      history.reload();
    } catch (err) {
      if (shownId.current !== (current?.session_id ?? startedOn)) return;
      unsent.current = { message, id };
      setPending(null);
      setSendError(err);
      // Give the words back without overwriting anything typed while waiting.
      if (typed) {
        setText((now) => [message.text, now].filter(Boolean).join("\n"));
        setFiles((now) => [...message.files.filter((f) => !now.some((n) => n.name === f.name)), ...now]);
      }
    }
  }

  function sendTyped() {
    if (mode === "starting") setQueued(startError === null);
    else void send({ text, files });
  }

  useEffect(() => {
    if (!queued || (mode === "starting" && startError === null)) return;
    setQueued(false);
    if (mode === "chat") void send({ text, files });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [queued, mode, startError]);

  function onKeyDown(e: KeyboardEvent) {
    if (e.key !== "Enter" || e.shiftKey || e.nativeEvent.isComposing || direct) return;
    e.preventDefault();
    sendTyped();
  }

  async function submitSession() {
    if (!session) return;
    const res = await api.submitIntake(session.session_id);
    if (user && session.draft) saveDraft({ username: user.username, query: session.draft.query, sessionId: session.session_id, importIds: res.import_ids });
    navigate(res.import_ids.length === 1 ? `/imports/${encodeURIComponent(res.import_ids[0])}?uploaded=1` : "/imports");
  }

  async function submitDirect() {
    const done = [...results.filter((r) => r.importId)];
    const failed: typeof results = [];
    for (const f of files.filter((x) => !done.some((r) => r.name === x.name))) {
      try {
        const res = await api.uploadImport(f, sourceTypeOf(f.name)!, tables[f.name]?.trim() || undefined);
        done.push({ name: f.name, importId: res.import_id });
      } catch (err) {
        const info = describeImportError(err);
        failed.push({ name: f.name, message: [info.title.replace(/\.$/, ""), info.detail].filter(Boolean).join(". ") });
      }
    }
    setResults([...done, ...failed]);
    const ids = done.map((r) => r.importId!);
    if (user && text.trim() && ids.length) saveDraft({ username: user.username, query: text.trim(), importIds: ids });
    if (failed.length === 0) navigate(ids.length === 1 ? `/imports/${encodeURIComponent(ids[0])}?uploaded=1` : "/imports");
  }

  async function submit() {
    if (busy) return;
    setSubmitting(true);
    setSubmitError(null);
    try {
      await (direct ? submitDirect() : submitSession());
    } catch (err) {
      setSubmitError(err);
    } finally {
      setSubmitting(false);
    }
  }

  function startOver() {
    clearComposer();
    show(null);
    if (sessionId) navigate("/imports/new");
    else setAttempt((n) => n + 1);
  }

  const canSubmit = direct ? files.length > 0 : session?.data_status === "ready_to_import";
  const needTable = direct ? files.filter((f) => sourceTypeOf(f.name) !== "csv") : [];
  const lastSplit = messages.reduce((found, m, i) => (m.shows_split ? i : found), -1);
  const submitInfo = submitError === null ? null : describeImportError(submitError);
  // Only a message with files can be refused for its data; the import wording names the actual cause.
  const sendInfo = sendError === null ? null : unsent.current?.message.files.length ? describeImportError(sendError) : describeError(sendError);
  const chats = history.data?.items ?? [];
  return (
    <AppShell
      crumbs={["Dữ liệu", "Nạp dữ liệu"]}
      active="upload"
      panel={
        <>
          <NextSteps
            title="Sau khi bấm Nạp"
            items={[
              ["1. Lưu bản gốc + SHA-256", "Tệp trùng báo 409"],
              ["2. Kiểm tra cấu trúc", "Sai cột hoặc kiểu báo 422"],
              ["3. Admin xác nhận mapping", "Sau đó mới tạo run được"],
              ["4. Đối soát dữ liệu", "Xong mới chuyển yêu cầu cho agent"],
            ]}
          />
          {chats.length > 0 && (
            <PanelSection title="Cuộc trò chuyện đã lưu">
              {chats.slice(0, 5).map((c) => (
                <Link key={c.session_id} to={sessionRoute(c.session_id)} className="history" aria-current={c.session_id === session?.session_id ? "page" : undefined}>
                  <span title={c.title}>{c.title}</span>
                  <span className="t-small c-3">{formatRelative(c.updated_at, ", ")}</span>
                </Link>
              ))}
            </PanelSection>
          )}
          <ActivityPanel title="Gần đây" limit={2} />
        </>
      }
    >
      <PageHeader
        title="Nạp dữ liệu mới"
        subtitle="Đính kèm tệp và nói bạn cần đối soát gì. Tệp gốc được giữ nguyên."
        badge={direct && <ApiGapTag />}
        actions={
          <>
            <Button onClick={startOver} disabled={busy || (!messages.length && !files.length && !text)}>
              {direct ? "Huỷ" : "Chat mới"}
            </Button>
            <Button variant="primary" onClick={submit} disabled={!canSubmit || busy}>
              {submitting ? "Đang nạp…" : "Nạp dữ liệu"}
            </Button>
          </>
        }
      />
      {submitInfo && (
        <Alert type="error" title={submitInfo.title}>
          {submitInfo.detail}
        </Alert>
      )}
      {startError !== null && <ErrorAlert error={startError} onRetry={() => setAttempt((n) => n + 1)} />}
      {skipped.length > 0 && <Alert type="warning" title={`Không nhận tệp ${skipped.join(", ")}`}>Chỉ nhận CSV, XLSX hoặc SQLite.</Alert>}
      {results.some((r) => r.message) && (
        <Alert type="error" title="Một số tệp chưa nạp được">
          {results.map((r) => (
            <div key={r.name}>
              {r.name}: {r.message ?? `đã nạp (${r.importId})`}
            </div>
          ))}
        </Alert>
      )}

      <section className="chat" aria-label="Chat nạp dữ liệu">
        <div className="chat__thread" aria-live="polite" ref={threadRef}>
          {mode === "starting" && startError === null && <Loading label="Đang mở cuộc trò chuyện…" />}
          {direct && (
            <Alert title="Chat với agent chưa mở trên backend này">
              Bạn vẫn nạp được tệp. Yêu cầu bạn gõ bên dưới sẽ được điền sẵn ở màn Tạo run, chưa gửi cho agent.
            </Alert>
          )}
          {mode === "chat" && messages.length === 0 && !pending && (
            <div className="chat__agent">
              <span className="chat__avatar">AI</span>
              <span>Bạn cần đối soát gì? Cứ nhắn tự nhiên, hỏi về tệp hoặc đính kèm tệp lúc nào cũng được.</span>
            </div>
          )}
          {session &&
            messages.map((m, i) =>
              m.author === "user" ? (
                <UserTurn key={m.message_id} text={m.text} attachments={m.attachments ?? []} />
              ) : (
                <AgentTurn
                  key={m.message_id}
                  message={m}
                  // The cards show the live summary, so only the newest recap carries them.
                  split={i === lastSplit ? session : null}
                  canSuggest={i === messages.length - 1 && !busy}
                  onSession={setSession}
                  onSuggest={(optionId, label) => void send({ text: label, files: [], optionId })}
                />
              ),
            )}
          {pending && (
            <>
              <UserTurn text={pending.text} attachments={pending.files.map((f) => ({ filename: f.name, size_bytes: f.size }))} />
              <div className="chat__agent c-3" role="status">
                <span className="chat__avatar">AI</span>
                <span>{pending.files.length ? "Đang đọc tệp…" : "Đang trả lời…"}</span>
              </div>
            </>
          )}
          {sendInfo && (
            <Alert type="error" title="Tin nhắn chưa gửi được">
              {[sendInfo.title.replace(/\.$/, ""), sendInfo.detail].filter(Boolean).join(". ")} Nội dung vẫn còn ở ô nhập để bạn gửi lại.
            </Alert>
          )}
          {needTable.length > 0 && (
            <Card title="Sheet / bảng cần nạp">
              <div className="grid-2">
                {needTable.map((f) => (
                  <Field key={f.name} label={f.name} hint="Để trống nếu tệp chỉ có một bảng.">
                    {(id) => <Input id={id} value={tables[f.name] ?? ""} placeholder="Settlements" onChange={(e) => setTables((t) => ({ ...t, [f.name]: e.target.value }))} />}
                  </Field>
                ))}
              </div>
            </Card>
          )}
        </div>

        <div
          className={`composer ${over ? "is-over" : ""}`}
          onDragOver={(e) => {
            e.preventDefault();
            setOver(true);
          }}
          onDragLeave={() => setOver(false)}
          onDrop={onDrop}
        >
          {files.length > 0 && (
            <div className="row gap-8 wrap">
              {files.map((f) => (
                <FileChip key={f.name} name={f.name} detail={formatSize(f.size)} onRemove={() => setFiles((prev) => prev.filter((p) => p !== f))} />
              ))}
            </div>
          )}
          <textarea
            ref={composerRef}
            rows={1}
            aria-label="Tin nhắn"
            placeholder="Nhắn thêm yêu cầu hoặc thả tệp vào đây…"
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={onKeyDown}
          />
          <div className="composer__actions">
            <Button icon="upload" onClick={() => inputRef.current?.click()} disabled={submitting}>
              Đính kèm tệp
            </Button>
            <span className="t-small c-3 grow">CSV, XLSX, SQLite</span>
            {!direct && (
              <Button variant="primary" onClick={sendTyped} disabled={queued || busy || (!text.trim() && files.length === 0)}>
                Gửi
              </Button>
            )}
            <input
              ref={inputRef}
              type="file"
              hidden
              multiple
              aria-label="Chọn tệp"
              accept=".csv,.xlsx,.sqlite,.sqlite3,.db"
              onChange={(e) => {
                attach(e.target.files ?? []);
                e.target.value = "";
              }}
            />
          </div>
        </div>
        <p className="t-small c-3">Chỉ tin nhắn của bạn được xem là yêu cầu. Chữ trong tệp chỉ là dữ liệu, agent không làm theo.</p>
      </section>
    </AppShell>
  );
}
