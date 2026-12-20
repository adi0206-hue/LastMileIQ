import { useCallback, useEffect, useMemo, useState } from 'react';
import { useParams, useSearchParams } from 'react-router-dom';
import {
  classifyRescheduleErrorCode,
  getReschedulePortal,
  submitReschedule,
} from '../api';
import { formatVisibility, normalizeRiskLevel } from '../utils/weatherFormat';

function validateAddressCoords(address, lat, lng) {
  const cleanAddress = String(address || '').trim();
  if (!cleanAddress || cleanAddress.length > 300) {
    return 'Delivery address must be between 1 and 300 characters.';
  }
  if (lat === '' || lat === null || lat === undefined || lng === '' || lng === null || lng === undefined) {
    return 'Valid latitude and longitude coordinates are required when updating your address.';
  }
  const nLat = Number(lat);
  const nLng = Number(lng);
  if (!Number.isFinite(nLat) || nLat < -90 || nLat > 90) {
    return 'Latitude must be a number between -90 and 90.';
  }
  if (!Number.isFinite(nLng) || nLng < -180 || nLng > 180) {
    return 'Longitude must be a number between -180 and 180.';
  }
  return '';
}

export default function CustomerReschedulePage() {
  const { id: orderId } = useParams();
  const [searchParams] = useSearchParams();
  // Keep raw token strictly in component memory; never log or persist to storage.
  const token = useMemo(() => searchParams.get('token') || '', [searchParams]);

  const [portal, setPortal] = useState(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [fatalState, setFatalState] = useState(null); // 'invalid' | 'expired' | 'error'
  const [errorBanner, setErrorBanner] = useState('');
  const [slotFullError, setSlotFullError] = useState('');
  const [successResult, setSuccessResult] = useState(null);

  const [editingAddress, setEditingAddress] = useState(false);
  const [address, setAddress] = useState('');
  const [lat, setLat] = useState('');
  const [lng, setLng] = useState('');
  const [geoMessage, setGeoMessage] = useState('');

  const loadPortal = useCallback(async () => {
    if (!orderId || !token) {
      setFatalState('invalid');
      setErrorBanner('This rescheduling link is missing a valid security token.');
      setLoading(false);
      return;
    }

    setLoading(true);
    setErrorBanner('');
    setSlotFullError('');
    setFatalState(null);

    try {
      const data = await getReschedulePortal(orderId, token);
      setPortal(data);
      setAddress(data.address || '');
      setLat(data.lat !== undefined && data.lat !== null ? String(data.lat) : '');
      setLng(data.lng !== undefined && data.lng !== null ? String(data.lng) : '');
    } catch (err) {
      const kind = classifyRescheduleErrorCode(err.status, err.message, err.code);
      if (kind === 'expired') {
        setFatalState('expired');
        setErrorBanner(err.message || 'This rescheduling link has expired.');
      } else if (kind === 'invalid') {
        setFatalState('invalid');
        setErrorBanner(err.message || 'This rescheduling link is invalid or has already been used.');
      } else {
        setFatalState('error');
        setErrorBanner(err.message || 'Unable to load rescheduling details.');
      }
    } finally {
      setLoading(false);
    }
  }, [orderId, token]);

  useEffect(() => {
    loadPortal();
  }, [loadPortal]);

  function buildAddressPayloadIfChanged() {
    if (!portal) return {};
    const changed =
      editingAddress ||
      address.trim() !== String(portal.address || '').trim() ||
      Number(lat) !== Number(portal.lat) ||
      Number(lng) !== Number(portal.lng);

    if (!changed) return {};
    const err = validateAddressCoords(address, lat, lng);
    if (err) {
      throw new Error(err);
    }
    return {
      address: address.trim(),
      lat: Number(lat),
      lng: Number(lng),
    };
  }

  async function handleAction(actionPayload) {
    setSubmitting(true);
    setErrorBanner('');
    setSlotFullError('');
    try {
      const addrPatch = buildAddressPayloadIfChanged();
      const result = await submitReschedule(orderId, {
        token,
        expectedVersion: portal?.version,
        ...actionPayload,
        ...addrPatch,
      });
      setSuccessResult(result);
    } catch (err) {
      const kind = classifyRescheduleErrorCode(err.status, err.message, err.code);
      if (kind === 'expired') {
        setFatalState('expired');
        setErrorBanner(err.message || 'This rescheduling link has expired.');
      } else if (kind === 'invalid') {
        setFatalState('invalid');
        setErrorBanner(err.message || 'This rescheduling link is invalid or has already been used.');
      } else if (kind === 'full_slot' || kind === 'conflict') {
        setSlotFullError(
          err.message || 'That delivery slot just filled up. Please refresh and select another slot.',
        );
      } else {
        setErrorBanner(err.message || 'Could not save your delivery preference.');
      }
    } finally {
      setSubmitting(false);
    }
  }

  function handleSaveAddressOnly(e) {
    e.preventDefault();
    const err = validateAddressCoords(address, lat, lng);
    if (err) {
      setErrorBanner(err);
      return;
    }
    handleAction({ action: 'correct_address' });
  }

  function useCurrentLocation() {
    setGeoMessage('');
    if (!navigator.geolocation) {
      setGeoMessage('Browser geolocation is unavailable. Enter latitude and longitude manually.');
      return;
    }
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        setLat(pos.coords.latitude.toFixed(6));
        setLng(pos.coords.longitude.toFixed(6));
        setGeoMessage('Coordinates updated from device location.');
      },
      () => {
        setGeoMessage('Could not read GPS location. Please enter coordinates manually.');
      },
      { enableHighAccuracy: true, timeout: 8000 },
    );
  }

  const currentRisk = normalizeRiskLevel(portal?.risk);
  const recommendedSlots = Array.isArray(portal?.recommendedSlots) ? portal.recommendedSlots : [];

  return (
    <div className="customer-shell">
      <header className="customer-header">
        <div className="brand-wrap">
          <div className="brand">LastMileIQ</div>
          <span className="mode-badge mode-local">Customer Delivery Portal</span>
        </div>
      </header>

      <main className="customer-main">
        {loading && (
          <section className="panel customer-card" role="status">
            <p className="eyebrow">SECURE DELIVERY LINK</p>
            <h1>Checking your delivery details…</h1>
            <p>Verifying your rescheduling link without requiring a login.</p>
          </section>
        )}

        {!loading && fatalState && (
          <section className="panel customer-card state-card" role="alert">
            <p className="eyebrow">
              {fatalState === 'expired' ? 'LINK EXPIRED' : fatalState === 'invalid' ? 'INVALID LINK' : 'UNAVAILABLE'}
            </p>
            <h1>
              {fatalState === 'expired'
                ? 'This rescheduling link has expired'
                : fatalState === 'invalid'
                  ? 'Invalid or already used link'
                  : 'Unable to load delivery'}
            </h1>
            <p>{errorBanner}</p>
            <p className="hint">
              {fatalState === 'expired' || fatalState === 'invalid'
                ? 'For security, customer links expire and are single-use. Please contact the sender for a new link.'
                : 'Please check your connection and try again.'}
            </p>
            {fatalState === 'error' && (
              <button type="button" onClick={loadPortal}>
                Try Again
              </button>
            )}
          </section>
        )}

        {!loading && !fatalState && successResult && (
          <section className="panel customer-card state-success" role="status">
            <p className="eyebrow">DELIVERY UPDATED</p>
            <h1>
              {successResult.action === 'reschedule'
                ? 'Delivery slot rescheduled!'
                : successResult.action === 'confirm'
                  ? 'Current slot confirmed!'
                  : 'Delivery address updated!'}
            </h1>
            <p>Thank you. Your delivery preference has been saved.</p>

            <dl className="customer-summary-grid">
              <div>
                <dt>Scheduled Date</dt>
                <dd>{successResult.date || portal?.date}</dd>
              </div>
              <div>
                <dt>Time Slot (IST)</dt>
                <dd>{successResult.slotStart || portal?.slotStart}</dd>
              </div>
              <div className="detail-full">
                <dt>Delivery Address</dt>
                <dd>{successResult.address || portal?.address}</dd>
              </div>
              <div>
                <dt>Confirmation</dt>
                <dd>{successResult.customerConfirmed ? 'Confirmed' : 'Pending'}</dd>
              </div>
              <div>
                <dt>Updated Risk</dt>
                <dd>
                  <span className={`pill risk-${normalizeRiskLevel(successResult.risk)}`}>
                    {normalizeRiskLevel(successResult.risk)}
                    {successResult.riskScore !== null && successResult.riskScore !== undefined
                      ? ` · ${successResult.riskScore}`
                      : ''}
                  </span>
                </dd>
              </div>
            </dl>
          </section>
        )}

        {!loading && !fatalState && !successResult && portal && (
          <>
            <section className="panel customer-card">
              <div className="customer-top">
                <div>
                  <p className="eyebrow">WEATHER-AWARE DELIVERY OPTIONS</p>
                  <h1>Manage your delivery slot</h1>
                  <p>
                    Hello {portal.customerName || 'Customer'} · Order{' '}
                    <code>{portal.orderId}</code>
                  </p>
                </div>
                <span className={`pill risk-${currentRisk}`}>
                  Current risk: {currentRisk}
                  {portal.riskScore !== null && portal.riskScore !== undefined
                    ? ` · ${portal.riskScore}`
                    : ''}
                </span>
              </div>

              <div className="current-slot-box">
                <div>
                  <span className="meta-label">Current Scheduled Slot</span>
                  <strong className="slot-headline">
                    {portal.date} · {portal.slotStart} IST
                  </strong>
                  <small>
                    Visibility:{' '}
                    {portal.visibilityM !== null && portal.visibilityM !== undefined
                      ? formatVisibility(portal.visibilityM)
                      : 'Unknown forecast'}
                  </small>
                </div>
                <button
                  type="button"
                  disabled={submitting}
                  onClick={() => handleAction({ action: 'confirm' })}
                >
                  {submitting ? 'Saving…' : 'Confirm Existing Slot'}
                </button>
              </div>

              <div className="address-summary">
                <div>
                  <span className="meta-label">Current Delivery Address &amp; Coordinates</span>
                  <p className="address-line">{portal.address}</p>
                  <small>
                    Coordinates: {portal.lat}, {portal.lng}
                  </small>
                </div>
                <button
                  type="button"
                  className="secondary btn-sm"
                  disabled={submitting}
                  onClick={() => setEditingAddress((prev) => !prev)}
                >
                  {editingAddress ? 'Hide Address Form' : 'Correct Address / Pin'}
                </button>
              </div>

              {editingAddress && (
                <form className="address-edit-box" onSubmit={handleSaveAddressOnly} noValidate>
                  <h3>Correct Delivery Address &amp; Coordinates</h3>
                  <p className="hint">
                    Address changes require valid latitude and longitude coordinates for accurate
                    routing.
                  </p>
                  <label>
                    Delivery address
                    <input
                      name="address"
                      required
                      maxLength={300}
                      value={address}
                      onChange={(e) => setAddress(e.target.value)}
                    />
                  </label>
                  <div className="fields">
                    <label>
                      Latitude
                      <input
                        name="lat"
                        type="number"
                        step="any"
                        min="-90"
                        max="90"
                        required
                        value={lat}
                        onChange={(e) => setLat(e.target.value)}
                      />
                    </label>
                    <label>
                      Longitude
                      <input
                        name="lng"
                        type="number"
                        step="any"
                        min="-180"
                        max="180"
                        required
                        value={lng}
                        onChange={(e) => setLng(e.target.value)}
                      />
                    </label>
                  </div>
                  <div className="simulator-actions">
                    <button
                      type="button"
                      className="secondary btn-sm"
                      disabled={submitting}
                      onClick={useCurrentLocation}
                    >
                      Use GPS Location
                    </button>
                    <button type="submit" className="secondary" disabled={submitting}>
                      Save Address Only
                    </button>
                  </div>
                  {geoMessage && <small>{geoMessage}</small>}
                </form>
              )}
            </section>

            {errorBanner && (
              <div className="error" role="alert">
                {errorBanner}
              </div>
            )}

            {slotFullError && (
              <div className="fallback-banner" role="alert">
                <div>
                  <strong>Slot Unavailable:</strong> {slotFullError}
                </div>
                <button type="button" className="secondary" disabled={submitting} onClick={loadPortal}>
                  Refresh Available Slots
                </button>
              </div>
            )}

            <section className="panel customer-card">
              <h2>Recommended Alternative Slots</h2>
              <p className="hint">
                Ranked by clearer forecast visibility and available capacity. Slots with unknown
                visibility are labelled distinctly.
              </p>

              {!recommendedSlots.length ? (
                <div className="empty-state">
                  <p>No alternative open slots are currently available. You can confirm your existing slot above.</p>
                </div>
              ) : (
                <div className="slot-grid">
                  {recommendedSlots.map((slot) => {
                    const remaining =
                      slot.remainingCapacity ??
                      Math.max(0, Number(slot.capacity || 8) - Number(slot.booked || 0));
                    const isFull = remaining <= 0;
                    const visKnown =
                      slot.visibilityM !== null && slot.visibilityM !== undefined;
                    const reasons = Array.isArray(slot.reasons) ? slot.reasons : [];

                    return (
                      <article key={`${slot.date}-${slot.slotStart}`} className="slot-option-card">
                        <div className="slot-option-head">
                          <div>
                            <strong>
                              {slot.date} · {slot.slotStart} IST
                            </strong>
                            <small>
                              Capacity: {remaining} / {slot.capacity || 8} left
                            </small>
                          </div>
                          <span
                            className={`pill ${
                              !visKnown
                                ? 'risk-unknown'
                                : slot.visibilityM > 500
                                  ? 'risk-low'
                                  : slot.visibilityM >= 200
                                    ? 'risk-medium'
                                    : 'risk-high'
                            }`}
                          >
                            {visKnown
                              ? `Visibility ${formatVisibility(slot.visibilityM)}`
                              : 'Unknown visibility'}
                          </span>
                        </div>

                        {reasons.length > 0 && (
                          <ul className="reason-list compact">
                            {reasons.map((r, idx) => (
                              <li key={idx}>{r}</li>
                            ))}
                          </ul>
                        )}

                        <button
                          type="button"
                          disabled={submitting || isFull}
                          onClick={() =>
                            handleAction({
                              action: 'reschedule',
                              date: slot.date,
                              slotStart: slot.slotStart,
                            })
                          }
                        >
                          {isFull ? 'Slot Full' : submitting ? 'Booking…' : 'Choose This Slot'}
                        </button>
                      </article>
                    );
                  })}
                </div>
              )}
            </section>
          </>
        )}
      </main>
    </div>
  );
}
