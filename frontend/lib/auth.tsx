"use client";
import React, { createContext, useCallback, useContext, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { api, ApiError, tokenStore } from "@/lib/api";
import type { AuthResponse, Impersonator, Me, Org, Role, User } from "@/lib/types";

const OWNER_TOKEN_KEY = "fla_owner_token";  // the platform owner's own sign-in, kept while they use "Log in as"

const RENEW_EVERY_MS = 6 * 60 * 60 * 1000;
let lastRenew = 0;

/** Swap the saved token for a fresh one (same session) so a browser that is used never reaches the token's expiry. */
function renew() {
  if (!tokenStore.get() || Date.now() - lastRenew < 60_000) return;
  lastRenew = Date.now();
  api.post<{ access_token: string }>("/auth/refresh")
    .then((r) => { if (r?.access_token) tokenStore.set(r.access_token); })
    .catch(() => { /* temporary problem: keep the current token and try again later */ });
}

interface AuthState {
  user: User | null; org: Org | null; ready: boolean;
  login: (email: string, password: string) => Promise<void>;
  register: (p: { email: string; password: string; full_name: string; organization_name: string }) => Promise<void>;
  logout: () => Promise<void>;
  canWrite: boolean; isAdmin: boolean; isOwner: boolean;
  impersonator: Impersonator | null;
  loginAs: (userId: string) => Promise<void>;
  returnToOwner: () => Promise<void>;
}
const Ctx = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const [user, setUser] = useState<User | null>(null);
  const [org, setOrg] = useState<Org | null>(null);
  const [impersonator, setImpersonator] = useState<Impersonator | null>(null);
  const [ready, setReady] = useState(false);

  useEffect(() => {
    if (!tokenStore.get()) { router.replace("/login"); return; }
    let stopped = false, retry: ReturnType<typeof setTimeout> | undefined;
    // Stay signed in until the user signs out: only a real "session ended" answer (401, handled in api.ts) signs out.
    // A server restart, network blip or error just retries; the saved sign-in is kept.
    const load = () => api.get<Me>("/auth/me")
      .then((m) => { if (!stopped) { setUser(m.user); setOrg(m.organization); setImpersonator(m.impersonator ?? null); setReady(true); renew(); } })
      .catch((e) => { if (!stopped && !(e instanceof ApiError && e.status === 401)) retry = setTimeout(load, 5000); });
    load();
    const timer = setInterval(renew, RENEW_EVERY_MS);
    const onVisible = () => { if (document.visibilityState === "visible") renew(); };
    document.addEventListener("visibilitychange", onVisible);
    return () => { stopped = true; clearTimeout(retry); clearInterval(timer); document.removeEventListener("visibilitychange", onVisible); };
  }, [router]);

  const apply = (r: AuthResponse) => { tokenStore.set(r.access_token); setUser(r.user); setOrg(r.organization); };
  const login = useCallback(async (email: string, password: string) => {
    apply(await api.post<AuthResponse>("/auth/login", { email, password }));
  }, []);
  const register = useCallback(async (p: { email: string; password: string; full_name: string; organization_name: string }) => {
    apply(await api.post<AuthResponse>("/auth/register", p));
  }, []);
  const returnToOwner = useCallback(async () => {
    try { await api.post("/auth/logout"); } catch { /* ignore */ }  // ends only the "Log in as" session
    let own: string | null = null;
    try { own = window.localStorage.getItem(OWNER_TOKEN_KEY); window.localStorage.removeItem(OWNER_TOKEN_KEY); } catch { /* ignore */ }
    if (own) { tokenStore.set(own); window.location.href = "/settings?tab=users"; }
    else { tokenStore.clear(); router.replace("/login"); }
  }, [router]);
  const loginAs = useCallback(async (userId: string) => {
    const r = await api.post<AuthResponse>(`/users/${userId}/login-as`);
    const own = tokenStore.get();
    try { if (own) window.localStorage.setItem(OWNER_TOKEN_KEY, own); } catch { /* ignore */ }
    tokenStore.set(r.access_token);
    window.location.href = "/dashboard";
  }, []);
  const logout = useCallback(async () => {
    if (impersonator) { await returnToOwner(); return; }
    try { await api.post("/auth/logout"); } catch { /* ignore */ }
    tokenStore.clear(); setUser(null); router.replace("/login");
  }, [router, impersonator, returnToOwner]);

  const role: Role | undefined = user?.role;
  return (
    <Ctx.Provider value={{
      user, org, ready, login, register, logout, impersonator, loginAs, returnToOwner,
      canWrite: !!role && role !== "viewer", isAdmin: role === "admin" || role === "owner", isOwner: role === "owner",
    }}>
      {children}
    </Ctx.Provider>
  );
}

export function useAuth(): AuthState {
  const c = useContext(Ctx);
  if (!c) throw new Error("useAuth outside AuthProvider");
  return c;
}
