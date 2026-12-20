/**
 * Scoped IndexedDB storage for the LastMileIQ Delivery Agent PWA.
 * Stores ONLY assigned delivery summaries needed offline and queued sync events.
 * Sensitive records are cleared on logout via clearAllOfflineData() / clearAgentSensitiveData().
 */

const DB_NAME = 'lastmileiq_agent_offline_v1';
const DB_VERSION = 1;
const DELIVERIES_STORE = 'deliveries';
const EVENTS_STORE = 'syncEvents';

function createUuid() {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  const bytes = new Uint8Array(16);
  if (typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function') {
    crypto.getRandomValues(bytes);
  } else {
    for (let i = 0; i < 16; i += 1) bytes[i] = Math.floor(Math.random() * 256);
  }
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

function openDb() {
  if (typeof indexedDB === 'undefined') {
    return Promise.reject(new Error('IndexedDB is unavailable in this environment'));
  }

  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, DB_VERSION);

    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(DELIVERIES_STORE)) {
        const deliveries = db.createObjectStore(DELIVERIES_STORE, { keyPath: 'scopedKey' });
        deliveries.createIndex('by_agent_date', ['agentKey', 'date'], { unique: false });
        deliveries.createIndex('by_agent', 'agentKey', { unique: false });
      }
      if (!db.objectStoreNames.contains(EVENTS_STORE)) {
        const events = db.createObjectStore(EVENTS_STORE, { keyPath: 'eventId' });
        events.createIndex('by_agent', 'agentKey', { unique: false });
      }
    };

    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error || new Error('Failed to open IndexedDB'));
  });
}

function txPromise(tx) {
  return new Promise((resolve, reject) => {
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error || new Error('IndexedDB transaction failed'));
    tx.onabort = () => reject(tx.error || new Error('IndexedDB transaction aborted'));
  });
}

function reqPromise(req) {
  return new Promise((resolve, reject) => {
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error || new Error('IndexedDB request failed'));
  });
}

function sanitizeDeliveryForOffline(order, agentKey) {
  return {
    scopedKey: `${agentKey}::${order.orderId}`,
    agentKey,
    orderId: order.orderId,
    name: order.name,
    address: order.address,
    lat: order.lat,
    lng: order.lng,
    date: order.date,
    slotStart: order.slotStart,
    status: order.status,
    risk: order.risk || 'unknown',
    riskScore: order.riskScore ?? null,
    riskReason: Array.isArray(order.riskReason) ? order.riskReason : [],
    visibilityM: order.visibilityM ?? null,
    forecastSource: order.forecastSource || 'missing',
    forecastFetchedAt: order.forecastFetchedAt || null,
    forecastStale: Boolean(order.forecastStale),
    failedAttempts: Number(order.failedAttempts || 0),
    version: Number(order.version || 1),
    agentId: order.agentId || agentKey,
    isMock: Boolean(order.isMock),
    isSample: Boolean(order.isSample),
    cachedAt: new Date().toISOString(),
  };
}

export async function saveAssignedDeliveries(agentKey, date, orders = []) {
  if (!agentKey || !date) return;
  const db = await openDb();
  const tx = db.transaction(DELIVERIES_STORE, 'readwrite');
  const store = tx.objectStore(DELIVERIES_STORE);
  const index = store.index('by_agent_date');

  // Remove stale cached entries for this agent + date before writing fresh ones.
  const existingKeys = await reqPromise(index.getAllKeys([agentKey, date]));
  for (const key of existingKeys) {
    store.delete(key);
  }
  for (const order of orders) {
    store.put(sanitizeDeliveryForOffline(order, agentKey));
  }
  await txPromise(tx);
  db.close();
}

export async function loadAssignedDeliveries(agentKey, date) {
  if (!agentKey || !date) return [];
  const db = await openDb();
  const tx = db.transaction(DELIVERIES_STORE, 'readonly');
  const index = tx.objectStore(DELIVERIES_STORE).index('by_agent_date');
  const records = await reqPromise(index.getAll([agentKey, date]));
  await txPromise(tx);
  db.close();
  return records.sort(
    (a, b) => a.slotStart.localeCompare(b.slotStart) || a.orderId.localeCompare(b.orderId),
  );
}

export async function updateCachedDeliveryOrder(agentKey, order) {
  if (!agentKey || !order?.orderId) return;
  const db = await openDb();
  const tx = db.transaction(DELIVERIES_STORE, 'readwrite');
  tx.objectStore(DELIVERIES_STORE).put(sanitizeDeliveryForOffline(order, agentKey));
  await txPromise(tx);
  db.close();
}

export async function enqueueOfflineEvent({
  agentKey,
  orderId,
  orderName,
  expectedVersion,
  type,
  reason = null,
}) {
  if (!agentKey || !orderId || !type) {
    throw new Error('Missing required fields for offline event');
  }
  const now = new Date().toISOString();
  const record = {
    eventId: createUuid(),
    agentKey,
    orderId,
    orderName: orderName || orderId,
    expectedVersion: Number(expectedVersion || 1),
    type,
    reason: reason || null,
    deviceTime: now,
    seq: Date.now(),
    syncStatus: 'pending', // 'pending' | 'synced' | 'conflict' | 'rejected' | 'failed'
    errorMessage: '',
    serverVersion: null,
    updatedAt: now,
  };

  const db = await openDb();
  const tx = db.transaction(EVENTS_STORE, 'readwrite');
  tx.objectStore(EVENTS_STORE).put(record);
  await txPromise(tx);
  db.close();
  return record;
}

export async function listAgentEvents(agentKey) {
  if (!agentKey) return [];
  const db = await openDb();
  const tx = db.transaction(EVENTS_STORE, 'readonly');
  const index = tx.objectStore(EVENTS_STORE).index('by_agent');
  const items = await reqPromise(index.getAll(agentKey));
  await txPromise(tx);
  db.close();

  return items.sort(
    (a, b) =>
      a.deviceTime.localeCompare(b.deviceTime) ||
      (a.seq || 0) - (b.seq || 0) ||
      a.eventId.localeCompare(b.eventId),
  );
}

export async function updateEventStatus(eventId, patch) {
  if (!eventId) return null;
  const db = await openDb();
  const tx = db.transaction(EVENTS_STORE, 'readwrite');
  const store = tx.objectStore(EVENTS_STORE);
  const existing = await reqPromise(store.get(eventId));
  if (!existing) {
    await txPromise(tx);
    db.close();
    return null;
  }
  const updated = {
    ...existing,
    ...patch,
    updatedAt: new Date().toISOString(),
  };
  store.put(updated);
  await txPromise(tx);
  db.close();
  return updated;
}

export async function removeOfflineEvent(eventId) {
  if (!eventId) return;
  const db = await openDb();
  const tx = db.transaction(EVENTS_STORE, 'readwrite');
  tx.objectStore(EVENTS_STORE).delete(eventId);
  await txPromise(tx);
  db.close();
}

export async function clearAgentSensitiveData(agentKey) {
  if (!agentKey) return;
  const db = await openDb();
  const tx = db.transaction([DELIVERIES_STORE, EVENTS_STORE], 'readwrite');
  const dStore = tx.objectStore(DELIVERIES_STORE);
  const eStore = tx.objectStore(EVENTS_STORE);

  const dKeys = await reqPromise(dStore.index('by_agent').getAllKeys(agentKey));
  for (const k of dKeys) dStore.delete(k);

  const eKeys = await reqPromise(eStore.index('by_agent').getAllKeys(agentKey));
  for (const k of eKeys) eStore.delete(k);

  await txPromise(tx);
  db.close();
}

export async function clearAllOfflineData() {
  if (typeof indexedDB === 'undefined') return;
  const db = await openDb();
  const tx = db.transaction([DELIVERIES_STORE, EVENTS_STORE], 'readwrite');
  tx.objectStore(DELIVERIES_STORE).clear();
  tx.objectStore(EVENTS_STORE).clear();
  await txPromise(tx);
  db.close();
}
