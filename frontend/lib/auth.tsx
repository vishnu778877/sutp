"use client";
import React, { createContext, useCallback, useContext, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { api, tokenStore } from "@/lib/api";
import type { AuthResponse, Me, Org, Role, User } from "@/lib/types";

interface AuthState {
  user: User | null; org: Org | null; ready: boolean;
  login: (email: string, password: string) => Promise<void>;
  register: (p: { email: string; password: string; full_name: string; organization_name: string }) => Promise<void>;
  logout: () => Promise<void>;
  canWrite: boolean; isAdmin: boolean;
}
const Ctx = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const [user, setUser] = useState<User | null>(null);
  const [org, setOrg] = useState<Org | null>(null);
  const [ready, setReady] = useState(false);

  useEffect(() => {
    if (!tokenStore.get()) { router.replace("/login"); return; }
    api.get<Me>("/auth/me")
      .then((m) => { setUser(m.user); setOrg(m.organization); setReady(true); })
      .catch(() => { tokenStore.clear(); router.replace("/login"); });
  }, [router]);

  const apply = (r: AuthResponse) => { tokenStore.set(r.access_token); setUser(r.user); setOrg(r.organization); };
  const login = useCallback(async (email: string, password: string) => {
    apply(await api.post<AuthResponse>("/auth/login", { email, password }));
  }, []);
  const register = useCallback(async (p: { email: string; password: string; full_name: string; organization_name: string }) => {
    apply(await api.post<AuthResponse>("/auth/register", p));
  }, []);
  const logout = useCallback(async () => {
    try { await api.post("/auth/logout"); } catch { /* ignore */ }
    tokenStore.clear(); setUser(null); router.replace("/login");
  }, [router]);

  const role: Role | undefined = user?.role;
  return (
    <Ctx.Provider value={{
      user, org, ready, login, register, logout,
      canWrite: !!role && role !== "viewer", isAdmin: role === "admin" || role === "owner",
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
