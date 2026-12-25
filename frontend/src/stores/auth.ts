import { create } from 'zustand';


export type Role = 'CUSTOMER' | 'SUPPORT_AGENT' | 'SUPPORT_MANAGER' | 'ADMIN';
export interface User {
  id: string;
  email: string;
  full_name: string;
  role: Role;
  business_id: string;
  business_name?: string;
  currency?: string;
  customer_id?: string | null;
}

interface AuthState {
  accessToken: string | null;
  user: User | null;
  setSession: (access: string) => void;
  setUser: (u: User) => void;
  logout: () => void;
}

// Discard persisted credentials from earlier releases. Access tokens now live in memory.
try {
  window.localStorage?.removeItem('supportflow-auth');
} catch {
  // Browser storage may be disabled. Sessions do not depend on it.
}

export const useAuth = create<AuthState>()((set) => ({
  accessToken: null,
  user: null,
  setSession: (accessToken) => set({ accessToken }),
  setUser: (user) => set({ user }),
  logout: () => set({ accessToken: null, user: null }),
}));

export const isStaff = (r?: Role) => r === 'SUPPORT_AGENT' || r === 'SUPPORT_MANAGER' || r === 'ADMIN';
export const isManager = (r?: Role) => r === 'SUPPORT_MANAGER' || r === 'ADMIN';
