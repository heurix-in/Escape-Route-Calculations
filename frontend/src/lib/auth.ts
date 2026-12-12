import { create } from "zustand";
import { api } from "./api";

export type User = { id: string; username: string; name: string; role: string; is_admin: boolean; project_role?: string };

type AuthState = {
  ready: boolean;
  enabled: boolean;
  user: User | null;
  refresh: () => Promise<void>;
  login: (u: string, p: string) => Promise<void>;
  logout: () => Promise<void>;
};

/** Sign-in state. With sign-in off on the server, `enabled` is false and EVAQ works as before. */
export const useAuth = create<AuthState>((set) => ({
  ready: false,
  enabled: false,
  user: null,
  refresh: async () => {
    try {
      const s = await api.authStatus();
      set({ ready: true, enabled: !!s.enabled, user: s.user });
    } catch {
      set({ ready: true, enabled: false, user: null });
    }
  },
  login: async (u, p) => {
    const r = await api.login(u, p);
    set({ user: r.user, enabled: true });
  },
  logout: async () => {
    try { await api.logout(); } finally { set({ user: null }); }
  },
}));

window.addEventListener("evaq:auth-required", () => useAuth.setState({ user: null }));
