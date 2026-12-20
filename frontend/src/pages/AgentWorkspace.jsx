import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { listAgentOrders, syncAgentEvents } from '../api';
import { todayIST } from '../adapters/localFallbackStore';
import {
  enqueueOfflineEvent,
  listAgentEvents,
  loadAssignedDeliveries,
  removeOfflineEvent,
  saveAssignedDeliveries,
  updateCachedDeliveryOrder,
  updateEventStatus,
} from '../offline/agentDb';
import { formatVisibility, normalizeRiskLevel } from '../utils/weatherFormat';

export const FAILURE_REASONS = [
  { value: 'customer_unavailable', label: 'Customer unavailable' },
  { value: 'incorrect_address', label: 'Incorrect address' },
  { value: 'heavy_fog', label: 'Heavy fog' },
];

export default function AgentWorkspace({ activeTab = 'deliveries', dataSource = 'api', user }) {
  const agentKey = user?.username || 'agent';

  const [day, setDay] = useState(todayIST);
  const [items, setItems] = useState([]);
  const [events, setEvents] = useState([]);
  const [isOnline, setIsOnline] = useState(
    typeof navigator !== 'undefined' ? navigator.onLine !== false : true,
  );
  const [usingCachedOffline, setUsingCachedOffline] = useState(false);

  const [loading, setLoading] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  // Inline failure reason picker state per orderId
  const [failingOrderId, setFailingOrderId] = useState(null);
  const [failureReason, setFailureReason] = useState(FAILURE_REASONS[0].value);

  const seq = useRef(0);
  const syncLock = useRef(false);

  const reloadEvents = useCallback(async () => {
    try {
      const list = await listAgentEvents(agentKey);
      setEvents(list);
      return list;
    } catch {
      return [];
    }
  }, [agentKey]);

  const refreshOrders = useCallback(
    async (targetDay = day) => {
      const id = ++seq.current;
      setLoading(true);
      setError('');

      if (typeof navigator !== 'undefined' && navigator.onLine === false) {
        try {
          const cached = await loadAssignedDeliveries(agentKey, targetDay);
          if (id === seq.current) {
            setItems(cached);
            setUsingCachedOffline(true);
          }
        } catch {
          if (id === seq.current) setItems([]);
        } finally {
          if (id === seq.current) setLoading(false);
        }
        return;
      }

      try {
        const data = await listAgentOrders(targetDay);
        if (id !== seq.current) return;
        setItems(data.items);
        setUsingCachedOffline(false);
        await saveAssignedDeliveries(agentKey, targetDay, data.items).catch(() => {});
      } catch (err) {
        if (id !== seq.current) return;
        // If network is unreachable, serve scoped IndexedDB cache if available
        try {
          const cached = await loadAssignedDeliveries(agentKey, targetDay);
          if (cached.length > 0) {
            setItems(cached);
            setUsingCachedOffline(true);
            setError('Unable to reach server; showing cached offline deliveries.');
          } else {
            setItems([]);
            setError(err.message || 'Unable to load assigned deliveries.');
          }
        } catch {
          setItems([]);
          setError(err.message || 'Unable to load assigned deliveries.');
        }
      } finally {
        if (id === seq.current) setLoading(false);
      }
    },
    [agentKey, day],
  );

  const syncPendingQueue = useCallback(
    async ({ includeFailed = true, silentIfEmpty = false } = {}) => {
      if (syncLock.current) return;
      if (typeof navigator !== 'undefined' && navigator.onLine === false) {
        if (!silentIfEmpty) {
          setError('Device is offline. Queued updates remain safely stored and will sync on reconnect.');
        }
        return;
      }

      syncLock.current = true;
      setSyncing(true);
      setError('');

      try {
        const currentEvents = await listAgentEvents(agentKey);
        const toSend = currentEvents.filter(
          (e) => e.syncStatus === 'pending' || (includeFailed && e.syncStatus === 'failed'),
        );

        if (!toSend.length) {
          if (!silentIfEmpty) setNotice('All queued delivery updates are already synchronized.');
          return;
        }

        const payload = toSend.map((e) => ({
          eventId: e.eventId,
          orderId: e.orderId,
          expectedVersion: e.expectedVersion,
          type: e.type,
          reason: e.reason,
          deviceTime: e.deviceTime,
        }));

        const response = await syncAgentEvents(payload);
        const results = Array.isArray(response?.results) ? response.results : [];
        const resultMap = new Map(results.map((r) => [r.eventId, r]));

        let appliedCount = 0;
        let conflictCount = 0;

        for (const evt of toSend) {
          const res = resultMap.get(evt.eventId);
          if (!res) {
            await updateEventStatus(evt.eventId, {
              syncStatus: 'failed',
              errorMessage: 'No confirmation received from server; safe to retry.',
            });
            continue;
          }

          if (res.status === 'applied' || res.status === 'duplicate') {
            appliedCount += 1;
            await updateEventStatus(evt.eventId, {
              syncStatus: 'synced',
              serverVersion: res.serverVersion ?? null,
              errorMessage: res.status === 'duplicate' ? 'Already applied (deduplicated)' : '',
            });
            if (res.order) {
              await updateCachedDeliveryOrder(agentKey, res.order).catch(() => {});
            }
          } else if (res.status === 'conflict') {
            conflictCount += 1;
            await updateEventStatus(evt.eventId, {
              syncStatus: 'conflict',
              serverVersion: res.serverVersion ?? null,
              errorMessage: res.error || 'Version conflict on server.',
            });
            if (res.order) {
              await updateCachedDeliveryOrder(agentKey, res.order).catch(() => {});
            }
          } else {
            conflictCount += 1;
            await updateEventStatus(evt.eventId, {
              syncStatus: 'rejected',
              serverVersion: res.serverVersion ?? null,
              errorMessage: res.error || 'Update rejected by server.',
            });
          }
        }

        await reloadEvents();
        await refreshOrders(day);

        if (conflictCount > 0) {
          setError(
            `${conflictCount} queued update(s) had a conflict or rejection. Review the Sync Queue.`,
          );
        } else if (appliedCount > 0) {
          setNotice(`Synchronized ${appliedCount} delivery update(s) with the server.`);
        }
      } catch (err) {
        const currentEvents = await listAgentEvents(agentKey);
        for (const evt of currentEvents) {
          if (evt.syncStatus === 'pending') {
            await updateEventStatus(evt.eventId, {
              syncStatus: 'failed',
              errorMessage: err.message || 'Sync request failed; safe to retry.',
            });
          }
        }
        await reloadEvents();
        setError(
          `Sync failed (${err.message || 'network unavailable'}). Queued events kept with original event IDs for safe retry.`,
        );
      } finally {
        syncLock.current = false;
        setSyncing(false);
      }
    },
    [agentKey, day, refreshOrders, reloadEvents],
  );

  useEffect(() => {
    refreshOrders(day);
    reloadEvents();
    return () => {
      seq.current += 1;
    };
  }, [day, refreshOrders, reloadEvents]);

  useEffect(() => {
    function handleOnline() {
      setIsOnline(true);
      setNotice('Connection restored. Synchronizing pending offline updates…');
      syncPendingQueue({ includeFailed: true, silentIfEmpty: true });
    }
    function handleOffline() {
      setIsOnline(false);
      setUsingCachedOffline(true);
    }

    window.addEventListener('online', handleOnline);
    window.addEventListener('offline', handleOffline);
    return () => {
      window.removeEventListener('online', handleOnline);
      window.removeEventListener('offline', handleOffline);
    };
  }, [syncPendingQueue]);

  async function queueDeliveryAction(order, type, reason = null) {
    setError('');
    setNotice('');
    try {
      const pendingForOrder = events.filter(
        (e) => e.orderId === order.orderId && (e.syncStatus === 'pending' || e.syncStatus === 'failed'),
      );
      const expectedVersion = Number(order.version || 1) + pendingForOrder.length;

      await enqueueOfflineEvent({
        agentKey,
        orderId: order.orderId,
        orderName: order.name,
        expectedVersion,
        type,
        reason,
      });

      setFailingOrderId(null);
      await reloadEvents();

      if (typeof navigator !== 'undefined' && navigator.onLine === false) {
        setNotice(
          `Queued "${type}" locally (not yet server-confirmed). It will sync automatically when online.`,
        );
        return;
      }

      await syncPendingQueue({ includeFailed: false, silentIfEmpty: true });
    } catch (err) {
      setError(err.message || 'Unable to queue delivery update.');
    }
  }

  async function handleDiscardEvent(eventId) {
    await removeOfflineEvent(eventId);
    await reloadEvents();
    await refreshOrders(day);
  }

  const syncSummary = useMemo(() => {
    return {
      pending: events.filter((e) => e.syncStatus === 'pending').length,
      synced: events.filter((e) => e.syncStatus === 'synced').length,
      attention: events.filter(
        (e) => e.syncStatus === 'conflict' || e.syncStatus === 'rejected' || e.syncStatus === 'failed',
      ).length,
    };
  }, [events]);

  const eventsByOrder = useMemo(() => {
    const map = new Map();
    for (const evt of events) {
      if (!map.has(evt.orderId)) map.set(evt.orderId, []);
      map.get(evt.orderId).push(evt);
    }
    return map;
  }, [events]);

  return (
    <main className="agent-main">
      <div className="agent-status-bar">
        <div className="agent-connectivity">
          <span
            className={`pill ${isOnline ? 'status-delivered' : 'status-failed'}`}
            data-testid="connectivity-badge"
          >
            {isOnline ? 'Online' : 'Offline Mode'}
          </span>
          {usingCachedOffline && (
            <span className="hint">Showing cached deliveries from IndexedDB</span>
          )}
          {dataSource === 'fallback' && isOnline && (
            <span className="hint">Using local fallback backend store</span>
          )}
        </div>

        <div className="sync-summary-bar" aria-label="Sync status summary">
          <span className="pill sync-pending">Pending: {syncSummary.pending}</span>
          <span className="pill sync-synced">Synced: {syncSummary.synced}</span>
          <span className="pill sync-conflict">Needs Attention: {syncSummary.attention}</span>
          <button
            type="button"
            className="secondary btn-sm"
            disabled={syncing || (!syncSummary.pending && !syncSummary.attention)}
            onClick={() => syncPendingQueue({ includeFailed: true })}
          >
            {syncing ? 'Syncing…' : 'Sync Now'}
          </button>
        </div>
      </div>

      <div className="heading">
        <div>
          <p className="eyebrow">DELIVERY AGENT PORTAL · PWA</p>
          <h1>{activeTab === 'offline' ? 'Offline Sync Queue' : 'Assigned Deliveries'}</h1>
          <p>
            Agent: <strong>{user?.username}</strong> · Asia/Kolkata schedule
          </p>
        </div>
        <div className="date">
          <label>
            Delivery date
            <input
              type="date"
              value={day}
              required
              disabled={loading}
              onChange={(e) => e.target.value && setDay(e.target.value)}
            />
          </label>
          <button
            type="button"
            className="secondary"
            disabled={loading}
            onClick={() => refreshOrders(day)}
          >
            {loading ? 'Loading…' : 'Refresh'}
          </button>
        </div>
      </div>

      {error && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
      {notice && (
        <div className="notice" role="status">
          {notice}
        </div>
      )}

      {activeTab === 'offline' ? (
        <section className="panel">
          <div className="section-head">
            <div>
              <h2>Synchronization Queue ({events.length})</h2>
              <p className="hint">
                Events are stored in scoped IndexedDB with <code>crypto.randomUUID()</code> IDs and
                cleared automatically on logout.
              </p>
            </div>
            <button
              type="button"
              disabled={syncing || (!syncSummary.pending && !syncSummary.attention)}
              onClick={() => syncPendingQueue({ includeFailed: true })}
            >
              {syncing ? 'Syncing…' : 'Retry & Sync All'}
            </button>
          </div>

          {!events.length ? (
            <div className="empty-state">
              <p>No offline or synchronized events recorded in this session.</p>
            </div>
          ) : (
            <div className="sync-event-list">
              {events.map((evt) => (
                <article key={evt.eventId} className="sync-event-card">
                  <div className="sync-event-head">
                    <div>
                      <strong>
                        {evt.orderName} · Action: {evt.type}
                      </strong>
                      {evt.reason && <small>Reason: {evt.reason}</small>}
                      <small>
                        Event ID: <code>{evt.eventId}</code> · Expected v{evt.expectedVersion} ·{' '}
                        {evt.deviceTime}
                      </small>
                    </div>
                    <span className={`pill sync-${evt.syncStatus}`}>{evt.syncStatus}</span>
                  </div>

                  {evt.errorMessage && <p className="sync-error-note">{evt.errorMessage}</p>}

                  {(evt.syncStatus === 'failed' ||
                    evt.syncStatus === 'conflict' ||
                    evt.syncStatus === 'rejected') && (
                    <div className="row-actions">
                      {evt.syncStatus === 'failed' && (
                        <button
                          type="button"
                          className="btn-sm"
                          disabled={syncing}
                          onClick={() => syncPendingQueue({ includeFailed: true })}
                        >
                          Safe Retry
                        </button>
                      )}
                      <button
                        type="button"
                        className="secondary btn-sm"
                        disabled={syncing}
                        onClick={() => handleDiscardEvent(evt.eventId)}
                      >
                        Refresh &amp; Dismiss
                      </button>
                    </div>
                  )}
                </article>
              ))}
            </div>
          )}
        </section>
      ) : (
        <section>
          {loading && !items.length ? (
            <div className="panel" role="status">
              Loading assigned deliveries…
            </div>
          ) : !items.length ? (
            <div className="panel empty-state">
              <p>No deliveries assigned to {agentKey} for {day}.</p>
            </div>
          ) : (
            <div className="agent-cards-grid">
              {items.map((order) => {
                const orderEvents = eventsByOrder.get(order.orderId) || [];
                const activeLocalEvents = orderEvents.filter(
                  (e) => e.syncStatus !== 'synced',
                );
                const latestLocal = activeLocalEvents[activeLocalEvents.length - 1] || null;
                const riskLevel = normalizeRiskLevel(order.risk);
                const isDeliveredServer = order.status === 'delivered';
                const pendingDispatch = activeLocalEvents.some((e) => e.type === 'dispatched');
                const pendingFinal = activeLocalEvents.some(
                  (e) => e.type === 'delivered' || e.type === 'failed',
                );

                return (
                  <article key={order.orderId} className="panel agent-order-card">
                    <div className="agent-card-top">
                      <div>
                        <span className="slot-chip">{order.slotStart} IST</span>
                        <h2>{order.name}</h2>
                        <p className="address-line">{order.address}</p>
                        <small>
                          Server version v{order.version} · Visibility:{' '}
                          {formatVisibility(order.visibilityM)}
                        </small>
                      </div>
                      <div className="agent-badges">
                        <span className={`pill status-${order.status}`}>
                          Server: {order.status}
                        </span>
                        <span className={`pill risk-${riskLevel}`}>
                          Risk: {riskLevel}
                          {order.riskScore !== null && order.riskScore !== undefined
                            ? ` · ${order.riskScore}`
                            : ''}
                        </span>
                      </div>
                    </div>

                    {latestLocal && (
                      <div
                        className={`unsynced-banner sync-${latestLocal.syncStatus}`}
                        role="status"
                      >
                        <strong>
                          Local queued action ({latestLocal.type}) — {latestLocal.syncStatus}
                        </strong>
                        <span>
                          Not yet server-confirmed.
                          {latestLocal.errorMessage ? ` ${latestLocal.errorMessage}` : ''}
                        </span>
                      </div>
                    )}

                    <div className="agent-actions">
                      <button
                        type="button"
                        className="secondary"
                        disabled={
                          syncing ||
                          isDeliveredServer ||
                          order.status === 'dispatched' ||
                          pendingDispatch ||
                          pendingFinal
                        }
                        onClick={() => queueDeliveryAction(order, 'dispatched')}
                      >
                        Mark Dispatched
                      </button>

                      <button
                        type="button"
                        disabled={syncing || isDeliveredServer || pendingFinal}
                        onClick={() => queueDeliveryAction(order, 'delivered')}
                      >
                        Mark Delivered
                      </button>

                      <button
                        type="button"
                        className="danger-btn"
                        disabled={syncing || isDeliveredServer || pendingFinal}
                        onClick={() => {
                          setFailingOrderId(
                            failingOrderId === order.orderId ? null : order.orderId,
                          );
                          setFailureReason(FAILURE_REASONS[0].value);
                        }}
                      >
                        Report Failed
                      </button>
                    </div>

                    {failingOrderId === order.orderId && (
                      <form
                        className="failure-reason-box"
                        onSubmit={(e) => {
                          e.preventDefault();
                          queueDeliveryAction(order, 'failed', failureReason);
                        }}
                      >
                        <label>
                          Select failure reason
                          <select
                            aria-label="Failure reason"
                            value={failureReason}
                            onChange={(e) => setFailureReason(e.target.value)}
                          >
                            {FAILURE_REASONS.map((r) => (
                              <option key={r.value} value={r.value}>
                                {r.label}
                              </option>
                            ))}
                          </select>
                        </label>
                        <div className="row-actions">
                          <button type="submit" className="danger-btn" disabled={syncing}>
                            Confirm Failure
                          </button>
                          <button
                            type="button"
                            className="secondary"
                            onClick={() => setFailingOrderId(null)}
                          >
                            Cancel
                          </button>
                        </div>
                      </form>
                    )}
                  </article>
                );
              })}
            </div>
          )}
        </section>
      )}
    </main>
  );
}
