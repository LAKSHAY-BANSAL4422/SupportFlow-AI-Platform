import { afterEach, describe, expect, it, vi } from 'vitest';
import { endSession, get, refresh } from '@/lib/api';
import { signIn } from '@/lib/session';
import { useAuth, type User } from '@/stores/auth';

const user: User = { id: '1', email: 'staff@example.org', role: 'ADMIN', business_id: 'b', full_name: 'Staff' };
const expired = () => new Response(null, { status: 401 });
const current = () => Response.json({ access_token: 'next', user });

afterEach(() => {
  useAuth.getState().logout();
  vi.unstubAllGlobals();
});

describe('browser authentication', () => {
  it('sends the staff code, keeps access in memory and omits cookies on protected reads', async () => {
    const storage = { setItem: vi.fn() };
    vi.stubGlobal('localStorage', storage);
    const fetch = vi.fn().mockResolvedValueOnce(current()).mockResolvedValueOnce(Response.json({ user }));
    vi.stubGlobal('fetch', fetch);
    await signIn(user.email, 'password', '001234');
    const [[url, login], [, me]] = fetch.mock.calls;
    expect(url).toBe('/api/auth/login');
    expect(JSON.parse(login.body).otp).toBe('001234');
    expect(login.credentials).toBe('include');
    expect(login.headers.get('X-SupportFlow-CSRF')).toBe('1');
    expect(me.headers.get('Authorization')).toBe('Bearer next');
    expect(me.credentials).toBe('omit');
    expect(storage.setItem).not.toHaveBeenCalled();
    expect(useAuth.getState()).not.toHaveProperty('refreshToken');
  });

  it('shares one cookie-only refresh and retries failed reads with the new token', async () => {
    useAuth.setState({ accessToken: 'old', user });
    const fetch = vi.fn().mockResolvedValueOnce(expired()).mockResolvedValueOnce(expired())
      .mockResolvedValueOnce(current()).mockImplementation(async () => Response.json({ ok: true }));
    vi.stubGlobal('fetch', fetch);
    await Promise.all([get('/api/orders'), get('/api/tickets')]);
    expect(fetch).toHaveBeenCalledTimes(5);
    const [url, init] = fetch.mock.calls[2];
    expect(url).toBe('/api/auth/refresh');
    expect(init.credentials).toBe('include');
    expect(init.headers['X-SupportFlow-CSRF']).toBe('1');
    expect(init.body).toBeUndefined();
    for (const [, retry] of fetch.mock.calls.slice(3)) expect(retry.headers.get('Authorization')).toBe('Bearer next');
  });

  it('reuses a completed refresh when a delayed unauthorized response arrives', async () => {
    useAuth.setState({ accessToken: 'old', user });
    const fetch = vi.fn().mockImplementationOnce(async () => {
      useAuth.getState().setSession('newer');
      return expired();
    }).mockResolvedValueOnce(Response.json({ ok: true }));
    vi.stubGlobal('fetch', fetch);
    await get('/api/orders');
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(fetch.mock.calls[1][1].headers.get('Authorization')).toBe('Bearer newer');
  });

  it('does not silently refresh after a failed MFA challenge', async () => {
    const fetch = vi.fn().mockResolvedValueOnce(expired());
    vi.stubGlobal('fetch', fetch);
    await expect(signIn(user.email, 'password')).rejects.toMatchObject({ status: 401 });
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it('clears an expired session and never retries as another account', async () => {
    for (const result of [expired(), Response.json({ access_token: 'other', user: { id: '2' } })]) {
      useAuth.setState({ accessToken: 'old', user });
      vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(result));
      expect(await refresh()).toBe(false);
      expect(useAuth.getState().user).toBeNull();
      expect(useAuth.getState().accessToken).toBeNull();
    }
  });

  it('revokes the cookie on the server before clearing local state', async () => {
    useAuth.setState({ accessToken: 'old', user });
    const fetch = vi.fn().mockResolvedValueOnce(new Response(null, { status: 204 }));
    vi.stubGlobal('fetch', fetch);
    await endSession();
    const [url, init] = fetch.mock.calls[0];
    expect(url).toBe('/api/auth/logout');
    expect(init.credentials).toBe('include');
    expect(init.headers.get('X-SupportFlow-CSRF')).toBe('1');
    expect(useAuth.getState().accessToken).toBeNull();
    expect(useAuth.getState().user).toBeNull();
  });
});
