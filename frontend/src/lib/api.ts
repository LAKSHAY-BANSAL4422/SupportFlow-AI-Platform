import { useAuth } from '@/stores/auth';

export class ApiError extends Error {
  status: number;
  code: string;
  details: unknown;
  constructor(status: number, code: string, message: string, details?: unknown) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

const BASE = (import.meta.env.VITE_API_URL as string | undefined)?.replace(/\/$/, '') ?? '';

const csrf = { 'X-SupportFlow-CSRF': '1' };
let refreshing: Promise<boolean> | null = null;

export function refresh(): Promise<boolean> {
  if (refreshing) return refreshing;
  const before = useAuth.getState();
  const rotate = async () => {
    try {
      const r = await fetch(`${BASE}/api/auth/refresh`, {
        method: 'POST', credentials: 'include', headers: csrf,
      });
      if (!r.ok) {
        if (r.status === 401 && before === useAuth.getState()) before.logout();
        return false;
      }
      const next = await r.json();
      if (before !== useAuth.getState()) return false;
      // Never replay a request under an account signed in from a different tab.
      if (before.user && before.user.id !== next.user.id) {
        before.logout();
        return false;
      }
      before.setSession(next.access_token);
      return true;
    } catch {
      return false;
    }
  };
  // Serialize cookie rotations across tabs in browsers with Web Locks.
  const pending = navigator.locks ? Promise.resolve(navigator.locks.request('supportflow-refresh', rotate)) : rotate();
  refreshing = pending.finally(() => { refreshing = null; });
  return refreshing;
}

export async function endSession() {
  await refreshing;
  await post('/api/auth/logout');
  useAuth.getState().logout();
}

export async function api<T = unknown>(path: string, init: RequestInit & { json?: unknown } = {}, retry = true): Promise<T> {
  const headers = new Headers(init.headers);
  const authPost = path.startsWith('/api/auth/') && init.method === 'POST';
  if (authPost) headers.set('X-SupportFlow-CSRF', '1');
  const { accessToken: token, user } = useAuth.getState();
  if (token) headers.set('Authorization', `Bearer ${token}`);
  let body = init.body;
  if (init.json !== undefined) {
    headers.set('Content-Type', 'application/json');
    body = JSON.stringify(init.json);
  }
  const res = await fetch(`${BASE}${path}`, { ...init, headers, body, credentials: authPost ? 'include' : 'omit' });
  if (res.status === 401 && retry && token && !authPost) {
    const current = useAuth.getState();
    // A delayed 401 may arrive after another request already rotated the cookie.
    if (current.accessToken && current.user?.id === user?.id && (current.accessToken !== token || await refresh())) {
      return api<T>(path, init, false);
    }
  }
  const text = await res.text();
  const data = text ? safeJson(text) : null;
  if (!res.ok) {
    const err = (data as { error?: { code?: string; message?: string; details?: unknown } } | null)?.error;
    throw new ApiError(res.status, err?.code ?? 'http_error', err?.message ?? `Request failed (${res.status})`, err?.details);
  }
  return data as T;
}

function safeJson(t: string): unknown {
  try {
    return JSON.parse(t);
  } catch {
    return t;
  }
}

export const get = <T,>(p: string) => api<T>(p);
export const post = <T,>(p: string, json?: unknown) => api<T>(p, { method: 'POST', json: json ?? {} });
export const put = <T,>(p: string, json?: unknown) => api<T>(p, { method: 'PUT', json });
export const patch = <T,>(p: string, json?: unknown) => api<T>(p, { method: 'PATCH', json });
export const del = <T,>(p: string) => api<T>(p, { method: 'DELETE' });

export function errorMessage(e: unknown): string {
  if (e instanceof ApiError) return e.message;
  if (e instanceof Error) return e.message;
  return 'Something went wrong';
}
