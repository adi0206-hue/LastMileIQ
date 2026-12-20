import { appConfig } from '../config';
import { clearAllOfflineData } from '../offline/agentDb';

const TOKEN_KEY = 'lastmileiq.auth.token';
const USER_KEY = 'lastmileiq.auth.user';

const DEMO_ACCOUNTS = {
  'owner-demo': { role: 'owner', username: 'owner-demo', name: 'Demo Owner' },
  'agent-demo': { role: 'agent', username: 'agent-demo', name: 'Demo Delivery Agent' },
};

let dataSourceSetter = null;
export function registerAuthDataSourceCallback(fn) {
  dataSourceSetter = fn;
}

function setSource(src) {
  if (typeof dataSourceSetter === 'function') {
    dataSourceSetter(src);
  }
}

function readStoredAuth() {
  try {
    const token = window.sessionStorage.getItem(TOKEN_KEY);
    const rawUser = window.sessionStorage.getItem(USER_KEY);
    if (!token || !rawUser) return null;
    const user = JSON.parse(rawUser);
    if (!user?.username || !user?.role) return null;
    return { token, ...user };
  } catch {
    return null;
  }
}

function writeStoredAuth(authObj) {
  window.sessionStorage.setItem(TOKEN_KEY, authObj.token);
  window.sessionStorage.setItem(
    USER_KEY,
    JSON.stringify({
      username: authObj.username,
      role: authObj.role,
      name: authObj.name || authObj.username,
      authSource: authObj.authSource,
    }),
  );
  return authObj;
}

export function clearStoredAuth() {
  window.sessionStorage.removeItem(TOKEN_KEY);
  window.sessionStorage.removeItem(USER_KEY);
}

export function getStoredToken() {
  return window.sessionStorage.getItem(TOKEN_KEY);
}

function isBackendUnavailable(res, contentType) {
  return (res.status === 502 || res.status === 503 || res.status === 504) && !contentType.includes('application/json');
}

function normalizeUserPayload(data, fallbackUsername) {
  const userObj = data?.user && typeof data.user === 'object' ? data.user : data;
  return {
    username: userObj?.username || fallbackUsername,
    role: userObj?.role || 'owner',
    name: userObj?.name || userObj?.username || fallbackUsername,
  };
}

export async function login(username, password, roleHint) {
  const cleanUser = (username || '').trim();
  if (!cleanUser) {
    throw new Error('Username is required.');
  }

  let res;
  try {
    res = await fetch(`${appConfig.apiBase}/auth/login`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username: cleanUser, password: password || '' }),
    });
  } catch {
    if (appConfig.dataMode !== 'hybrid') {
      throw new Error('FastAPI backend at http://localhost:8000 is unreachable.');
    }
    return fallbackLogin(cleanUser, roleHint);
  }

  const contentType = res.headers.get('content-type') || '';
  if (isBackendUnavailable(res, contentType)) {
    if (appConfig.dataMode !== 'hybrid') {
      throw new Error('FastAPI backend at http://localhost:8000 is unavailable.');
    }
    return fallbackLogin(cleanUser, roleHint);
  }

  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || data.detail || data.message || `Sign-in failed (${res.status})`);
  }

  const token = data.access_token || data.token;
  if (!token) {
    throw new Error('Invalid login response: missing access token.');
  }

  const user = normalizeUserPayload(data, cleanUser);
  setSource('api');
  return writeStoredAuth({
    token,
    ...user,
    authSource: 'api',
  });
}

function fallbackLogin(cleanUser, roleHint) {
  const demo = DEMO_ACCOUNTS[cleanUser.toLowerCase()];
  const role =
    roleHint ||
    demo?.role ||
    (cleanUser.toLowerCase().startsWith('agent') ? 'agent' : 'owner');

  setSource('fallback');
  return writeStoredAuth({
    token: `mock-fallback:${role}:${cleanUser}`,
    username: demo?.username || cleanUser,
    role,
    name: demo?.name || cleanUser,
    authSource: 'mock-fallback',
  });
}

export async function session() {
  const stored = readStoredAuth();
  if (!stored) return null;

  // Verify token against GET /api/auth/me when backend is reachable
  try {
    const res = await fetch(`${appConfig.apiBase}/auth/me`, {
      headers: { Authorization: `Bearer ${stored.token}` },
    });
    const contentType = res.headers.get('content-type') || '';

    if (isBackendUnavailable(res, contentType)) {
      if (appConfig.dataMode === 'hybrid') {
        setSource('fallback');
        return stored;
      }
      return null;
    }

    if (res.status === 401 || res.status === 403) {
      clearStoredAuth();
      return null;
    }

    if (res.ok) {
      const data = await res.json().catch(() => ({}));
      const user = normalizeUserPayload(data, stored.username);
      setSource('api');
      return writeStoredAuth({
        token: stored.token,
        ...user,
        authSource: 'api',
      });
    }
  } catch {
    if (appConfig.dataMode === 'hybrid') {
      setSource('fallback');
      return stored;
    }
  }

  return stored;
}

export async function signOut() {
  const token = getStoredToken();
  if (token && !token.startsWith('mock-fallback:')) {
    try {
      await fetch(`${appConfig.apiBase}/auth/logout`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}` },
      });
    } catch {
      // Ignore network failures during logout so local session always clears
    }
  }
  clearStoredAuth();
  try {
    await clearAllOfflineData();
  } catch {
    // Ensure sign-out never fails if IndexedDB is unavailable
  }
}
