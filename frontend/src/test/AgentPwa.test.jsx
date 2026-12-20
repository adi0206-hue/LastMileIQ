import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import App from '../App';
import { listAgentEvents, loadAssignedDeliveries } from '../offline/agentDb';
import { todayIST } from '../adapters/localFallbackStore';

function jsonResponse(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

function setOnline(online) {
  act(() => {
    Object.defineProperty(window.navigator, 'onLine', {
      configurable: true,
      value: online,
    });
    window.dispatchEvent(new Event(online ? 'online' : 'offline'));
  });
}

describe('Delivery Agent PWA & Offline IndexedDB Sync', () => {
  const today = todayIST();

  beforeEach(() => {
    window.sessionStorage.setItem('lastmileiq.auth.token', 'jwt-agent-1');
    window.sessionStorage.setItem(
      'lastmileiq.auth.user',
      JSON.stringify({ username: 'agent-asha', role: 'agent', name: 'Asha Agent' }),
    );
    setOnline(true);
  });

  it('has a valid PWA manifest and service worker shell file', () => {
    const manifestPath = resolve(process.cwd(), 'public/manifest.webmanifest');
    const swPath = resolve(process.cwd(), 'public/sw.js');
    const manifest = JSON.parse(readFileSync(manifestPath, 'utf-8'));
    const swSource = readFileSync(swPath, 'utf-8');

    expect(manifest.short_name).toBe('LastMileIQ');
    expect(manifest.display).toBe('standalone');
    expect(swSource).toContain("url.pathname.startsWith('/api')");
    expect(swSource).toContain("caches.match('/index.html')");
  });

  it('queues offline actions with crypto.randomUUID, survives reload, syncs in order on reconnect, and clears IndexedDB on logout', async () => {
    let serverOrder = {
      orderId: 'ord-a1',
      name: 'Customer Alpha',
      address: '101 Station Rd, Agra',
      lat: 27.18,
      lng: 78.01,
      date: today,
      slotStart: '09:00',
      status: 'pending',
      risk: 'high',
      riskScore: 70,
      visibilityM: 150,
      version: 1,
      agentId: 'agent-asha',
    };

    const syncedBatches = [];

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, opts) => {
      if (url === '/api/auth/me') {
        return jsonResponse({ username: 'agent-asha', role: 'agent' });
      }
      if (url === '/api/auth/logout') {
        return jsonResponse({ ok: true });
      }
      if (String(url).startsWith('/api/agent/orders?')) {
        return jsonResponse({ items: [serverOrder], counts: { total: 1 } });
      }
      if (url === '/api/sync' && opts?.method === 'POST') {
        const body = JSON.parse(opts.body);
        syncedBatches.push(body.events);
        const results = body.events.map((evt) => {
          serverOrder = {
            ...serverOrder,
            status: evt.type,
            version: serverOrder.version + 1,
          };
          return {
            eventId: evt.eventId,
            orderId: evt.orderId,
            status: 'applied',
            serverVersion: serverOrder.version,
            order: serverOrder,
          };
        });
        return jsonResponse({ results });
      }
      return jsonResponse({ error: 'Not found' }, 404);
    });

    const firstRender = render(<App />);

    // 1. Loads assigned deliveries while online & caches to IndexedDB
    expect(await screen.findByText('Customer Alpha')).toBeInTheDocument();
    expect(screen.getByText('101 Station Rd, Agra')).toBeInTheDocument();
    expect(screen.getByText('Server: pending')).toBeInTheDocument();

    // 2. Go offline and queue "dispatched" then "failed" with reason
    setOnline(false);
    expect(screen.getByTestId('connectivity-badge')).toHaveTextContent('Offline Mode');

    fireEvent.click(screen.getByRole('button', { name: 'Mark Dispatched' }));
    expect(await screen.findByText(/Local queued action \(dispatched\) — pending/i)).toBeInTheDocument();
    // Must NEVER present unsynced change as server-confirmed
    expect(screen.getByText('Server: pending')).toBeInTheDocument();
    expect(screen.getByText('Not yet server-confirmed.')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Report Failed' }));
    fireEvent.change(screen.getByLabelText('Failure reason'), {
      target: { value: 'customer_unavailable' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Failure' }));

    await waitFor(() => {
      expect(screen.getByText('Pending: 2')).toBeInTheDocument();
    });

    // Verify UUID v4 eventIds and sequential expectedVersion (1, then 2) in IndexedDB
    const queuedBeforeReload = await listAgentEvents('agent-asha');
    expect(queuedBeforeReload).toHaveLength(2);
    expect(queuedBeforeReload[0].type).toBe('dispatched');
    expect(queuedBeforeReload[0].expectedVersion).toBe(1);
    expect(queuedBeforeReload[1].type).toBe('failed');
    expect(queuedBeforeReload[1].reason).toBe('customer_unavailable');
    expect(queuedBeforeReload[1].expectedVersion).toBe(2);
    expect(queuedBeforeReload[0].eventId).toMatch(
      /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i,
    );

    // 3. Simulate page reload while still offline
    firstRender.unmount();
    render(<App />);
    expect(await screen.findByText('Customer Alpha')).toBeInTheDocument();
    expect(screen.getByText('Pending: 2')).toBeInTheDocument();
    expect(screen.getByText('Server: pending')).toBeInTheDocument();

    // 4. Reconnect -> auto-syncs in chronological order
    setOnline(true);

    await waitFor(() => {
      expect(screen.getByText('Synced: 2')).toBeInTheDocument();
    });
    expect(screen.getByText('Server: failed')).toBeInTheDocument();
    expect(syncedBatches[0]).toHaveLength(2);
    expect(syncedBatches[0][0].type).toBe('dispatched');
    expect(syncedBatches[0][1].type).toBe('failed');

    // 5. Sign out -> clears sensitive IndexedDB records
    fireEvent.click(screen.getByRole('button', { name: 'Sign out' }));
    expect(await screen.findByText('Delivery Operations Portal')).toBeInTheDocument();

    expect(await loadAssignedDeliveries('agent-asha', today)).toHaveLength(0);
    expect(await listAgentEvents('agent-asha')).toHaveLength(0);
  });

  it('handles sync network failure with safe retry (same eventId) and displays version conflicts', async () => {
    const serverOrder = {
      orderId: 'ord-c1',
      name: 'Conflict Order',
      address: '50 Mall Rd, Agra',
      lat: 27.17,
      lng: 78.02,
      date: today,
      slotStart: '12:00',
      status: 'pending',
      risk: 'medium',
      riskScore: 45,
      visibilityM: 350,
      version: 1,
      agentId: 'agent-asha',
    };

    let mode = 'network_fail'; // 'network_fail' | 'conflict'
    const sentIds = [];

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, opts) => {
      if (url === '/api/auth/me') return jsonResponse({ username: 'agent-asha', role: 'agent' });
      if (String(url).startsWith('/api/agent/orders?')) {
        return jsonResponse({ items: [serverOrder], counts: { total: 1 } });
      }
      if (url === '/api/sync' && opts?.method === 'POST') {
        const body = JSON.parse(opts.body);
        sentIds.push(body.events[0].eventId);
        if (mode === 'network_fail') {
          throw new TypeError('Failed to fetch');
        }
        return jsonResponse({
          results: [
            {
              eventId: body.events[0].eventId,
              orderId: 'ord-c1',
              status: 'conflict',
              serverVersion: 3,
              error: 'Version conflict: expected v1, server is v3',
              order: { ...serverOrder, version: 3, status: 'dispatched' },
            },
          ],
        });
      }
      return jsonResponse({}, 404);
    });

    render(<App />);
    expect(await screen.findByText('Conflict Order')).toBeInTheDocument();

    // Action hits network failure on /api/sync -> marked failed for safe retry
    fireEvent.click(screen.getByRole('button', { name: 'Mark Delivered' }));
    expect(await screen.findByText('Needs Attention: 1')).toBeInTheDocument();

    // Switch to Offline Sync tab and retry -> receives conflict and preserves same eventId
    const nav = screen.getByRole('navigation', { name: 'Role navigation' });
    fireEvent.click(within(nav).getByRole('button', { name: 'Offline Sync' }));
    expect(await screen.findByText('failed')).toBeInTheDocument();

    mode = 'conflict';
    fireEvent.click(screen.getByRole('button', { name: 'Safe Retry' }));

    expect(await screen.findByText(/Version conflict: expected v1, server is v3/i)).toBeInTheDocument();
    expect(sentIds).toHaveLength(2);
    expect(sentIds[0]).toBe(sentIds[1]);
  });
});
