import { useRef, useState } from 'react';
import { IdempotencyKeyTracker } from '../utils/idempotency';

export function validateOrderInput(fields) {
  const name = (fields.name || '').trim();
  const contact = (fields.contact || '').trim();
  const address = (fields.address || '').trim();
  const lat = Number(fields.lat);
  const lng = Number(fields.lng);
  const slotStart = (fields.slotStart || '').trim();

  if (!name || name.length > 100) return 'Customer name must be 1–100 characters.';
  const digits = contact.replace(/\D/g, '');
  if (!/^[+0-9 ()-]{7,25}$/.test(contact) || digits.length < 7 || digits.length > 15) {
    return 'Contact must be a valid phone number (7–15 digits).';
  }
  if (!address || address.length > 300) return 'Address must be 1–300 characters.';
  if (!Number.isFinite(lat) || lat < -90 || lat > 90) return 'Latitude must be between -90 and 90.';
  if (!Number.isFinite(lng) || lng < -180 || lng > 180) return 'Longitude must be between -180 and 180.';
  if (!/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(slotStart)) return 'Slot start must be HH:MM (24-hour IST).';
  return '';
}

export default function OrderForm({ day, busy, onSubmit }) {
  const formRef = useRef(null);
  const idemTracker = useRef(new IdempotencyKeyTracker());
  const [validationError, setValidationError] = useState('');
  const [retryInfo, setRetryInfo] = useState('');

  async function submit(e) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    const payload = {
      ...Object.fromEntries(form),
      date: day,
      sample: form.has('sample'),
    };
    const err = validateOrderInput(payload);
    if (err) {
      setValidationError(err);
      return;
    }
    setValidationError('');

    const { key, reused } = idemTracker.current.getKeyFor(payload);
    setRetryInfo(
      reused
        ? `Retrying identical order with same Idempotency-Key (${key.slice(0, 8)}…).`
        : '',
    );

    const ok = await onSubmit(payload, key);
    if (ok) {
      idemTracker.current.reset();
      setRetryInfo('');
      if (formRef.current) formRef.current.reset();
    }
  }

  function handleFieldChange() {
    if (retryInfo) setRetryInfo('');
  }

  return (
    <form ref={formRef} onSubmit={submit} onChange={handleFieldChange} noValidate>
      <div className="fields">
        <label>
          Customer name
          <input required name="name" maxLength={100} placeholder="Asha Verma" />
        </label>
        <label>
          Contact
          <input required name="contact" type="tel" maxLength={25} placeholder="9876543210" />
        </label>
      </div>
      <label>
        Address
        <input required name="address" maxLength={300} placeholder="12 MG Road, Agra" />
      </label>
      <div className="fields">
        <label>
          Latitude
          <input required name="lat" type="number" step="any" min="-90" max="90" placeholder="27.175" />
        </label>
        <label>
          Longitude
          <input required name="lng" type="number" step="any" min="-180" max="180" placeholder="78.015" />
        </label>
      </div>
      <label>
        Slot start (IST)
        <input name="slotStart" type="time" required />
      </label>
      <label className="check">
        <input name="sample" type="checkbox" /> Sample order
      </label>
      {retryInfo && <small className="hint">{retryInfo}</small>}
      {validationError && (
        <div role="alert" className="error">
          {validationError}
        </div>
      )}
      <button disabled={busy}>{busy ? 'Creating…' : 'Create order'}</button>
    </form>
  );
}
