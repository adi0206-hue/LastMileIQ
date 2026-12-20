import { useEffect, useState } from 'react';
import { BrowserRouter, Route, Routes } from 'react-router-dom';
import { authApi, getDataSource, subscribeDataSource } from './api';
import { appConfig } from './config';
import AgentWorkspace from './pages/AgentWorkspace';
import CustomerReschedulePage from './pages/CustomerReschedulePage';
import Dashboard from './pages/Dashboard';

const OWNER_TABS = [
  { id: 'overview', label: 'Overview' },
  { id: 'routes', label: 'Route Planning' },
  { id: 'orders', label: 'Orders & Import' },
  { id: 'reliability', label: 'Notifications & Reliability' },
];

const AGENT_TABS = [
  { id: 'deliveries', label: 'Assigned Deliveries' },
  { id: 'offline', label: 'Offline Sync' },
];

function AuthenticatedApp() {
  const [user, setUser] = useState(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const [dataSource, setDataSource] = useState(getDataSource);
  const [activeTab, setActiveTab] = useState('overview');

  useEffect(() => {
    const unsubscribe = subscribeDataSource(setDataSource);
    authApi
      .me()
      .then((u) => {
        setUser(u);
        if (u?.role === 'agent') setActiveTab('deliveries');
      })
      .catch(() => setUser(null))
      .finally(() => setLoading(false));
    return unsubscribe;
  }, []);

  async function handleLogin(e) {
    e.preventDefault();
    setSubmitting(true);
    setError('');
    const form = new FormData(e.currentTarget);
    const username = String(form.get('username') || '').trim();
    const password = String(form.get('password') || '');
    const roleHint = form.get('role') ? String(form.get('role')) : undefined;
    try {
      const signedIn = await authApi.login(username, password, roleHint);
      setUser(signedIn);
      setActiveTab(signedIn.role === 'agent' ? 'deliveries' : 'overview');
    } catch (err) {
      setError(err.message || 'Sign-in failed');
    } finally {
      setSubmitting(false);
    }
  }

  async function quickDemoLogin(username, role) {
    setSubmitting(true);
    setError('');
    const demoPassword =
      role === 'agent' ? 'AgentDemo!2026' : 'OwnerDemo!2026';
    try {
      const signedIn = await authApi.login(username, demoPassword, role);
      setUser(signedIn);
      setActiveTab(signedIn.role === 'agent' ? 'deliveries' : 'overview');
    } catch (err) {
      setError(err.message || 'Demo sign-in failed');
    } finally {
      setSubmitting(false);
    }
  }

  async function handleLogout() {
    setError('');
    try {
      await authApi.logout();
      setUser(null);
    } catch (err) {
      setError(err.message || 'Logout failed');
    }
  }

  if (loading) {
    return (
      <main className="login">
        <div className="panel loading-card" role="status" aria-live="polite">
          <div className="brand">LastMileIQ</div>
          <p>Checking session with /api/auth/me…</p>
        </div>
      </main>
    );
  }

  if (!user) {
    return (
      <main className="login">
        <form className="panel" onSubmit={handleLogin}>
          <div className="brand">LastMileIQ</div>
          <h1>Delivery Operations Portal</h1>
          <p>
            {appConfig.apiOrigin ? (
              <>Sign in with your Amazon Cognito owner or delivery agent account.</>
            ) : (
              <>
                Sign in with your FastAPI owner or delivery agent credentials. Relative <code>/api</code>{' '}
                requests proxy to <code>http://localhost:8000</code>.
              </>
            )}
          </p>

          <label>
            Username
            <input name="username" autoComplete="username" placeholder="owner-demo" required />
          </label>

          <label>
            Password
            <input
              name="password"
              type="password"
              autoComplete="current-password"
              placeholder="Enter password"
              required
            />
          </label>

          <label>
            Fallback role (used only if backend is offline)
            <select name="role" defaultValue="owner">
              <option value="owner">Owner (Operations Manager)</option>
              <option value="agent">Agent (Delivery Partner)</option>
            </select>
          </label>

          {error && (
            <div role="alert" className="error">
              {error}
            </div>
          )}

          <button disabled={submitting}>{submitting ? 'Signing in…' : 'Sign in'}</button>

          {appConfig.showDemoLogin && (
          <div className="demo-login">
            <p className="hint">Quick Role Sign-In (for local demo):</p>
            <div className="demo-buttons">
              <button
                type="button"
                className="secondary"
                disabled={submitting}
                onClick={() => quickDemoLogin('owner-demo', 'owner')}
              >
                Owner Demo
              </button>
              <button
                type="button"
                className="secondary"
                disabled={submitting}
                onClick={() => quickDemoLogin('agent-demo', 'agent')}
              >
                Agent Demo
              </button>
            </div>
          </div>
          )}
        </form>
      </main>
    );
  }

  const tabs = user.role === 'owner' ? OWNER_TABS : user.role === 'agent' ? AGENT_TABS : [];
  const sourceBadge =
    dataSource === 'fallback'
      ? 'Temporary Mock Data (Backend Offline)'
      : appConfig.apiOrigin
        ? `Connected: ${appConfig.apiOrigin.replace(/^https?:\/\//, '')}`
        : 'Connected: /api -> localhost:8000';

  return (
    <>
      <header>
        <div className="brand-wrap">
          <div className="brand">LastMileIQ</div>
          <span className={`mode-badge ${dataSource === 'fallback' ? 'mode-fallback' : 'mode-local'}`}>
            {sourceBadge}
          </span>
        </div>

        <nav className="nav-tabs" aria-label="Role navigation">
          {tabs.map((tab) => (
            <button
              key={tab.id}
              type="button"
              className={`nav-tab ${activeTab === tab.id ? 'active' : ''}`}
              aria-current={activeTab === tab.id ? 'page' : undefined}
              onClick={() => setActiveTab(tab.id)}
            >
              {tab.label}
            </button>
          ))}
        </nav>

        <div className="user">
          <span className="role-chip">{user.role.toUpperCase()}</span>
          <span>{user.username}</span>
          <button type="button" className="secondary" onClick={handleLogout}>
            Sign out
          </button>
        </div>
      </header>

      {error && (
        <div role="alert" className="error container-alert">
          {error}
        </div>
      )}

      {user.role === 'owner' ? (
        <Dashboard activeTab={activeTab} dataSource={dataSource} />
      ) : user.role === 'agent' ? (
        <AgentWorkspace activeTab={activeTab} dataSource={dataSource} user={user} />
      ) : (
        <main>
          <section className="panel">
            <h1>Role not recognized</h1>
            <p>Account role "{user.role}" does not have workspace access.</p>
          </section>
        </main>
      )}
    </>
  );
}

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/reschedule/:id" element={<CustomerReschedulePage />} />
        <Route path="*" element={<AuthenticatedApp />} />
      </Routes>
    </BrowserRouter>
  );
}
