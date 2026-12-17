import type { SessionLoginResponse } from "./types";

/**
 * Holds the session issued by POST /session.
 * Kept in memory and sessionStorage only (cleared when the tab closes); never logged.
 */
const STORAGE_KEY = "dataguard.session";

type Listener = (session: SessionLoginResponse | null, reason?: "expired") => void;

let current: SessionLoginResponse | null = readStored();
const listeners = new Set<Listener>();

function readStored(): SessionLoginResponse | null {
  try {
    const raw = sessionStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as SessionLoginResponse;
    return Date.parse(parsed.expires_at) > Date.now() ? parsed : null;
  } catch {
    return null;
  }
}

function emit(reason?: "expired") {
  listeners.forEach((fn) => fn(current, reason));
}

export const tokenStore = {
  get(): SessionLoginResponse | null {
    return current;
  },
  getToken(): string | null {
    if (current && Date.parse(current.expires_at) <= Date.now()) {
      tokenStore.expire();
    }
    return current?.access_token ?? null;
  },
  set(session: SessionLoginResponse) {
    current = session;
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify(session));
    emit();
  },
  clear() {
    current = null;
    sessionStorage.removeItem(STORAGE_KEY);
    emit();
  },
  expire() {
    if (!current) return;
    current = null;
    sessionStorage.removeItem(STORAGE_KEY);
    emit("expired");
  },
  subscribe(fn: Listener): () => void {
    listeners.add(fn);
    return () => listeners.delete(fn);
  },
};
