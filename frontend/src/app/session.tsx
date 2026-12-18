import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { api } from "./api";
import { clearDraft } from "./draft";
import { tokenStore } from "../api/tokenStore";
import type { Role, SessionLoginResponse, SessionUserInfo } from "../api/types";

/**
 * Role and branch come only from the server session (POST /session).
 * The UI never lets a user pick or switch role/branch.
 */
export type ShellRole = "requester" | "approver" | "admin";

interface SessionValue {
  user: SessionUserInfo | null;
  expired: boolean;
  shellRole: ShellRole;
  can: (role: Role) => boolean;
  login: (username: string, password: string) => Promise<void>;
  logout: () => void;
}

const SessionContext = createContext<SessionValue | null>(null);

export function shellRoleOf(user: SessionUserInfo | null): ShellRole {
  if (!user) return "requester";
  if (user.roles.includes("admin")) return "admin";
  if (user.roles.includes("approver") && !user.roles.includes("requester")) return "approver";
  return "requester";
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<SessionLoginResponse | null>(tokenStore.get());
  const [expired, setExpired] = useState(false);

  useEffect(
    () =>
      tokenStore.subscribe((next, reason) => {
        setSession(next);
        setExpired(reason === "expired");
      }),
    [],
  );

  const user = session?.user ?? null;
  const value: SessionValue = {
    user,
    expired,
    shellRole: shellRoleOf(user),
    can: (role) => Boolean(user?.roles.includes(role)),
    async login(username, password) {
      const res = await api.login({ username, password });
      setExpired(false);
      tokenStore.set(res);
    },
    logout() {
      clearDraft();
      tokenStore.clear();
    },
  };
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useSession(): SessionValue {
  const ctx = useContext(SessionContext);
  if (!ctx) throw new Error("useSession must be used inside SessionProvider");
  return ctx;
}
