/**
 * Client-side idempotency key helpers for safe order creation and CSV import retries.
 * Reuses the exact same key when retrying an identical submission, and generates a
 * fresh UUID when the payload changes or after a submission succeeds.
 */

export function newIdempotencyKey() {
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

export function stablePayloadFingerprint(value) {
  if (value === null || value === undefined) return String(value);
  if (typeof value !== 'object') return JSON.stringify(value);
  if (Array.isArray(value)) {
    return `[${value.map((item) => stablePayloadFingerprint(item)).join(',')}]`;
  }
  const keys = Object.keys(value).sort();
  return `{${keys.map((k) => `${JSON.stringify(k)}:${stablePayloadFingerprint(value[k])}`).join(',')}}`;
}

export class IdempotencyKeyTracker {
  constructor() {
    this.fingerprint = null;
    this.key = null;
  }

  getKeyFor(payload) {
    const nextFp = stablePayloadFingerprint(payload);
    if (this.fingerprint === nextFp && this.key) {
      return { key: this.key, reused: true };
    }
    this.fingerprint = nextFp;
    this.key = newIdempotencyKey();
    return { key: this.key, reused: false };
  }

  reset() {
    this.fingerprint = null;
    this.key = null;
  }
}
