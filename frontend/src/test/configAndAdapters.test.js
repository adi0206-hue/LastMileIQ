import { beforeEach, describe, expect, it, vi } from 'vitest';
import { readConfig } from '../config';
import { authApi } from '../api';
import {
  FallbackHttpError,
  createOrderFallback,
  generateRescheduleLinkFallback,
  getOrderFallback,
  getReschedulePortalFallback,
  getWeatherFallback,
  importOrdersFallback,
  listOrdersFallback,
  planRouteFallback,
  resetFallbackStore,
  scoreOrderWithForecast,
  simulateFogFallback,
  submitRescheduleFallback,
  todayIST,
} from '../adapters/localFallbackStore';
import {
  createOrdersAdapter,
  getDataSource,
  normalizeNotificationsResponse,
  normalizeReschedulePortal,
  normalizeRouteResponse,
  normalizeWeatherResponse,
} from '../adapters/ordersAdapter';
import {
  classifyForecastState,
  computeNotificationCounts,
  computeRiskCounts,
  formatVisibility,
  normalizeDistanceProvider,
  normalizeNotificationProvider,
  normalizeNotificationStatus,
  normalizeRiskProvider,
} from '../utils/weatherFormat';
import { IdempotencyKeyTracker } from '../utils/idempotency';

const SAMPLE_ORDER = {
  name: 'Sample A',
  contact: '0000000001',
  address: 'Demo address',
  lat: 27.17,
  lng: 78.01,
  date: '2026-12-20',
  slotStart: '09:00',
  sample: true,
};

describe('readConfig', () => {
  it('always uses relative /api with zero AWS/Cognito environment variables', () => {
    const cfg = readConfig({});
    expect(cfg.apiBase).toBe('/api');
    expect(cfg.dataMode).toBe('hybrid');
  });

  it('points at the deployed API Gateway URL when VITE_API_BASE_URL is set', () => {
    const cfg = readConfig({ VITE_API_BASE_URL: 'https://abc123.execute-api.ap-south-1.amazonaws.com/' });
    expect(cfg.apiBase).toBe('https://abc123.execute-api.ap-south-1.amazonaws.com/api');
    expect(cfg.apiOrigin).toBe('https://abc123.execute-api.ap-south-1.amazonaws.com');
    expect(cfg.showDemoLogin).toBe(true);
  });

  it('can hide the local demo quick sign-in buttons for real Cognito deployments', () => {
    expect(readConfig({ VITE_SHOW_DEMO_LOGIN: 'false' }).showDemoLogin).toBe(false);
  });

  it('supports api-only mode when explicitly configured', () => {
    const cfg = readConfig({ VITE_DATA_MODE: 'api-only' });
    expect(cfg.apiBase).toBe('/api');
    expect(cfg.dataMode).toBe('api-only');
  });
});

describe('weatherFormat utilities', () => {
  it('normalizes risk providers honestly and forces Local fallback when offline', () => {
    expect(normalizeRiskProvider('aws_lambda', 'api').label).toBe('AWS Lambda');
    expect(normalizeRiskProvider('AWS Lambda', 'api').label).toBe('AWS Lambda');
    expect(normalizeRiskProvider('local_risk_engine', 'api').label).toBe('Local risk engine');
    expect(normalizeRiskProvider('local_fallback', 'api').label).toBe('Local fallback');
    expect(normalizeRiskProvider('aws_lambda', 'fallback').label).toBe('Local fallback');
  });

  it('distinguishes live weather, simulated weather, stale forecast, and missing forecast', () => {
    const now = Date.parse('2026-12-20T09:00:00Z');
    const fresh = '2026-12-20T08:45:00Z';
    const old = '2026-12-20T06:00:00Z';

    expect(classifyForecastState({ source: 'live', fetchedAt: fresh }, now).kind).toBe('live');
    expect(classifyForecastState({ source: 'simulated', fetchedAt: fresh }, now).kind).toBe('simulated');
    expect(classifyForecastState({ source: 'live', fetchedAt: old }, now).kind).toBe('stale');
    expect(classifyForecastState({ source: 'live', fetchedAt: fresh, isStale: true }, now).kind).toBe('stale');
    expect(classifyForecastState({ source: 'missing', fetchedAt: null }, now).kind).toBe('unknown');
  });

  it('computes risk counts and never treats missing/unknown as low', () => {
    const counts = computeRiskCounts([
      { risk: 'high' },
      { risk: 'medium' },
      { risk: 'low' },
      { risk: 'unknown' },
      { risk: null },
      {},
    ]);
    expect(counts).toEqual({ high: 1, medium: 1, low: 1, unknown: 3 });
    expect(formatVisibility(150)).toBe('150 m');
    expect(formatVisibility(null)).toBe('Unknown');
  });

  it('normalizes notification providers, statuses, and idempotency tracker reuse', () => {
    expect(normalizeNotificationProvider('aws_sqs_sns', 'api').label).toBe('Amazon SQS and SNS');
    expect(normalizeNotificationProvider('Amazon SQS and SNS', 'api').label).toBe('Amazon SQS and SNS');
    expect(normalizeNotificationProvider('local_simulation', 'api').label).toBe('Local simulation');
    expect(normalizeNotificationProvider('aws_sqs_sns', 'fallback').label).toBe('Local simulation');

    expect(normalizeNotificationStatus('sent')).toBe('successful');
    expect(normalizeNotificationStatus('dlq')).toBe('failed');
    expect(
      computeNotificationCounts([
        { status: 'pending' },
        { status: 'processing' },
        { status: 'sent' },
        { status: 'retrying' },
        { status: 'dlq' },
      ]),
    ).toEqual({ pending: 1, processing: 1, successful: 1, retrying: 1, failed: 1 });

    const tracker = new IdempotencyKeyTracker();
    const first = tracker.getKeyFor({ name: 'A', slotStart: '09:00' });
    const retry = tracker.getKeyFor({ slotStart: '09:00', name: 'A' });
    expect(first.reused).toBe(false);
    expect(retry.reused).toBe(true);
    expect(retry.key).toBe(first.key);

    const changed = tracker.getKeyFor({ name: 'B', slotStart: '09:00' });
    expect(changed.reused).toBe(false);
    expect(changed.key).not.toBe(first.key);
  });

  it('distinguishes Haversine straight-line distance from Amazon Location Service travel distance', () => {
    const als = normalizeDistanceProvider('Amazon Location Service travel distance', 'amazon_location', 'api');
    expect(als.isRoadRoute).toBe(true);
    expect(als.label).toBe('Amazon Location Service travel distance');

    const hav = normalizeDistanceProvider('Haversine straight-line distance', 'haversine_fallback', 'api');
    expect(hav.isRoadRoute).toBe(false);
    expect(hav.label).toBe('Haversine straight-line distance');

    const offlineHav = normalizeDistanceProvider('Amazon Location Service', 'amazon_location', 'fallback');
    expect(offlineHav.isRoadRoute).toBe(false);
    expect(offlineHav.label).toBe('Haversine straight-line distance');
  });
});

describe('authApi (/api/auth/*)', () => {
  it('calls POST /api/auth/login, GET /api/auth/me, and POST /api/auth/logout', async () => {
    const fetchSpy = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            access_token: 'jwt-owner-123',
            user: { username: 'owner-demo', role: 'owner' },
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ username: 'owner-demo', role: 'owner' }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        }),
      );

    const user = await authApi.login('owner-demo', 'secret');
    expect(user.role).toBe('owner');
    expect(fetchSpy).toHaveBeenNthCalledWith(
      1,
      '/api/auth/login',
      expect.objectContaining({ method: 'POST' }),
    );

    const me = await authApi.me();
    expect(me.username).toBe('owner-demo');
    expect(fetchSpy).toHaveBeenNthCalledWith(
      2,
      '/api/auth/me',
      expect.objectContaining({
        headers: { Authorization: 'Bearer jwt-owner-123' },
      }),
    );

    await authApi.logout();
    expect(fetchSpy).toHaveBeenNthCalledWith(
      3,
      '/api/auth/logout',
      expect.objectContaining({
        method: 'POST',
        headers: { Authorization: 'Bearer jwt-owner-123' },
      }),
    );
    expect(await authApi.me()).toBeNull();
  });
});

describe('localFallbackStore', () => {
  beforeEach(() => {
    resetFallbackStore({ clearOnly: true });
  });

  it('seeds explicitly labelled mock orders covering high, medium, low, and unknown risk', () => {
    resetFallbackStore({ clearOnly: false });
    const list = listOrdersFallback(todayIST());
    expect(list.counts).toEqual({ total: 4, pending: 2, delivered: 1, failed: 1, rescheduled: 0 });
    expect(computeRiskCounts(list.items)).toEqual({ high: 1, medium: 1, low: 1, unknown: 1 });
    expect(list.items.every((o) => o.isMock)).toBe(true);
    expect(list.riskProvider).toBe('Local fallback');
  });

  it('scores boundary visibilities (199/200/500/501) and caps total at 100', () => {
    const base = {
      orderId: 'o1',
      failedAttempts: 0,
      customerConfirmed: true,
      incompleteAddress: false,
    };
    expect(scoreOrderWithForecast(base, null).risk).toBe('unknown');
    expect(scoreOrderWithForecast(base, { visibilityM: 199 }).riskScore).toBe(60);
    expect(scoreOrderWithForecast(base, { visibilityM: 200 }).riskScore).toBe(35);
    expect(scoreOrderWithForecast(base, { visibilityM: 500 }).riskScore).toBe(35);
    expect(scoreOrderWithForecast(base, { visibilityM: 501 }).riskScore).toBe(0);

    const maxed = scoreOrderWithForecast(
      {
        orderId: 'o2',
        failedAttempts: 5,
        customerConfirmed: false,
        incompleteAddress: true,
      },
      { visibilityM: 100 },
    );
    expect(maxed.riskScore).toBe(100);
    expect(maxed.risk).toBe('high');
  });

  it('simulates fog and restores live weather on clear', () => {
    resetFallbackStore({ clearOnly: false });
    const today = todayIST();
    const sim = simulateFogFallback({ date: today, visibilityM: 120, clear: false });
    expect(sim.updatedOrders).toBe(4);
    expect(sim.riskProvider).toBe('Local fallback');

    const afterSim = listOrdersFallback(today);
    expect(afterSim.items.every((o) => o.risk === 'high')).toBe(true);
    expect(afterSim.items.every((o) => o.forecastSource === 'simulated')).toBe(true);

    const weatherDuringSim = getWeatherFallback({ date: today });
    expect(weatherDuringSim.source).toBe('simulated');

    simulateFogFallback({ date: today, clear: true });
    const afterClear = listOrdersFallback(today);
    const unknownOrder = afterClear.items.find((o) => o.orderId === 'mock-ord-104');
    expect(unknownOrder.risk).toBe('unknown');
  });

  it('creates, lists, and retrieves orders with Phase 1 defaults', () => {
    const created = createOrderFallback(SAMPLE_ORDER, 'owner-demo');
    expect(created.status).toBe('pending');
    expect(created.risk).toBe('unknown');
    expect(created.version).toBe(1);
    expect(created.isSample).toBe(true);

    const list = listOrdersFallback('2026-12-20');
    expect(list.counts).toEqual({ total: 1, pending: 1, delivered: 0, failed: 0, rescheduled: 0 });
    expect(list.items[0].orderId).toBe(created.orderId);

    const fetched = getOrderFallback(created.orderId);
    expect(fetched.name).toBe('Sample A');
  });

  it('rejects invalid coordinates, dates, slots, and contacts', () => {
    for (const patch of [
      { lat: 91 },
      { lng: 'NaN' },
      { date: '2026-02-30' },
      { slotStart: '24:00' },
      { contact: '123' },
      { name: '   ' },
    ]) {
      expect(() => createOrderFallback({ ...SAMPLE_ORDER, ...patch })).toThrow(FallbackHttpError);
    }
  });

  it('enforces slot capacity of 8 and throws 409 on the 9th order', () => {
    for (let i = 0; i < 8; i += 1) {
      createOrderFallback({ ...SAMPLE_ORDER, name: `Customer ${i}` });
    }
    try {
      createOrderFallback({ ...SAMPLE_ORDER, name: 'Customer 9' });
      expect.unreachable('Expected 9th order in slot to fail');
    } catch (err) {
      expect(err).toBeInstanceOf(FallbackHttpError);
      expect(err.status).toBe(409);
    }
  });

  it('rejects entire CSV on validation error without partial writes', () => {
    const badCsv = [
      'name,contact,address,lat,lng,date,slotStart',
      'Valid,0000000001,Addr 1,27.17,78.01,2026-12-20,09:00',
      'BadLat,0000000002,Addr 2,99,78.01,2026-12-20,09:00',
    ].join('\n');

    expect(() => importOrdersFallback(badCsv, true)).toThrow(FallbackHttpError);
    expect(listOrdersFallback('2026-12-20').items).toHaveLength(0);
  });

  it('stores only reschedule token hash in localStorage, handles single-use reschedule, and blocks full slots', async () => {
    const order = createOrderFallback(SAMPLE_ORDER, 'owner-demo');
    const link = await generateRescheduleLinkFallback(order.orderId);
    expect(link.token).toBeTruthy();

    // Raw token must never appear in persistent localStorage
    const rawStorage = window.localStorage.getItem('lastmileiq.mock_fallback.v2');
    expect(rawStorage).not.toContain(link.token);

    const portal = await getReschedulePortalFallback(order.orderId, link.token);
    expect(portal.slotStart).toBe('09:00');
    expect(portal.recommendedSlots.length).toBeGreaterThan(0);

    // Fill 12:00 slot to capacity 8
    for (let i = 0; i < 8; i += 1) {
      createOrderFallback({ ...SAMPLE_ORDER, slotStart: '12:00', name: `Full ${i}` });
    }
    await expect(
      submitRescheduleFallback(order.orderId, {
        token: link.token,
        action: 'reschedule',
        date: '2026-12-20',
        slotStart: '12:00',
        expectedVersion: 1,
      }),
    ).rejects.toMatchObject({ status: 409, code: 'full_slot' });

    // Reschedule to open 15:00 slot succeeds and invalidates token
    const updated = await submitRescheduleFallback(order.orderId, {
      token: link.token,
      action: 'reschedule',
      date: '2026-12-20',
      slotStart: '15:00',
      address: 'New Verified Address',
      lat: 27.18,
      lng: 78.02,
      expectedVersion: 1,
    });
    expect(updated.slotStart).toBe('15:00');
    expect(updated.rescheduledAt).toBeTruthy();
    expect(updated.version).toBe(2);

    // Reusing the same token is rejected
    await expect(getReschedulePortalFallback(order.orderId, link.token)).rejects.toMatchObject({
      status: 401,
      code: 'invalid',
    });
  });

  it('plans fallback routes preserving slots first, optimizing within slots, and handling empty routes', () => {
    const emptyPlan = planRouteFallback({ date: '2026-12-25', agentId: 'agent-demo' });
    expect(emptyPlan.stops).toHaveLength(0);
    expect(emptyPlan.distanceKm).toBe(0);
    expect(emptyPlan.isRoadRoute).toBe(false);

    createOrderFallback({ ...SAMPLE_ORDER, name: 'Late Slot', slotStart: '15:00', lat: 27.18, lng: 78.01 });
    createOrderFallback({ ...SAMPLE_ORDER, name: 'Early Far', slotStart: '09:00', lat: 27.25, lng: 78.09 });
    createOrderFallback({ ...SAMPLE_ORDER, name: 'Early Near', slotStart: '09:00', lat: 27.177, lng: 78.009 });

    const plan = planRouteFallback({ date: '2026-12-20', agentId: 'agent-demo' });
    expect(plan.distanceProvider).toBe('Haversine straight-line distance');
    expect(plan.stops.map((s) => s.name)).toEqual(['Early Near', 'Early Far', 'Late Slot']);
    expect(plan.distanceKm).toBeGreaterThan(0);
  });
});

describe('ordersAdapter (/api/orders*, /api/weather, /api/simulate)', () => {
  const ownerSession = async () => ({ token: 'tok', username: 'owner-demo', role: 'owner' });
  const agentSession = async () => ({ token: 'tok', username: 'agent-demo', role: 'agent' });

  it('calls GET /api/weather and POST /api/simulate with relative /api URLs', async () => {
    window.sessionStorage.setItem('lastmileiq.auth.token', 'tok');
    const fetchSpy = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            date: '2026-12-20',
            riskProvider: 'AWS Lambda',
            lambdaFunctionName: 'lastmileiq-risk-scorer',
            source: 'live',
            visibilityM: 850,
            fetchedAt: '2026-12-20T08:30:00Z',
            isStale: false,
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            updatedOrders: 3,
            riskProvider: 'AWS Lambda',
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        ),
      );

    const adapter = createOrdersAdapter(ownerSession);
    const weather = await adapter.getWeather({ date: '2026-12-20' });
    expect(weather.riskProvider).toBe('AWS Lambda');
    expect(weather.lambdaFunctionName).toBe('lastmileiq-risk-scorer');
    expect(fetchSpy).toHaveBeenNthCalledWith(
      1,
      '/api/weather?date=2026-12-20',
      expect.objectContaining({
        headers: expect.objectContaining({ Authorization: 'Bearer tok' }),
      }),
    );

    const sim = await adapter.simulateFog({ date: '2026-12-20', visibilityM: 150 });
    expect(sim.updatedOrders).toBe(3);
    expect(fetchSpy).toHaveBeenNthCalledWith(
      2,
      '/api/simulate',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({ date: '2026-12-20', visibilityM: 150, clear: false }),
      }),
    );
  });

  it('surfaces real backend HTTP 409 without falling back', async () => {
    window.sessionStorage.setItem('lastmileiq.auth.token', 'tok');
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ error: 'Selected slot is full' }), {
        status: 409,
        headers: { 'content-type': 'application/json' },
      }),
    );

    const adapter = createOrdersAdapter(ownerSession);
    await expect(adapter.createOrder(SAMPLE_ORDER)).rejects.toMatchObject({
      status: 409,
      message: 'Selected slot is full',
    });
  });

  it('falls back to labelled mock store when backend at localhost:8000 is unreachable', async () => {
    resetFallbackStore({ clearOnly: true });
    vi.spyOn(globalThis, 'fetch').mockRejectedValue(new TypeError('Failed to fetch'));

    const adapter = createOrdersAdapter(ownerSession);
    const created = await adapter.createOrder(SAMPLE_ORDER);
    expect(created.orderId).toBeTruthy();
    expect(created.isMock).toBe(true);
    expect(getDataSource()).toBe('fallback');

    const listed = await adapter.listOrders('2026-12-20');
    expect(listed.counts.total).toBe(1);
  });

  it('denies agent access to owner-only write operations in fallback mode', async () => {
    vi.spyOn(globalThis, 'fetch').mockRejectedValue(new TypeError('Failed to fetch'));

    const adapter = createOrdersAdapter(agentSession);
    await expect(adapter.createOrder(SAMPLE_ORDER)).rejects.toMatchObject({
      status: 403,
      message: 'Owner access required',
    });
    await expect(adapter.simulateFog({ visibilityM: 150 })).rejects.toMatchObject({
      status: 403,
      message: 'Owner access required',
    });
  });

  it('normalizes Person 1 FastAPI schemas for weather, reschedule, notifications, and routes', () => {
    expect(
      normalizeRiskProvider({ provider: 'aws', backend: 'aws_lambda', isAws: true }, 'api').label,
    ).toBe('AWS Lambda');
    expect(
      normalizeRiskProvider({ provider: 'local', backend: 'local_rule_engine', isAws: false }, 'api').label,
    ).toBe('Local risk engine');

    const weather = normalizeWeatherResponse({
      forecasts: [
        {
          locationCell: '27.18,78.01',
          hour: '2026-12-20T09:00',
          visibilityM: 160,
          source: 'simulated',
          isSimulated: true,
          isStale: false,
          fetchedAt: '2026-12-20T08:00:00Z',
        },
      ],
      riskProvider: { provider: 'aws', backend: 'aws_lambda', isAws: true, functionName: 'risk-fn' },
    });
    expect(weather.source).toBe('simulated');
    expect(weather.lambdaFunctionName).toBe('risk-fn');

    const portal = normalizeReschedulePortal({
      orderId: 'o1',
      tokenExpiresAt: '2026-12-21T00:00:00Z',
      recommendations: [{ date: '2026-12-20', slotStart: '15:00', reason: 'Clear sky' }],
    });
    expect(portal.tokenExpiry).toBe('2026-12-21T00:00:00Z');
    expect(portal.recommendedSlots[0].reasons).toEqual(['Clear sky']);

    const notif = normalizeNotificationsResponse({
      provider: 'aws',
      isAws: true,
      awsMetrics: { dlqVisible: 2, queueVisible: 5, dlqAlarmState: 'ALARM' },
      items: [{ id: 'n1', deliveryStatus: 'retrying', forceFail: true, payload: { risk: 'high' } }],
      dlqItems: [{ id: 'd1' }],
    });
    expect(notif.dlqMetrics.approximateNumberOfMessages).toBe(2);
    expect(notif.dlqMetrics.alarmState).toBe('ALARM');
    expect(notif.items[0].risk).toBe('high');

    const route = normalizeRouteResponse({
      date: '2026-12-20',
      distanceType: 'road_network_matrix',
      isAws: true,
      totalDistanceKm: 12.4,
      estimatedTotalMinutes: 34,
      orderedStops: [{ sequence: 1, orderId: 'o1', estimatedFogDelayMinutes: 5, lateRiskWarning: 'Fog' }],
    });
    expect(route.isRoadRoute).toBe(true);
    expect(route.distanceKm).toBe(12.4);
    expect(route.stops[0].fogDelayMinutes).toBe(5);
    expect(route.stops[0].warning).toBe('Fog');
  });
});
