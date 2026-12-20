import { appConfig } from '../config';
import {
  clearStoredAuth,
  getStoredToken,
  login,
  registerAuthDataSourceCallback,
  session,
  signOut,
} from './authAdapter';
import {
  FallbackHttpError,
  assignOrderFallback,
  createOrderFallback,
  generateRescheduleLinkFallback,
  getOrderFallback,
  getReschedulePortalFallback,
  getWeatherFallback,
  importOrdersFallback,
  listAgentOrdersFallback,
  listAgentsFallback,
  listNotificationsFallback,
  listOrdersFallback,
  planRouteFallback,
  replayDlqFallback,
  resetFallbackStore,
  simulateFogFallback,
  submitRescheduleFallback,
  syncAgentEventsFallback,
  triggerDemoFailureFallback,
} from './localFallbackStore';

export class ApiError extends Error {
  constructor(message, status = 500, rows = [], code = null) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.rows = rows;
    this.code = code;
  }
}

let currentSource = 'api'; // 'api' | 'fallback'
const listeners = new Set();

function setDataSource(nextSource) {
  if (currentSource !== nextSource) {
    currentSource = nextSource;
    listeners.forEach((fn) => fn(currentSource));
  }
}

registerAuthDataSourceCallback(setDataSource);

export function getDataSource() {
  return currentSource;
}

export function subscribeDataSource(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function classifyRescheduleErrorCode(status, message, explicitCode) {
  if (explicitCode) return explicitCode;
  const msg = String(message || '').toLowerCase();
  if (status === 410 || msg.includes('expired')) return 'expired';
  if (status === 401 || status === 403 || status === 404 || msg.includes('invalid') || msg.includes('used')) {
    return 'invalid';
  }
  if (status === 409 && (msg.includes('full') || msg.includes('capacity'))) return 'full_slot';
  if (status === 409) return 'conflict';
  if (status === 400) return 'validation';
  return 'error';
}

function formatErrorPayload(data, status, fallbackCode = null) {
  const baseMsg = data?.error || data?.detail || data?.message || `Request failed (${status})`;
  const rows = Array.isArray(data?.rows) ? data.rows : [];
  const fullMessage = [baseMsg, ...rows.map((row) => `Row ${row.row}: ${row.error}`)].join('\n');
  const code = fallbackCode || data?.code || null;
  return new ApiError(fullMessage, status, rows, code);
}

function isProxyOrNetworkFailure(res, contentType) {
  return (res.status === 502 || res.status === 503 || res.status === 504) && !contentType.includes('application/json');
}

export function normalizeOrdersResponse(data) {
  const items = Array.isArray(data?.items) ? data.items : Array.isArray(data) ? data : [];
  const countsObj = data?.counts || {};
  return {
    items,
    riskProvider: data?.riskProvider || data?.provider || data?.riskEngine || null,
    counts: {
      total: countsObj.total ?? items.length,
      pending: countsObj.pending ?? items.filter((x) => x.status === 'pending').length,
      delivered: countsObj.delivered ?? items.filter((x) => x.status === 'delivered').length,
      failed: countsObj.failed ?? items.filter((x) => x.status === 'failed').length,
      rescheduled:
        countsObj.rescheduled ??
        items.filter((x) => Boolean(x.rescheduledAt) || x.status === 'rescheduled').length,
    },
  };
}

export function normalizeWeatherResponse(data) {
  const forecasts = Array.isArray(data?.forecasts)
    ? data.forecasts
    : Array.isArray(data?.items)
      ? data.items
      : [];
  const primary = forecasts[0] || {};
  const anySimulated = forecasts.some((f) => f?.isSimulated || f?.source === 'simulated');
  const resolvedSource =
    data?.source || (anySimulated ? 'simulated' : primary.source) || 'missing';
  const riskProvider = data?.riskProvider || data?.provider || data?.engine || null;
  const lambdaFunctionName =
    data?.lambdaFunctionName ||
    data?.functionName ||
    (riskProvider && typeof riskProvider === 'object' ? riskProvider.functionName : null) ||
    null;

  return {
    date: data?.date || null,
    riskProvider,
    lambdaFunctionName,
    source: resolvedSource,
    visibilityM: data?.visibilityM ?? primary.visibilityM ?? null,
    fetchedAt: data?.fetchedAt ?? primary.fetchedAt ?? null,
    isStale: Boolean(data?.isStale ?? primary.isStale),
    forecasts,
    activeOverrides: Array.isArray(data?.activeOverrides)
      ? data.activeOverrides
      : forecasts.filter((f) => f?.isSimulated || f?.source === 'simulated'),
  };
}

export function normalizeReschedulePortal(data) {
  const rawSlots = Array.isArray(data?.recommendedSlots)
    ? data.recommendedSlots
    : Array.isArray(data?.recommendations)
      ? data.recommendations
      : [];

  const recommendedSlots = rawSlots.map((slot) => ({
    ...slot,
    reasons: Array.isArray(slot.reasons)
      ? slot.reasons
      : slot.reason
        ? [slot.reason]
        : [],
  }));

  return {
    ...data,
    tokenExpiry: data?.tokenExpiry || data?.tokenExpiresAt || null,
    recommendedSlots,
  };
}

export function normalizeNotificationsResponse(data) {
  const rawItems = Array.isArray(data?.items) ? data.items : Array.isArray(data) ? data : [];
  const items = rawItems.map((item) => ({
    ...item,
    notificationId: item.notificationId || item.id,
    status: item.status || item.deliveryStatus || 'pending',
    risk: item.risk ?? item.payload?.risk ?? null,
    nextRetryAt: item.nextRetryAt || item.nextAttemptAt || null,
    messageId: item.messageId || item.sqsMessageId || null,
    isDemoFailure: Boolean(item.isDemoFailure ?? item.forceFail),
  }));

  const dlqItems = Array.isArray(data?.dlqItems) ? data.dlqItems : [];
  const rawDlq = data?.dlqMetrics || data?.dlq || data?.awsMetrics || null;
  const dlqMetrics =
    rawDlq && typeof rawDlq === 'object'
      ? {
          dlqName: rawDlq.dlqName || rawDlq.queueName || (data?.isAws ? 'Amazon SQS DLQ' : null),
          approximateNumberOfMessages:
            rawDlq.approximateNumberOfMessages ??
            rawDlq.dlqVisible ??
            rawDlq.dlqCount ??
            rawDlq.messageCount ??
            null,
          approximateNumberOfMessagesNotVisible:
            rawDlq.approximateNumberOfMessagesNotVisible ??
            rawDlq.queueInFlight ??
            rawDlq.inFlightCount ??
            null,
          mainQueueDepth:
            rawDlq.mainQueueDepth ?? rawDlq.queueVisible ?? rawDlq.queueDepth ?? null,
          alarmState: rawDlq.alarmState || rawDlq.dlqAlarmState || null,
          alarmName: rawDlq.alarmName || null,
          alarmReason: rawDlq.dlqAlarmReason || null,
          source: rawDlq.source || null,
        }
      : null;

  return {
    provider: data?.provider || data?.notificationProvider || null,
    isAws: Boolean(data?.isAws),
    allowDemoForcedFailure: data?.allowDemoForcedFailure,
    awsMetricsNote: data?.awsMetricsNote || null,
    queueName: data?.queueName || null,
    snsTopicName: data?.snsTopicName || null,
    dlqItems,
    dlqMetrics,
    items,
  };
}

export function normalizeRouteResponse(data) {
  const rawStops = Array.isArray(data?.stops)
    ? data.stops
    : Array.isArray(data?.orderedStops)
      ? data.orderedStops
      : [];

  const stops = rawStops.map((s, idx) => ({
    ...s,
    sequence: s.sequence ?? idx + 1,
    fogDelayMinutes: s.fogDelayMinutes ?? s.estimatedFogDelayMinutes ?? 0,
    warning: s.warning ?? s.lateRiskWarning ?? null,
  }));

  const isRoadRoute =
    typeof data?.isRoadRoute === 'boolean'
      ? data.isRoadRoute
      : data?.distanceType === 'road_network_matrix' || Boolean(data?.isAws);

  const distanceProvider =
    data?.distanceProvider ||
    data?.provider ||
    (isRoadRoute ? 'Amazon Location Service travel distance' : 'Haversine straight-line distance');

  return {
    date: data?.date || null,
    agentId: data?.agentId || null,
    agentUsername: data?.agentUsername || null,
    depot: data?.depot || null,
    stops,
    distanceKm: Number(data?.distanceKm ?? data?.totalDistanceKm ?? 0),
    estimatedMinutes:
      data?.estimatedMinutes ?? data?.estimatedTotalMinutes ?? null,
    source: data?.source || null,
    distanceProvider,
    isRoadRoute,
    etaDisclaimer: data?.etaDisclaimer || null,
    routeGeometry: Array.isArray(data?.routeGeometry) ? data.routeGeometry : null,
    warnings: Array.isArray(data?.warnings) ? data.warnings : [],
  };
}

const SYNC_TYPE_TO_ACTION = {
  dispatched: 'dispatch',
  dispatch: 'dispatch',
  delivered: 'deliver',
  deliver: 'deliver',
  failed: 'fail',
  fail: 'fail',
};

export function createOrdersAdapter(getSessionFn) {
  async function requestApi(path, options = {}, { publicRequest = false } = {}) {
    const headers = {
      'Content-Type': 'application/json',
      ...options.headers,
    };

    if (!publicRequest) {
      const token = getStoredToken();
      const user = token ? { token } : await getSessionFn();
      if (!user?.token) throw new ApiError('Please sign in again.', 401);
      headers.Authorization = `Bearer ${user.token}`;
    }

    let res;
    try {
      res = await fetch(`${appConfig.apiBase}${path}`, {
        ...options,
        headers,
      });
    } catch {
      throw new TypeError('BACKEND_UNREACHABLE');
    }

    const contentType = res.headers.get('content-type') || '';
    if (isProxyOrNetworkFailure(res, contentType)) {
      throw new TypeError('BACKEND_UNREACHABLE');
    }

    const data = await res.json().catch(() => ({}));
    if (!publicRequest && res.status === 401) {
      clearStoredAuth();
    }
    if (!res.ok) {
      throw formatErrorPayload(data, res.status);
    }

    setDataSource('api');
    return data;
  }

  async function withFallback(apiCall, fallbackCall, { ownerOnly = true, publicRequest = false } = {}) {
    try {
      return await apiCall();
    } catch (err) {
      const unreachable = err instanceof TypeError && err.message === 'BACKEND_UNREACHABLE';
      if (!unreachable || appConfig.dataMode !== 'hybrid') {
        if (unreachable) {
          throw new ApiError('FastAPI backend at http://localhost:8000 is unreachable.', 503);
        }
        throw err;
      }

      let user = null;
      if (!publicRequest) {
        user = await getSessionFn();
        if (!user) throw new ApiError('Please sign in again.', 401);
        if (ownerOnly && user.role !== 'owner') {
          throw new ApiError('Owner access required', 403);
        }
      }

      setDataSource('fallback');
      try {
        return await fallbackCall(user);
      } catch (fbErr) {
        if (fbErr instanceof FallbackHttpError) {
          throw formatErrorPayload({ error: fbErr.message, rows: fbErr.rows }, fbErr.status, fbErr.code);
        }
        throw fbErr;
      }
    }
  }

  return {
    listOrders: async (day, options = {}) => {
      const raw = await withFallback(
        () => requestApi(`/orders?date=${encodeURIComponent(day)}`),
        () => listOrdersFallback(day),
        { ownerOnly: options.ownerOnly ?? false },
      );
      return normalizeOrdersResponse(raw);
    },
    getOrder: (id) =>
      withFallback(
        () => requestApi(`/orders/${encodeURIComponent(id)}`),
        () => getOrderFallback(id),
        { ownerOnly: false },
      ),
    createOrder: (payload, idempotencyKey) => {
      const headers = idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : {};
      return withFallback(
        () => requestApi('/orders', { method: 'POST', headers, body: JSON.stringify(payload) }),
        (user) => createOrderFallback(payload, user.username, idempotencyKey),
      );
    },
    importOrders: (csv, sample, idempotencyKey) => {
      const headers = idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : {};
      return withFallback(
        () =>
          requestApi('/orders/import', {
            method: 'POST',
            headers,
            body: JSON.stringify({ csv, sample }),
          }),
        (user) => importOrdersFallback(csv, sample, user.username, idempotencyKey),
      );
    },
    getWeather: async ({ date, locationCell, hour } = {}) => {
      const params = new URLSearchParams();
      if (date) params.set('date', date);
      if (locationCell && locationCell !== 'ALL') params.set('locationCell', locationCell);
      if (hour && hour !== 'ALL') params.set('hour', hour);
      const qs = params.toString() ? `?${params.toString()}` : '';
      const raw = await withFallback(
        () => requestApi(`/weather${qs}`),
        () => getWeatherFallback({ date, locationCell, hour }),
      );
      return normalizeWeatherResponse(raw);
    },
    refreshWeather: (date) => {
      const qs = date ? `?date=${encodeURIComponent(date)}` : '';
      return withFallback(
        () => requestApi(`/weather/refresh${qs}`, { method: 'POST', body: '{}' }),
        () => getWeatherFallback({ date }),
      );
    },
    simulateFog: ({ date, locationCell, hour, slotStart, visibilityM, clear = false } = {}) => {
      const body = {
        ...(date ? { date } : {}),
        ...(locationCell && locationCell !== 'ALL' ? { locationCell } : {}),
        ...(hour && hour !== 'ALL' ? { hour } : {}),
        ...(slotStart && slotStart !== 'ALL' ? { slotStart } : {}),
        ...(clear ? { clear: true } : { visibilityM: Number(visibilityM), clear: false }),
      };
      return withFallback(
        () => requestApi('/simulate', { method: 'POST', body: JSON.stringify(body) }),
        () => simulateFogFallback({ date, locationCell, hour, visibilityM, clear }),
      );
    },
    generateRescheduleLink: (orderId) =>
      withFallback(
        () => requestApi(`/orders/${encodeURIComponent(orderId)}/reschedule-link`, { method: 'POST', body: '{}' }),
        () => generateRescheduleLinkFallback(orderId),
      ),
    getReschedulePortal: async (orderId, token) => {
      const raw = await withFallback(
        () =>
          requestApi(
            `/reschedule/${encodeURIComponent(orderId)}?token=${encodeURIComponent(token)}`,
            { method: 'GET' },
            { publicRequest: true },
          ),
        () => getReschedulePortalFallback(orderId, token),
        { publicRequest: true },
      );
      return normalizeReschedulePortal(raw);
    },
    submitReschedule: async (orderId, payload) => {
      const normalizedBody = {
        ...payload,
        ...(payload.date && !payload.newDate ? { newDate: payload.date } : {}),
        ...(payload.slotStart && !payload.newSlotStart ? { newSlotStart: payload.slotStart } : {}),
      };
      const raw = await withFallback(
        () =>
          requestApi(
            `/reschedule/${encodeURIComponent(orderId)}`,
            { method: 'POST', body: JSON.stringify(normalizedBody) },
            { publicRequest: true },
          ),
        () => submitRescheduleFallback(orderId, payload),
        { publicRequest: true },
      );
      if (raw?.order && typeof raw.order === 'object') {
        return {
          ok: true,
          action: raw.action,
          ...raw.order,
          riskExecution: raw.riskExecution,
        };
      }
      return raw;
    },
    listAgents: () =>
      withFallback(
        () => requestApi('/agents'),
        () => listAgentsFallback(),
      ),
    assignOrder: (orderId, { agentId, agentUsername } = {}) =>
      withFallback(
        () =>
          requestApi(`/orders/${encodeURIComponent(orderId)}/assign`, {
            method: 'POST',
            body: JSON.stringify({
              ...(agentId ? { agentId } : {}),
              ...(agentUsername ? { agentUsername } : {}),
            }),
          }),
        () => assignOrderFallback(orderId, { agentId, agentUsername }),
      ),
    listAgentOrders: async (day) => {
      const raw = await withFallback(
        () => requestApi(`/agent/orders?date=${encodeURIComponent(day)}`),
        (user) => listAgentOrdersFallback(day, user.username),
        { ownerOnly: false },
      );
      return normalizeOrdersResponse(raw);
    },
    syncAgentEvents: async (events) => {
      const wireEvents = (events || []).map((e) => ({
        ...e,
        action: e.action || SYNC_TYPE_TO_ACTION[String(e.type || '').toLowerCase()] || e.type,
      }));
      const callSync = async () => {
        const res = await requestApi('/sync', {
          method: 'POST',
          body: JSON.stringify({ events: wireEvents }),
        });
        return {
          ...res,
          results: (res?.results || []).map((r) => ({
            ...r,
            status: r.status || r.outcome,
            serverVersion: r.serverVersion ?? r.currentVersion ?? null,
          })),
        };
      };

      // Never silently fall back to mock store if orders came from the live backend:
      // surface network errors so queued IndexedDB events remain safe to retry with the same eventId.
      if (currentSource === 'api') {
        try {
          return await callSync();
        } catch (err) {
          if (err instanceof TypeError && err.message === 'BACKEND_UNREACHABLE') {
            throw new ApiError('Server unreachable during sync; queued events preserved for retry.', 503);
          }
          throw err;
        }
      }
      return withFallback(
        callSync,
        (user) => syncAgentEventsFallback(events, user.username),
        { ownerOnly: false },
      );
    },
    listNotifications: async ({ date } = {}) => {
      const qs = date ? `?date=${encodeURIComponent(date)}` : '';
      const raw = await withFallback(
        () => requestApi(`/notifications${qs}`),
        () => listNotificationsFallback({ date }),
      );
      return normalizeNotificationsResponse(raw);
    },
    triggerDemoNotificationFailure: ({ date, orderId } = {}) =>
      withFallback(
        async () => {
          try {
            const res = await requestApi('/notifications/test', {
              method: 'POST',
              body: JSON.stringify({
                eventType: 'high_risk_detected',
                ...(orderId ? { orderId } : {}),
                forceFail: true,
              }),
            });
            await requestApi('/notifications/process', { method: 'POST', body: '{}' }).catch(() => {});
            return res;
          } catch (err) {
            if (err instanceof ApiError && err.status === 404) {
              return requestApi('/notifications/test-failure', {
                method: 'POST',
                body: JSON.stringify({ ...(date ? { date } : {}), ...(orderId ? { orderId } : {}) }),
              });
            }
            throw err;
          }
        },
        () => triggerDemoFailureFallback({ date, orderId }),
      ),
    replayDlqNotifications: ({ date, dlqIds = [] } = {}) =>
      withFallback(
        async () => {
          if (Array.isArray(dlqIds) && dlqIds.length > 0) {
            let replayed = 0;
            for (const dlqId of dlqIds) {
              await requestApi(`/notifications/dlq/${encodeURIComponent(dlqId)}/replay`, {
                method: 'POST',
                body: '{}',
              });
              replayed += 1;
            }
            await requestApi('/notifications/process', { method: 'POST', body: '{}' }).catch(() => {});
            return { ok: true, replayed };
          }
          try {
            return await requestApi('/notifications/replay-dlq', {
              method: 'POST',
              body: JSON.stringify({ ...(date ? { date } : {}) }),
            });
          } catch (err) {
            if (err instanceof ApiError && err.status === 404) {
              return requestApi('/notifications/process', { method: 'POST', body: '{}' });
            }
            throw err;
          }
        },
        () => replayDlqFallback({ date }),
      ),
    planRoute: async ({ date, agentId } = {}) => {
      const isUuid =
        typeof agentId === 'string' &&
        /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(agentId);
      const bodyPayload = {
        date,
        ...(agentId && agentId !== 'ALL'
          ? isUuid
            ? { agentId }
            : { agentUsername: agentId }
          : { agentUsername: 'agent-demo' }),
      };
      const raw = await withFallback(
        () =>
          requestApi('/routes/plan', {
            method: 'POST',
            body: JSON.stringify(bodyPayload),
          }),
        async () => {
          const route = planRouteFallback({ date, agentId });
          if (route.stops.length || !agentId || agentId === 'ALL') return route;

          // Hybrid deployments can expose real orders but an older/missing
          // route endpoint. Build the same local estimate from those orders.
          const orders = await requestApi(`/orders?date=${encodeURIComponent(date)}`);
          const items = Array.isArray(orders?.items) ? orders.items : [];
          const deliveries = items
            .filter((order) =>
              order.agentId === agentId &&
              !['delivered', 'cancelled'].includes(String(order.status || '').toLowerCase()),
            )
            .map((order) => ({ ...order, agentId }));
          if (!deliveries.length) return route;

          // Reuse the established distance/slot algorithm with the live rows.
          return planRouteFallback({ date, agentId, orders: deliveries });
        },
      );
      return normalizeRouteResponse(raw);
    },
    probeBackend: async () => {
      try {
        const token = getStoredToken();
        const res = await fetch(`${appConfig.apiBase}/auth/me`, {
          headers: token ? { Authorization: `Bearer ${token}` } : {},
        });
        const contentType = res.headers.get('content-type') || '';
        if (!isProxyOrNetworkFailure(res, contentType) && res.status !== 404) {
          setDataSource('api');
          return true;
        }
      } catch {
        // Backend still offline
      }
      return false;
    },
    resetLocalFallback: (options) => {
      resetFallbackStore(options);
    },
  };
}

export const defaultOrdersAdapter = createOrdersAdapter(() => session());
export { login, signOut, session };
