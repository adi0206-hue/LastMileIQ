/**
 * Temporary local browser mock store used ONLY when the FastAPI backend
 * at http://localhost:8000 is unreachable and VITE_DATA_MODE is "hybrid".
 * Every seeded record is explicitly labelled as mock data and uses "Local fallback"
 * as the risk calculation provider (never claiming AWS Lambda).
 *
 * Security rule: NEVER stores raw customer rescheduling tokens in localStorage or logs.
 * Only stores a one-way token hash (`rescheduleTokenHash`) and `tokenExpiry`.
 */
import { deriveLocationCell } from '../utils/weatherFormat';
import { stablePayloadFingerprint } from '../utils/idempotency';

const STORAGE_KEY = 'lastmileiq.mock_fallback.v2';
const CSV_FIELDS = ['name', 'contact', 'address', 'lat', 'lng', 'date', 'slotStart'];
const MAX_ROWS = 50;
const DEFAULT_CAPACITY = 8;
const SLOT_SCHEDULE = ['09:00', '12:00', '15:00', '18:00'];

export class FallbackHttpError extends Error {
  constructor(status, message, rows = [], code = null) {
    super(message);
    this.name = 'FallbackHttpError';
    this.status = status;
    this.rows = rows;
    this.code = code;
  }
}

export function todayIST() {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat('en-CA', {
      timeZone: 'Asia/Kolkata',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
    })
      .formatToParts(new Date())
      .map((p) => [p.type, p.value]),
  );
  return `${parts.year}-${parts.month}-${parts.day}`;
}

function addDaysIso(isoDay, days) {
  const [y, m, d] = isoDay.split('-').map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d + days));
  return dt.toISOString().slice(0, 10);
}

/**
 * Computes a one-way hash of a rescheduling token so raw tokens are never persisted.
 */
export async function hashRescheduleToken(rawToken) {
  const text = String(rawToken || '');
  if (typeof crypto !== 'undefined' && crypto.subtle && typeof TextEncoder !== 'undefined') {
    const bytes = new TextEncoder().encode(text);
    const digest = await crypto.subtle.digest('SHA-256', bytes);
    return Array.from(new Uint8Array(digest))
      .map((b) => b.toString(16).padStart(2, '0'))
      .join('');
  }
  // Deterministic fallback hash when WebCrypto subtle is unavailable in test envs
  let h1 = 0x811c9dc5;
  let h2 = 0x9e3779b9;
  for (let i = 0; i < text.length; i += 1) {
    const c = text.charCodeAt(i);
    h1 = Math.imul(h1 ^ c, 0x01000193) >>> 0;
    h2 = Math.imul(h2 ^ (c + i), 0x85ebca6b) >>> 0;
  }
  return `h-${h1.toString(16).padStart(8, '0')}${h2.toString(16).padStart(8, '0')}`;
}

function constantTimeEqual(a, b) {
  if (typeof a !== 'string' || typeof b !== 'string' || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i += 1) {
    diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  }
  return diff === 0;
}

function generateCsprngToken() {
  if (typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function') {
    const bytes = new Uint8Array(24);
    crypto.getRandomValues(bytes);
    return Array.from(bytes)
      .map((b) => b.toString(16).padStart(2, '0'))
      .join('');
  }
  return `${generateId().replace(/-/g, '')}${generateId().replace(/-/g, '')}`;
}

/**
 * Rule-based weather risk scorer matching docs/BUILD_PROMPTS.md Phase 2A rules.
 * Missing forecast never classifies as low; it stays "unknown" with null score.
 */
export function scoreOrderWithForecast(order, forecast) {
  if (!forecast || forecast.visibilityM === null || forecast.visibilityM === undefined) {
    return {
      ...order,
      risk: 'unknown',
      riskScore: null,
      riskReason: ['No forecast has been evaluated yet.'],
      visibilityM: null,
      forecastSource: 'missing',
      forecastFetchedAt: null,
      forecastStale: false,
      riskProvider: 'Local fallback',
    };
  }

  const visibilityM = Number(forecast.visibilityM);
  const reasons = [];
  let score = 0;

  if (visibilityM < 200) {
    score += 60;
    reasons.push(`Dense fog visibility ${Math.round(visibilityM)}m (<200m: +60).`);
  } else if (visibilityM <= 500) {
    score += 35;
    reasons.push(`Reduced fog visibility ${Math.round(visibilityM)}m (200–500m: +35).`);
  } else {
    reasons.push(`Clear visibility ${Math.round(visibilityM)}m (>500m: +0).`);
  }

  const failedAttempts = Number(order.failedAttempts || 0);
  if (failedAttempts > 0) {
    const attemptPts = Math.min(20, failedAttempts * 10);
    score += attemptPts;
    reasons.push(`Prior failed attempts (${failedAttempts}: +${attemptPts}).`);
  }

  if (!order.customerConfirmed) {
    score += 10;
    reasons.push('Customer confirmation pending (+10).');
  }

  if (order.incompleteAddress) {
    score += 10;
    reasons.push('Incomplete address flag (+10).');
  }

  score = Math.min(100, score);
  const risk = score >= 60 ? 'high' : score >= 35 ? 'medium' : 'low';

  if (forecast.source === 'simulated') {
    reasons.push('Using simulated fog override.');
  } else if (forecast.isStale) {
    reasons.push('Forecast observation is older than 90 minutes (stale).');
  }

  return {
    ...order,
    risk,
    riskScore: score,
    riskReason: reasons,
    visibilityM: Math.round(visibilityM),
    forecastSource: forecast.source || 'live',
    forecastFetchedAt: forecast.fetchedAt || null,
    forecastStale: Boolean(forecast.isStale),
    riskProvider: 'Local fallback',
  };
}

function buildSeedState() {
  const today = todayIST();
  const now = new Date().toISOString();
  const staleIso = new Date(Date.now() - 135 * 60000).toISOString();

  const liveForecasts = {
    '27.17,78.04#09:00': {
      locationCell: '27.17,78.04',
      hour: '09:00',
      visibilityM: 1200,
      source: 'live',
      fetchedAt: now,
      isStale: false,
    },
    '27.16,78.05#09:00': {
      locationCell: '27.16,78.05',
      hour: '09:00',
      visibilityM: 420,
      source: 'live',
      fetchedAt: staleIso,
      isStale: true,
    },
    '27.20,78.01#12:00': {
      locationCell: '27.20,78.01',
      hour: '12:00',
      visibilityM: 160,
      source: 'live',
      fetchedAt: now,
      isStale: false,
    },
    '27.20,78.01#15:00': {
      locationCell: '27.20,78.01',
      hour: '15:00',
      visibilityM: 1100,
      source: 'live',
      fetchedAt: now,
      isStale: false,
    },
    '27.20,78.01#18:00': {
      locationCell: '27.20,78.01',
      hour: '18:00',
      visibilityM: 950,
      source: 'live',
      fetchedAt: now,
      isStale: false,
    },
  };

  const baseOrders = [
    {
      orderId: 'mock-ord-101',
      name: 'Mock Customer — Aarav Sharma',
      contact: '9876500001',
      address: '14 Taj East Gate Rd, Agra (Mock)',
      lat: 27.168,
      lng: 78.042,
      locationCell: '27.17,78.04',
      date: today,
      slotStart: '09:00',
      status: 'delivered',
      agentId: 'agent-demo',
      failedAttempts: 0,
      customerConfirmed: true,
      incompleteAddress: false,
      rescheduledAt: null,
      version: 1,
      isSample: true,
      isMock: true,
      createdAt: now,
      updatedAt: now,
    },
    {
      orderId: 'mock-ord-102',
      name: 'Mock Customer — Priya Nair',
      contact: '9876500002',
      address: '28 Fatehabad Rd, Agra (Mock)',
      lat: 27.161,
      lng: 78.048,
      locationCell: '27.16,78.05',
      date: today,
      slotStart: '09:00',
      status: 'pending',
      agentId: 'agent-demo',
      failedAttempts: 0,
      customerConfirmed: false,
      incompleteAddress: false,
      rescheduledAt: null,
      version: 1,
      isSample: true,
      isMock: true,
      createdAt: now,
      updatedAt: now,
    },
    {
      orderId: 'mock-ord-103',
      name: 'Mock Customer — Rohan Verma',
      contact: '9876500003',
      address: '7 Civil Lines, Agra (Mock)',
      lat: 27.198,
      lng: 78.012,
      locationCell: '27.20,78.01',
      date: today,
      slotStart: '12:00',
      status: 'pending',
      agentId: 'agent-demo',
      failedAttempts: 1,
      customerConfirmed: false,
      incompleteAddress: false,
      rescheduledAt: null,
      version: 1,
      isSample: true,
      isMock: true,
      createdAt: now,
      updatedAt: now,
    },
    {
      orderId: 'mock-ord-104',
      name: 'Mock Customer — Meera Iyer',
      contact: '9876500004',
      address: '52 Sanjay Place, Agra (Mock)',
      lat: 27.241,
      lng: 78.081,
      locationCell: '27.24,78.08',
      date: today,
      slotStart: '15:00',
      status: 'failed',
      agentId: 'agent-demo',
      failedAttempts: 1,
      customerConfirmed: false,
      incompleteAddress: false,
      rescheduledAt: null,
      version: 1,
      isSample: true,
      isMock: true,
      createdAt: now,
      updatedAt: now,
    },
  ];

  const orders = {};
  const slots = {};
  for (const rawOrder of baseOrders) {
    const forecastKey = `${rawOrder.locationCell}#${rawOrder.slotStart}`;
    const scored = scoreOrderWithForecast(rawOrder, liveForecasts[forecastKey] || null);
    orders[scored.orderId] = scored;
    const slotKey = `${scored.date}#${scored.slotStart}`;
    if (!slots[slotKey]) {
      slots[slotKey] = { date: scored.date, slotStart: scored.slotStart, capacity: DEFAULT_CAPACITY, booked: 0 };
    }
    slots[slotKey].booked += 1;
  }

  const notifications = [
    {
      notificationId: 'mock-notif-103',
      orderId: 'mock-ord-103',
      customerName: 'Mock Customer — Rohan Verma',
      date: today,
      risk: 'high',
      eventType: 'high_risk_reschedule_alert',
      channel: 'local_simulation',
      status: 'successful',
      attempts: 1,
      maxAttempts: 3,
      nextRetryAt: null,
      lastError: null,
      messageId: 'local-sim-msg-103',
      isDemoFailure: false,
      createdAt: now,
      updatedAt: now,
    },
    {
      notificationId: 'mock-notif-104',
      orderId: 'mock-ord-104',
      customerName: 'Mock Customer — Meera Iyer',
      date: today,
      risk: 'high',
      eventType: 'failed_attempt_followup',
      channel: 'local_simulation',
      status: 'pending',
      attempts: 0,
      maxAttempts: 3,
      nextRetryAt: null,
      lastError: null,
      messageId: 'local-sim-msg-104',
      isDemoFailure: false,
      createdAt: now,
      updatedAt: now,
    },
  ];

  return {
    orders,
    slots,
    events: [],
    liveForecasts,
    simulatedOverrides: {},
    idempotencyRecords: {},
    notifications,
  };
}

function emptyState() {
  return {
    orders: {},
    slots: {},
    events: [],
    liveForecasts: {},
    simulatedOverrides: {},
    idempotencyRecords: {},
    notifications: [],
  };
}

function loadState({ seedIfEmpty = true } = {}) {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) {
      if (!seedIfEmpty) return emptyState();
      const seeded = buildSeedState();
      saveState(seeded);
      return seeded;
    }
    const parsed = JSON.parse(raw);
    return {
      orders: parsed.orders && typeof parsed.orders === 'object' ? parsed.orders : {},
      slots: parsed.slots && typeof parsed.slots === 'object' ? parsed.slots : {},
      events: Array.isArray(parsed.events) ? parsed.events : [],
      liveForecasts: parsed.liveForecasts && typeof parsed.liveForecasts === 'object' ? parsed.liveForecasts : {},
      simulatedOverrides:
        parsed.simulatedOverrides && typeof parsed.simulatedOverrides === 'object'
          ? parsed.simulatedOverrides
          : {},
      idempotencyRecords:
        parsed.idempotencyRecords && typeof parsed.idempotencyRecords === 'object'
          ? parsed.idempotencyRecords
          : {},
      notifications: Array.isArray(parsed.notifications) ? parsed.notifications : [],
    };
  } catch {
    return emptyState();
  }
}

function saveState(state) {
  window.localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
}

export function resetFallbackStore({ clearOnly = false } = {}) {
  if (clearOnly) {
    saveState(emptyState());
  } else {
    window.localStorage.removeItem(STORAGE_KEY);
  }
}

function requiredText(data, key, limit) {
  const value = data?.[key];
  if (typeof value !== 'string' || !value.trim() || value.trim().length > limit) {
    throw new FallbackHttpError(400, `${key} must be non-empty and at most ${limit} characters`);
  }
  return value.trim();
}

export function validateIsoDate(value) {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value)) {
    throw new FallbackHttpError(400, 'date must be YYYY-MM-DD');
  }
  const [y, m, d] = value.split('-').map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d));
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== m - 1 || dt.getUTCDate() !== d) {
    throw new FallbackHttpError(400, 'date is invalid');
  }
  return value;
}

function validateCoord(value, field, limit) {
  if (value === '' || value === null || value === undefined) {
    throw new FallbackHttpError(400, `${field} must be a number between ${-limit} and ${limit}`);
  }
  const num = Number(value);
  if (!Number.isFinite(num) || num < -limit || num > limit) {
    throw new FallbackHttpError(400, `${field} must be a number between ${-limit} and ${limit}`);
  }
  return Number(num.toFixed(6));
}

function generateId() {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `mock-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
}

function resolveForecastForSlot(state, cell, slotStart) {
  const specificKey = `${cell}#${slotStart}`;
  const cellAllKey = `${cell}#ALL`;
  const allAllKey = `ALL#${slotStart}`;
  const globalKey = 'ALL#ALL';

  return (
    state.simulatedOverrides[specificKey] ||
    state.simulatedOverrides[cellAllKey] ||
    state.simulatedOverrides[allAllKey] ||
    state.simulatedOverrides[globalKey] ||
    state.liveForecasts[specificKey] ||
    null
  );
}

function resolveForecastForOrder(state, order) {
  const cell = order.locationCell || deriveLocationCell(order.lat, order.lng);
  return resolveForecastForSlot(state, cell, order.slotStart);
}

export function makeFallbackOrder(data) {
  if (!data || typeof data !== 'object' || Array.isArray(data)) {
    throw new FallbackHttpError(400, 'Expected an order object');
  }
  const day = validateIsoDate(data.date);
  const slot = requiredText(data, 'slotStart', 5);
  if (!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(slot)) {
    throw new FallbackHttpError(400, 'slotStart must be HH:MM (24-hour IST)');
  }
  const contact = requiredText(data, 'contact', 25);
  const digits = contact.replace(/\D/g, '');
  if (!/^[+0-9 ()-]{7,25}$/.test(contact) || digits.length < 7 || digits.length > 15) {
    throw new FallbackHttpError(400, 'contact must be a valid phone-number format');
  }
  const sample = data.sample ?? false;
  if (typeof sample !== 'boolean') {
    throw new FallbackHttpError(400, 'sample must be boolean');
  }
  const lat = validateCoord(data.lat, 'lat', 90);
  const lng = validateCoord(data.lng, 'lng', 180);
  const now = new Date().toISOString();
  return {
    orderId: generateId(),
    name: requiredText(data, 'name', 100),
    contact,
    address: requiredText(data, 'address', 300),
    lat,
    lng,
    locationCell: deriveLocationCell(lat, lng),
    date: day,
    slotStart: slot,
    status: 'pending',
    agentId: data.agentId || 'agent-demo',
    risk: 'unknown',
    riskScore: null,
    riskReason: ['No forecast has been evaluated yet.'],
    visibilityM: null,
    forecastSource: 'missing',
    forecastFetchedAt: null,
    forecastStale: false,
    riskProvider: 'Local fallback',
    failedAttempts: 0,
    customerConfirmed: false,
    incompleteAddress: false,
    rescheduledAt: null,
    version: 1,
    isSample: sample,
    isMock: true,
    createdAt: now,
    updatedAt: now,
  };
}

function parseCsvLine(line) {
  const fields = [];
  let current = '';
  let inQuotes = false;
  for (let i = 0; i < line.length; i += 1) {
    const ch = line[i];
    if (inQuotes) {
      if (ch === '"' && line[i + 1] === '"') {
        current += '"';
        i += 1;
      } else if (ch === '"') {
        inQuotes = false;
      } else {
        current += ch;
      }
    } else if (ch === '"') {
      inQuotes = true;
    } else if (ch === ',') {
      fields.push(current);
      current = '';
    } else {
      current += ch;
    }
  }
  if (inQuotes) {
    throw new FallbackHttpError(400, 'Invalid CSV format');
  }
  fields.push(current);
  return fields;
}

export function parseFallbackCsv(content, sample = false) {
  if (typeof content !== 'string' || !content.trim()) {
    throw new FallbackHttpError(400, 'csv must be a non-empty string');
  }
  if (typeof sample !== 'boolean') {
    throw new FallbackHttpError(400, 'sample must be boolean');
  }
  if (new TextEncoder().encode(content).length > 100_000) {
    throw new FallbackHttpError(400, 'CSV exceeds 100 KB');
  }

  const normalized = content.replace(/^\uFEFF/, '').replace(/\r\n/g, '\n').replace(/\r/g, '\n');
  const lines = normalized.split('\n').filter((line) => line.length > 0);
  if (!lines.length) {
    throw new FallbackHttpError(400, 'CSV contains no orders');
  }

  const headers = parseCsvLine(lines[0]).map((h) => h.trim());
  const validHeaders =
    headers.length === CSV_FIELDS.length &&
    CSV_FIELDS.every((field, idx) => headers[idx] === field);
  if (!validHeaders) {
    throw new FallbackHttpError(400, `CSV header must contain exactly: ${CSV_FIELDS.join(',')}`);
  }

  const dataLines = lines.slice(1);
  if (!dataLines.length) {
    throw new FallbackHttpError(400, 'CSV contains no orders');
  }
  if (dataLines.length > MAX_ROWS) {
    throw new FallbackHttpError(400, `CSV is limited to ${MAX_ROWS} orders per upload`);
  }

  const orders = [];
  const errors = [];
  dataLines.forEach((line, idx) => {
    const rowNumber = idx + 2;
    try {
      const cells = parseCsvLine(line);
      if (cells.length !== CSV_FIELDS.length) {
        throw new FallbackHttpError(400, 'Incorrect number of CSV columns');
      }
      const rowObj = Object.fromEntries(CSV_FIELDS.map((field, cIdx) => [field, cells[cIdx]]));
      orders.push({ row: rowNumber, order: makeFallbackOrder({ ...rowObj, sample }) });
    } catch (err) {
      errors.push({ row: rowNumber, error: err.message });
    }
  });

  return { orders, errors };
}

function commitOrder(state, order, actor) {
  const slotKey = `${order.date}#${order.slotStart}`;
  const slot = state.slots[slotKey] || {
    date: order.date,
    slotStart: order.slotStart,
    capacity: DEFAULT_CAPACITY,
    booked: 0,
  };
  if (slot.booked >= slot.capacity) {
    throw new FallbackHttpError(409, 'Selected slot is full');
  }
  slot.booked += 1;
  state.slots[slotKey] = slot;

  const forecast = resolveForecastForOrder(state, order);
  state.orders[order.orderId] = scoreOrderWithForecast(order, forecast);
  state.events.push({
    orderId: order.orderId,
    eventId: generateId(),
    type: 'created',
    actor,
    deviceTime: null,
    serverTime: new Date().toISOString(),
  });
}

export function createOrderFallback(payload, actor = 'local-owner', idempotencyKey = null) {
  const state = loadState();
  if (idempotencyKey) {
    const idemKey = `${actor}::POST /orders::${idempotencyKey}`;
    const reqHash = stablePayloadFingerprint(payload);
    const existing = state.idempotencyRecords[idemKey];
    if (existing) {
      if (existing.requestHash !== reqHash) {
        throw new FallbackHttpError(
          409,
          'Idempotency-Key conflict: key already used with a different order payload',
        );
      }
      return existing.response;
    }
    const order = makeFallbackOrder(payload);
    commitOrder(state, order, actor);
    const created = state.orders[order.orderId];
    state.idempotencyRecords[idemKey] = { requestHash: reqHash, response: created };
    saveState(state);
    return created;
  }

  const order = makeFallbackOrder(payload);
  commitOrder(state, order, actor);
  saveState(state);
  return state.orders[order.orderId];
}

export function importOrdersFallback(
  csvText,
  sample = false,
  actor = 'local-owner',
  idempotencyKey = null,
) {
  const { orders, errors } = parseFallbackCsv(csvText, sample);
  if (errors.length) {
    throw new FallbackHttpError(400, 'CSV validation failed; no orders created', errors);
  }
  const state = loadState();
  if (idempotencyKey) {
    const idemKey = `${actor}::POST /orders/import::${idempotencyKey}`;
    const reqHash = stablePayloadFingerprint({ csvText, sample });
    const existing = state.idempotencyRecords[idemKey];
    if (existing) {
      if (existing.requestHash !== reqHash) {
        throw new FallbackHttpError(
          409,
          'Idempotency-Key conflict: key already used with a different CSV payload',
        );
      }
      return existing.response;
    }
  }

  const created = [];
  const runtimeErrors = [];
  for (const { row, order } of orders) {
    try {
      commitOrder(state, order, actor);
      created.push(order.orderId);
    } catch (err) {
      runtimeErrors.push({ row, error: err.message });
    }
  }
  const result = { created: created.length, orderIds: created, errors: runtimeErrors };
  if (idempotencyKey) {
    const idemKey = `${actor}::POST /orders/import::${idempotencyKey}`;
    state.idempotencyRecords[idemKey] = {
      requestHash: stablePayloadFingerprint({ csvText, sample }),
      response: result,
    };
  }
  saveState(state);
  return result;
}

export function listOrdersFallback(day) {
  const validDay = validateIsoDate(day);
  const state = loadState();
  const items = Object.values(state.orders)
    .filter((o) => o.date === validDay)
    .sort((a, b) => a.slotStart.localeCompare(b.slotStart) || a.orderId.localeCompare(b.orderId));
  return {
    items,
    riskProvider: 'Local fallback',
    counts: {
      total: items.length,
      pending: items.filter((x) => x.status === 'pending').length,
      delivered: items.filter((x) => x.status === 'delivered').length,
      failed: items.filter((x) => x.status === 'failed').length,
      rescheduled: items.filter((x) => Boolean(x.rescheduledAt)).length,
    },
  };
}

export function getOrderFallback(orderId) {
  if (!orderId) throw new FallbackHttpError(400, 'Missing order id');
  const state = loadState();
  const order = state.orders[orderId];
  if (!order) throw new FallbackHttpError(404, 'Order not found');
  return order;
}

export function getWeatherFallback({ date, locationCell, hour } = {}) {
  const validDay = date ? validateIsoDate(date) : todayIST();
  const state = loadState();
  const orders = Object.values(state.orders).filter((o) => o.date === validDay);
  const forecasts = [];
  const seen = new Set();

  for (const o of orders) {
    const cell = o.locationCell || deriveLocationCell(o.lat, o.lng);
    if (locationCell && locationCell !== 'ALL' && cell !== locationCell) continue;
    if (hour && hour !== 'ALL' && o.slotStart !== hour) continue;

    const key = `${cell}#${o.slotStart}`;
    if (seen.has(key)) continue;
    seen.add(key);

    const active = resolveForecastForOrder(state, o);
    if (active) {
      forecasts.push({ ...active, locationCell: cell, hour: o.slotStart });
    } else {
      forecasts.push({
        locationCell: cell,
        hour: o.slotStart,
        visibilityM: null,
        source: 'missing',
        fetchedAt: null,
        isStale: false,
      });
    }
  }

  const activeOverrideCount = Object.keys(state.simulatedOverrides).length;
  const primary = forecasts[0] || Object.values(state.simulatedOverrides)[0] || null;

  return {
    date: validDay,
    riskProvider: 'Local fallback',
    source: activeOverrideCount > 0 ? 'simulated' : primary?.source || 'missing',
    visibilityM: primary?.visibilityM ?? null,
    fetchedAt: primary?.fetchedAt ?? null,
    isStale: Boolean(primary?.isStale),
    forecasts,
    activeOverrides: Object.values(state.simulatedOverrides),
  };
}

export function simulateFogFallback({ date, locationCell = 'ALL', hour = 'ALL', visibilityM, clear = false } = {}) {
  const state = loadState();
  const targetCell = locationCell || 'ALL';
  const targetHour = hour || 'ALL';
  const overrideKey = `${targetCell}#${targetHour}`;
  const now = new Date().toISOString();

  if (clear) {
    if (targetCell === 'ALL' && targetHour === 'ALL') {
      state.simulatedOverrides = {};
    } else {
      delete state.simulatedOverrides[overrideKey];
      delete state.simulatedOverrides['ALL#ALL'];
    }
  } else {
    const vis = Number(visibilityM);
    if (!Number.isFinite(vis) || vis < 0 || vis > 10000) {
      throw new FallbackHttpError(400, 'visibilityM must be between 0 and 10000');
    }
    state.simulatedOverrides[overrideKey] = {
      locationCell: targetCell,
      hour: targetHour,
      visibilityM: Math.round(vis),
      source: 'simulated',
      fetchedAt: now,
      isStale: false,
    };
  }

  let updatedCount = 0;
  for (const [orderId, order] of Object.entries(state.orders)) {
    if (date && order.date !== date) continue;
    const forecast = resolveForecastForOrder(state, order);
    state.orders[orderId] = scoreOrderWithForecast(order, forecast);
    updatedCount += 1;
  }

  saveState(state);
  return {
    cleared: Boolean(clear),
    updatedOrders: updatedCount,
    riskProvider: 'Local fallback',
    source: clear ? 'live' : 'simulated',
    visibilityM: clear ? null : Math.round(Number(visibilityM)),
  };
}

export async function generateRescheduleLinkFallback(orderId, ttlMinutes = 120) {
  if (!orderId) throw new FallbackHttpError(400, 'Missing order id');
  const state = loadState();
  const order = state.orders[orderId];
  if (!order) throw new FallbackHttpError(404, 'Order not found');

  const rawToken = generateCsprngToken();
  const tokenHash = await hashRescheduleToken(rawToken);
  const expiresAt = new Date(Date.now() + ttlMinutes * 60000).toISOString();

  state.orders[orderId] = {
    ...order,
    rescheduleTokenHash: tokenHash,
    tokenExpiry: expiresAt,
    updatedAt: new Date().toISOString(),
  };
  saveState(state);

  return {
    orderId,
    token: rawToken,
    url: `/reschedule/${encodeURIComponent(orderId)}?token=${encodeURIComponent(rawToken)}`,
    expiresAt,
  };
}

async function verifyRescheduleToken(order, rawToken) {
  if (!order) {
    throw new FallbackHttpError(404, 'Rescheduling link is invalid or order not found', [], 'invalid');
  }
  if (!rawToken || typeof rawToken !== 'string' || !order.rescheduleTokenHash) {
    throw new FallbackHttpError(401, 'Invalid or already used rescheduling link', [], 'invalid');
  }
  const incomingHash = await hashRescheduleToken(rawToken);
  if (!constantTimeEqual(incomingHash, order.rescheduleTokenHash)) {
    throw new FallbackHttpError(401, 'Invalid or already used rescheduling link', [], 'invalid');
  }
  if (!order.tokenExpiry || Date.parse(order.tokenExpiry) <= Date.now()) {
    throw new FallbackHttpError(410, 'This rescheduling link has expired', [], 'expired');
  }
}

function buildRecommendedSlots(state, order) {
  const cell = order.locationCell || deriveLocationCell(order.lat, order.lng);
  const candidateDates = [order.date, addDaysIso(order.date, 1)];
  const slotsList = [];

  for (const candDate of candidateDates) {
    for (const slotStart of SLOT_SCHEDULE) {
      if (candDate === order.date && slotStart === order.slotStart) continue;
      const slotKey = `${candDate}#${slotStart}`;
      const slot = state.slots[slotKey] || {
        date: candDate,
        slotStart,
        capacity: DEFAULT_CAPACITY,
        booked: 0,
      };
      const remaining = Math.max(0, slot.capacity - slot.booked);
      if (remaining <= 0) continue;

      const forecast = resolveForecastForSlot(state, cell, slotStart);
      const visibilityM = forecast?.visibilityM ?? null;
      const hasVisibility = visibilityM !== null && visibilityM !== undefined;
      const reasons = [];

      if (!hasVisibility) {
        reasons.push('Weather forecast unavailable (unknown visibility)');
      } else if (visibilityM > 500) {
        reasons.push(`Clear visibility (${Math.round(visibilityM)}m)`);
      } else if (visibilityM >= 200) {
        reasons.push(`Moderate visibility (${Math.round(visibilityM)}m)`);
      } else {
        reasons.push(`Low visibility fog risk (${Math.round(visibilityM)}m)`);
      }
      reasons.push(`${remaining} of ${slot.capacity} spots remaining`);

      slotsList.push({
        date: candDate,
        slotStart,
        capacity: slot.capacity,
        booked: slot.booked,
        remainingCapacity: remaining,
        visibilityM: hasVisibility ? Math.round(visibilityM) : null,
        forecastSource: forecast?.source || 'missing',
        reasons,
      });
    }
  }

  slotsList.sort((a, b) => {
    const aKnown = a.visibilityM !== null;
    const bKnown = b.visibilityM !== null;
    if (aKnown !== bKnown) return aKnown ? -1 : 1;
    if (aKnown && bKnown && a.visibilityM !== b.visibilityM) return b.visibilityM - a.visibilityM;
    if (a.remainingCapacity !== b.remainingCapacity) return b.remainingCapacity - a.remainingCapacity;
    return a.date.localeCompare(b.date) || a.slotStart.localeCompare(b.slotStart);
  });

  return slotsList.slice(0, 6);
}

export async function getReschedulePortalFallback(orderId, rawToken) {
  const state = loadState();
  const order = state.orders[orderId];
  await verifyRescheduleToken(order, rawToken);

  return {
    orderId: order.orderId,
    customerName: order.name,
    address: order.address,
    lat: order.lat,
    lng: order.lng,
    date: order.date,
    slotStart: order.slotStart,
    status: order.status,
    risk: order.risk,
    riskScore: order.riskScore,
    visibilityM: order.visibilityM ?? null,
    forecastSource: order.forecastSource || 'missing',
    customerConfirmed: Boolean(order.customerConfirmed),
    rescheduledAt: order.rescheduledAt || null,
    version: order.version,
    tokenExpiry: order.tokenExpiry,
    recommendedSlots: buildRecommendedSlots(state, order),
  };
}

export async function submitRescheduleFallback(orderId, payload = {}) {
  const state = loadState();
  const order = state.orders[orderId];
  await verifyRescheduleToken(order, payload.token);

  if (
    payload.expectedVersion !== undefined &&
    Number(payload.expectedVersion) !== Number(order.version)
  ) {
    throw new FallbackHttpError(
      409,
      'Order was updated concurrently. Refresh the page to load the latest slot.',
      [],
      'conflict',
    );
  }

  const action = payload.action === 'correct_address' ? 'update_address' : payload.action;
  if (!['confirm', 'reschedule', 'update_address'].includes(action)) {
    throw new FallbackHttpError(400, 'Invalid rescheduling action');
  }

  const hasAddressPatch =
    payload.address !== undefined || payload.lat !== undefined || payload.lng !== undefined;

  let nextAddress = order.address;
  let nextLat = order.lat;
  let nextLng = order.lng;
  if (hasAddressPatch) {
    nextAddress = requiredText(payload, 'address', 300);
    if (payload.lat === undefined || payload.lng === undefined) {
      throw new FallbackHttpError(400, 'Updated address requires valid latitude and longitude coordinates');
    }
    nextLat = validateCoord(payload.lat, 'lat', 90);
    nextLng = validateCoord(payload.lng, 'lng', 180);
  }

  let nextDate = order.date;
  let nextSlot = order.slotStart;
  let nextRescheduledAt = order.rescheduledAt || null;
  const now = new Date().toISOString();

  if (action === 'reschedule') {
    nextDate = validateIsoDate(payload.newDate || payload.date);
    nextSlot = requiredText(
      { slotStart: payload.newSlotStart || payload.slotStart },
      'slotStart',
      5,
    );
    if (!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(nextSlot)) {
      throw new FallbackHttpError(400, 'slotStart must be HH:MM (24-hour IST)');
    }

    if (nextDate !== order.date || nextSlot !== order.slotStart) {
      const targetKey = `${nextDate}#${nextSlot}`;
      const targetSlot = state.slots[targetKey] || {
        date: nextDate,
        slotStart: nextSlot,
        capacity: DEFAULT_CAPACITY,
        booked: 0,
      };
      if (targetSlot.booked >= targetSlot.capacity) {
        throw new FallbackHttpError(409, 'Selected slot is full. Please choose another slot.', [], 'full_slot');
      }
      targetSlot.booked += 1;
      state.slots[targetKey] = targetSlot;

      const oldKey = `${order.date}#${order.slotStart}`;
      if (state.slots[oldKey] && state.slots[oldKey].booked > 0) {
        state.slots[oldKey].booked -= 1;
      }
      nextRescheduledAt = now;
    }
  }

  const updatedBase = {
    ...order,
    address: nextAddress,
    lat: nextLat,
    lng: nextLng,
    locationCell: deriveLocationCell(nextLat, nextLng),
    incompleteAddress: false,
    date: nextDate,
    slotStart: nextSlot,
    customerConfirmed: action === 'confirm' || action === 'reschedule' ? true : order.customerConfirmed,
    rescheduledAt: nextRescheduledAt,
    version: Number(order.version) + 1,
    rescheduleTokenHash: null, // Single-use invalidation after successful submission
    tokenExpiry: null,
    updatedAt: now,
  };

  const forecast = resolveForecastForOrder(state, updatedBase);
  const rescored = scoreOrderWithForecast(updatedBase, forecast);
  state.orders[orderId] = rescored;
  state.events.push({
    orderId,
    eventId: generateId(),
    type: action === 'reschedule' ? 'customer_rescheduled' : action === 'confirm' ? 'customer_confirmed' : 'customer_address_updated',
    actor: 'customer-token',
    deviceTime: null,
    serverTime: now,
  });

  saveState(state);

  return {
    ok: true,
    action,
    orderId: rescored.orderId,
    date: rescored.date,
    slotStart: rescored.slotStart,
    address: rescored.address,
    lat: rescored.lat,
    lng: rescored.lng,
    customerConfirmed: rescored.customerConfirmed,
    rescheduledAt: rescored.rescheduledAt,
    risk: rescored.risk,
    riskScore: rescored.riskScore,
    version: rescored.version,
  };
}

const VALID_FAILURE_REASONS = new Set([
  'customer_unavailable',
  'incomplete_address',
  'incorrect_address',
  'weather_unsafe',
  'heavy_fog',
  'customer_refused',
  'access_restricted',
]);

const ACTION_TO_STATUS = {
  dispatch: 'dispatched',
  dispatched: 'dispatched',
  deliver: 'delivered',
  delivered: 'delivered',
  fail: 'failed',
  failed: 'failed',
};

export function listAgentOrdersFallback(day, agentId) {
  const validDay = validateIsoDate(day);
  const state = loadState();
  const items = Object.values(state.orders)
    .filter((o) => {
      if (o.date !== validDay) return false;
      const assigned = o.agentId || 'agent-demo';
      return assigned === agentId;
    })
    .sort((a, b) => a.slotStart.localeCompare(b.slotStart) || a.orderId.localeCompare(b.orderId));

  return {
    items,
    riskProvider: 'Local fallback',
    counts: {
      total: items.length,
      pending: items.filter((x) => x.status === 'pending').length,
      dispatched: items.filter((x) => x.status === 'dispatched').length,
      delivered: items.filter((x) => x.status === 'delivered').length,
      failed: items.filter((x) => x.status === 'failed').length,
    },
  };
}

export function syncAgentEventsFallback(events = [], agentId) {
  if (!Array.isArray(events)) {
    throw new FallbackHttpError(400, 'events must be a list');
  }
  const state = loadState();
  const results = [];

  for (const evt of events) {
    const eventId = evt?.eventId;
    const orderId = evt?.orderId;
    const rawAction = evt?.action || evt?.type;
    const type = ACTION_TO_STATUS[String(rawAction || '').toLowerCase()] || rawAction;
    const reason = evt?.reason || null;
    const expectedVersion = Number(evt?.expectedVersion);

    if (!eventId || !orderId || !type) {
      results.push({
        eventId: eventId || 'unknown',
        orderId: orderId || 'unknown',
        status: 'rejected',
        error: 'Missing eventId, orderId, or type',
      });
      continue;
    }

    // Deduplicate on (orderId, eventId)
    const duplicate = state.events.find(
      (existing) => existing.orderId === orderId && existing.eventId === eventId,
    );
    const currentOrder = state.orders[orderId];
    if (duplicate) {
      results.push({
        eventId,
        orderId,
        status: 'duplicate',
        serverVersion: currentOrder?.version ?? null,
        order: currentOrder || null,
      });
      continue;
    }

    if (!currentOrder) {
      results.push({ eventId, orderId, status: 'rejected', error: 'Order not found' });
      continue;
    }

    const assignedAgent = currentOrder.agentId || 'agent-demo';
    if (assignedAgent !== agentId) {
      results.push({
        eventId,
        orderId,
        status: 'rejected',
        error: 'Order is not assigned to this agent',
      });
      continue;
    }

    if (!['dispatched', 'delivered', 'failed'].includes(type)) {
      results.push({ eventId, orderId, status: 'rejected', error: `Unsupported event type: ${type}` });
      continue;
    }

    if (type === 'failed' && !VALID_FAILURE_REASONS.has(reason)) {
      results.push({ eventId, orderId, status: 'rejected', error: 'Valid failure reason required' });
      continue;
    }

    if (Number.isNaN(expectedVersion) || expectedVersion !== Number(currentOrder.version)) {
      results.push({
        eventId,
        orderId,
        status: 'conflict',
        serverVersion: currentOrder.version,
        error: `Version conflict: expected v${expectedVersion}, server is v${currentOrder.version}`,
        order: currentOrder,
      });
      continue;
    }

    if (currentOrder.status === 'delivered') {
      results.push({
        eventId,
        orderId,
        status: 'rejected',
        serverVersion: currentOrder.version,
        error: 'Delivered order cannot transition further',
        order: currentOrder,
      });
      continue;
    }

    if (type === 'dispatched' && currentOrder.status !== 'pending') {
      results.push({
        eventId,
        orderId,
        status: 'rejected',
        serverVersion: currentOrder.version,
        error: `Cannot dispatch order from status "${currentOrder.status}"`,
        order: currentOrder,
      });
      continue;
    }

    const now = new Date().toISOString();
    const nextFailedAttempts =
      type === 'failed' && reason === 'customer_unavailable'
        ? Number(currentOrder.failedAttempts || 0) + 1
        : Number(currentOrder.failedAttempts || 0);

    const nextBase = {
      ...currentOrder,
      status: type,
      lastFailureReason: type === 'failed' ? reason : currentOrder.lastFailureReason || null,
      failedAttempts: nextFailedAttempts,
      incompleteAddress:
        type === 'failed' && (reason === 'incomplete_address' || reason === 'incorrect_address')
          ? true
          : Boolean(currentOrder.incompleteAddress),
      version: Number(currentOrder.version) + 1,
      updatedAt: now,
    };

    const forecast = resolveForecastForOrder(state, nextBase);
    const updatedOrder = scoreOrderWithForecast(nextBase, forecast);
    state.orders[orderId] = updatedOrder;
    state.events.push({
      orderId,
      eventId,
      type,
      reason,
      actor: agentId,
      deviceTime: evt.deviceTime || null,
      serverTime: now,
    });

    results.push({
      eventId,
      orderId,
      status: 'applied',
      serverVersion: updatedOrder.version,
      order: updatedOrder,
    });
  }

  saveState(state);
  return { results };
}

export function listNotificationsFallback({ date } = {}) {
  const state = loadState();
  const items = state.notifications
    .filter((n) => !date || n.date === date)
    .sort((a, b) => (b.updatedAt || b.createdAt || '').localeCompare(a.updatedAt || a.createdAt || ''));

  return {
    provider: 'Local simulation',
    dlqMetrics: null, // Never fabricate SQS/CloudWatch metrics in local simulation
    items,
  };
}

export function triggerDemoFailureFallback({ date, orderId } = {}) {
  const state = loadState();
  const now = new Date().toISOString();
  const targetDay = date || todayIST();
  const targetOrder =
    (orderId && state.orders[orderId]) ||
    Object.values(state.orders).find((o) => o.date === targetDay && o.risk === 'high') ||
    Object.values(state.orders).find((o) => o.date === targetDay) ||
    null;

  const notif = {
    notificationId: generateId(),
    orderId: targetOrder?.orderId || 'demo-synthetic-order',
    customerName: targetOrder?.name || 'Synthetic Demo Test Alert',
    date: targetDay,
    risk: targetOrder?.risk || 'high',
    eventType: 'demo_forced_failure_test',
    channel: 'local_simulation',
    status: 'failed',
    attempts: 3,
    maxAttempts: 3,
    nextRetryAt: null,
    lastError: 'Simulated demo-only forced notification failure after 3 attempts (not a customer alert).',
    messageId: `demo-fail-${generateId().slice(0, 8)}`,
    isDemoFailure: true,
    createdAt: now,
    updatedAt: now,
  };

  state.notifications.unshift(notif);
  saveState(state);
  return { ok: true, provider: 'Local simulation', notification: notif };
}

export function replayDlqFallback({ date } = {}) {
  const state = loadState();
  const now = new Date().toISOString();
  let replayed = 0;

  state.notifications = state.notifications.map((n) => {
    if (date && n.date !== date) return n;
    if (n.status === 'failed' || n.status === 'retrying') {
      replayed += 1;
      return {
        ...n,
        status: 'successful',
        attempts: Number(n.attempts || 1) + 1,
        nextRetryAt: null,
        lastError: null,
        updatedAt: now,
      };
    }
    return n;
  });

  saveState(state);
  return { ok: true, replayed, provider: 'Local simulation' };
}

const DEFAULT_DEPOT = {
  name: 'Agra Central Depot (Fallback)',
  lat: 27.1767,
  lng: 78.0081,
};

function haversineKm(a, b) {
  const toRad = (deg) => (deg * Math.PI) / 180;
  const R = 6371;
  const dLat = toRad(b.lat - a.lat);
  const dLng = toRad(b.lng - a.lng);
  const sinLat = Math.sin(dLat / 2);
  const sinLng = Math.sin(dLng / 2);
  const h =
    sinLat * sinLat +
    Math.cos(toRad(a.lat)) * Math.cos(toRad(b.lat)) * sinLng * sinLng;
  return 2 * R * Math.atan2(Math.sqrt(h), Math.sqrt(1 - h));
}

function twoOptOptimize(startPoint, groupStops) {
  if (groupStops.length <= 1) return groupStops;

  // 1. Nearest neighbor initialization from startPoint
  const remaining = [...groupStops];
  const ordered = [];
  let cursor = startPoint;
  while (remaining.length > 0) {
    let bestIdx = 0;
    let bestDist = Infinity;
    for (let i = 0; i < remaining.length; i += 1) {
      const d = haversineKm(cursor, remaining[i]);
      if (d < bestDist || (d === bestDist && remaining[i].orderId < remaining[bestIdx].orderId)) {
        bestDist = d;
        bestIdx = i;
      }
    }
    const [picked] = remaining.splice(bestIdx, 1);
    ordered.push(picked);
    cursor = picked;
  }

  if (ordered.length <= 2) return ordered;

  // 2. 2-opt local search within the slot group (startPoint fixed)
  const routeCost = (seq) => {
    let total = haversineKm(startPoint, seq[0]);
    for (let i = 0; i < seq.length - 1; i += 1) {
      total += haversineKm(seq[i], seq[i + 1]);
    }
    return total;
  };

  let improved = true;
  let best = ordered;
  let bestCost = routeCost(best);
  while (improved) {
    improved = false;
    for (let i = 0; i < best.length - 1; i += 1) {
      for (let j = i + 1; j < best.length; j += 1) {
        const candidate = [
          ...best.slice(0, i),
          ...best.slice(i, j + 1).reverse(),
          ...best.slice(j + 1),
        ];
        const candCost = routeCost(candidate);
        if (candCost + 1e-9 < bestCost) {
          best = candidate;
          bestCost = candCost;
          improved = true;
        }
      }
    }
  }
  return best;
}

export function planRouteFallback({ date, agentId = 'agent-demo', orders: suppliedOrders } = {}) {
  const validDay = validateIsoDate(date || todayIST());
  const state = loadState();

  const eligible = (suppliedOrders || Object.values(state.orders))
    .filter((o) => {
      if (o.date !== validDay) return false;
      if (o.status === 'delivered' || o.status === 'cancelled') return false;
      const assigned = o.agentId || 'agent-demo';
      return !agentId || agentId === 'ALL' || assigned === agentId;
    })
    .sort((a, b) => a.slotStart.localeCompare(b.slotStart) || a.orderId.localeCompare(b.orderId));

  if (!eligible.length) {
    return {
      date: validDay,
      agentId,
      depot: DEFAULT_DEPOT,
      stops: [],
      distanceKm: 0,
      estimatedMinutes: 0,
      source: 'haversine_fallback',
      distanceProvider: 'Haversine straight-line distance',
      isRoadRoute: false,
      warnings: ['No pending or active stops for this date and agent.'],
    };
  }

  // Group by slotStart to preserve scheduled time windows first
  const bySlot = new Map();
  for (const order of eligible) {
    if (!bySlot.has(order.slotStart)) bySlot.set(order.slotStart, []);
    bySlot.get(order.slotStart).push(order);
  }

  const slotKeys = Array.from(bySlot.keys()).sort();
  let cursor = DEFAULT_DEPOT;
  let totalKm = 0;
  let totalMinutes = 0;
  const stops = [];
  const warnings = [
    'Estimated straight-line Haversine distance (not real road travel time or traffic).',
  ];

  let sequence = 1;
  for (const slotStart of slotKeys) {
    const group = bySlot.get(slotStart);
    const optimized = twoOptOptimize(cursor, group);
    for (const order of optimized) {
      const legKm = Number(haversineKm(cursor, order).toFixed(2));
      totalKm += legKm;
      const baseLegMin = Math.max(3, Math.round((legKm / 25) * 60));

      let fogDelayMin = 0;
      let stopWarning = null;
      if (order.visibilityM !== null && order.visibilityM !== undefined) {
        if (order.visibilityM < 200) {
          fogDelayMin = 8;
          stopWarning = `Dense fog (${order.visibilityM}m): +${fogDelayMin}m heuristic delay, high late-risk.`;
        } else if (order.visibilityM <= 500) {
          fogDelayMin = 4;
          stopWarning = `Moderate fog (${order.visibilityM}m): +${fogDelayMin}m heuristic delay.`;
        }
      }
      if (order.risk === 'high' && !stopWarning) {
        stopWarning = 'High-risk delivery stop; consider proactive customer rescheduling.';
      }
      if (stopWarning) {
        warnings.push(`Stop #${sequence} (${order.name} · ${order.slotStart}): ${stopWarning}`);
      }

      totalMinutes += baseLegMin + fogDelayMin + 5; // 5m service dwell time
      stops.push({
        sequence,
        orderId: order.orderId,
        name: order.name,
        address: order.address,
        lat: Number(order.lat),
        lng: Number(order.lng),
        slotStart: order.slotStart,
        status: order.status,
        risk: order.risk || 'unknown',
        riskScore: order.riskScore ?? null,
        visibilityM: order.visibilityM ?? null,
        forecastSource: order.forecastSource || 'missing',
        legDistanceKm: legKm,
        fogDelayMinutes: fogDelayMin,
        warning: stopWarning,
      });

      cursor = order;
      sequence += 1;
    }
  }

  return {
    date: validDay,
    agentId,
    depot: DEFAULT_DEPOT,
    stops,
    distanceKm: Number(totalKm.toFixed(2)),
    estimatedMinutes: totalMinutes,
    source: 'haversine_fallback',
    distanceProvider: 'Haversine straight-line distance',
    isRoadRoute: false,
    warnings,
  };
}

export function listAgentsFallback() {
  return {
    agents: [{ id: 'agent-demo', username: 'agent-demo', displayName: 'Demo Agent' }],
  };
}

export function assignOrderFallback(orderId, { agentId, agentUsername } = {}) {
  const state = loadState();
  const order = state.orders[orderId];
  if (!order) throw new FallbackHttpError(404, 'Order not found');
  const nextAgent = agentId || agentUsername || 'agent-demo';
  const updated = {
    ...order,
    agentId: nextAgent,
    version: Number(order.version || 1) + 1,
    updatedAt: new Date().toISOString(),
  };
  state.orders[orderId] = updated;
  saveState(state);
  return updated;
}
