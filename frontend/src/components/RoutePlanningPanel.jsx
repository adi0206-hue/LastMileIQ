import { useState } from 'react';
import {
  formatVisibility,
  normalizeDistanceProvider,
  normalizeRiskLevel,
  visibilityZoneLabel,
} from '../utils/weatherFormat';
import RouteMap from './RouteMap';

const ROUTE_SIM_PRESETS = [
  { label: 'Simulate Dense Fog (150m)', value: 150 },
  { label: 'Simulate Moderate Fog (350m)', value: 350 },
];

export default function RoutePlanningPanel({
  day,
  onDayChange,
  agentId,
  onAgentChange,
  availableAgents = ['agent-demo'],
  routeData,
  loadingRoute,
  busy,
  dataSource,
  routeError,
  weather,
  onPlanRoute,
  onSimulateFog,
  onResetFog,
}) {
  const [simVisibility, setSimVisibility] = useState(150);

  const stops = Array.isArray(routeData?.stops) ? routeData.stops : [];
  const warnings = Array.isArray(routeData?.warnings) ? routeData.warnings : [];
  const provider = normalizeDistanceProvider(
    routeData?.distanceProvider,
    routeData?.source,
    dataSource,
  );
  const isRoad =
    typeof routeData?.isRoadRoute === 'boolean' && dataSource !== 'fallback'
      ? routeData.isRoadRoute
      : provider.isRoadRoute;

  const highRiskStops = stops.filter((s) => normalizeRiskLevel(s.risk) === 'high').length;
  const fogActive = weather?.source === 'simulated' || (weather?.activeOverrides?.length || 0) > 0;

  return (
    <section className="route-stack" aria-label="Route planning workspace">
      <section className="panel">
        <div className="weather-header">
          <div>
            <p className="eyebrow">ROUTE OPTIMIZATION · SLOT-PRESERVING</p>
            <h2>Weather-Aware Delivery Route Planner</h2>
            <p className="hint">
              Optimizes stops within scheduled IST slot windows via <code>POST /api/routes/plan</code>.
              Automatically refreshes when fog simulation or customer rescheduling updates orders.
            </p>
          </div>

          <div className="provider-box">
            <span className="provider-label">Distance Provider</span>
            <span
              className={`provider-badge provider-${provider.tone}`}
              data-testid="distance-provider-badge"
            >
              {provider.label}
            </span>
            <span
              className={`pill ${isRoad ? 'forecast-live' : 'forecast-stale'}`}
              data-testid="route-type-badge"
            >
              {isRoad
                ? 'Road network travel distance'
                : 'Estimated straight-line route (not road network)'}
            </span>
          </div>
        </div>

        <div className="route-controls-bar">
          <label>
            Route date
            <input
              type="date"
              aria-label="Route date"
              value={day}
              disabled={busy || loadingRoute}
              onChange={(e) => e.target.value && onDayChange(e.target.value)}
            />
          </label>

          <label>
            Delivery agent
            <select
              aria-label="Delivery agent"
              value={agentId}
              disabled={busy || loadingRoute}
              onChange={(e) => onAgentChange(e.target.value)}
            >
              {availableAgents.map((agent) => {
                const value = typeof agent === 'string' ? agent : agent.id;
                const label =
                  typeof agent === 'string'
                    ? agent
                    : `${agent.displayName || agent.username} (${agent.username})`;
                return (
                  <option key={value} value={value}>
                    {label}
                  </option>
                );
              })}
            </select>
          </label>

          <button
            type="button"
            disabled={busy || loadingRoute}
            onClick={() => onPlanRoute(day, agentId)}
          >
            {loadingRoute ? 'Planning Route…' : 'Plan Optimized Route'}
          </button>
        </div>

        <div className="route-fog-bridge">
          <div className="route-fog-info">
            <strong>Connected Weather Simulation:</strong>{' '}
            <span>
              {fogActive
                ? `Simulated fog active (${formatVisibility(weather?.visibilityM)})`
                : `Weather source: ${weather?.source || 'missing'} (${formatVisibility(weather?.visibilityM)})`}
            </span>
            <small>
              {simVisibility} m ({visibilityZoneLabel(simVisibility)})
            </small>
          </div>
          <div className="route-fog-actions">
            <input
              type="range"
              aria-label="Route fog simulator slider"
              min={50}
              max={1500}
              step={10}
              value={simVisibility}
              disabled={busy || loadingRoute}
              onChange={(e) => setSimVisibility(Number(e.target.value))}
            />
            <button
              type="button"
              className="secondary btn-sm"
              disabled={busy || loadingRoute}
              onClick={() => onSimulateFog({ locationCell: 'ALL', hour: 'ALL', visibilityM: simVisibility })}
            >
              Apply Fog &amp; Re-Plan
            </button>
            {ROUTE_SIM_PRESETS.map((p) => (
              <button
                key={p.value}
                type="button"
                className="secondary btn-sm"
                disabled={busy || loadingRoute}
                onClick={() => {
                  setSimVisibility(p.value);
                  onSimulateFog({ locationCell: 'ALL', hour: 'ALL', visibilityM: p.value });
                }}
              >
                {p.label}
              </button>
            ))}
            <button
              type="button"
              className="secondary btn-sm"
              disabled={busy || loadingRoute}
              onClick={() => onResetFog({ locationCell: 'ALL', hour: 'ALL' })}
            >
              Reset Weather &amp; Re-Plan
            </button>
          </div>
        </div>

        <div className="stats stats-4 route-kpis" aria-label="Route metrics">
          <article className="panel kpi">
            <span>Planned stops</span>
            <strong>{stops.length}</strong>
          </article>
          <article className="panel kpi">
            <span>Total estimated distance</span>
            <strong data-testid="route-distance">
              {routeData ? `${Number(routeData.distanceKm || 0).toFixed(2)} km` : '—'}
            </strong>
          </article>
          <article className="panel kpi">
            <span>Estimated route duration</span>
            <strong>
              {routeData?.estimatedMinutes !== null && routeData?.estimatedMinutes !== undefined
                ? `${routeData.estimatedMinutes} min`
                : '—'}
            </strong>
          </article>
          <article className="panel kpi risk-kpi-high">
            <span>High-risk stops on route</span>
            <strong>{highRiskStops}</strong>
          </article>
        </div>

        {routeError && (
          <div className="error" role="alert">
            {routeError}
          </div>
        )}

        {warnings.length > 0 && (
          <div className="route-warnings-box" role="status" aria-label="Weather delay warnings">
            <strong>Route &amp; Weather Delay Warnings</strong>
            <ul className="reason-list compact">
              {warnings.map((w, idx) => (
                <li key={idx}>{w}</li>
              ))}
            </ul>
          </div>
        )}
      </section>

      {loadingRoute && !routeData ? (
        <section className="panel" role="status">
          Calculating optimized route sequence…
        </section>
      ) : !stops.length ? (
        <section className="panel empty-state">
          <p>
            No active stops found for agent <strong>{agentId}</strong> on <strong>{day}</strong>.
            Select another date or agent, or create orders in Orders &amp; Import.
          </p>
        </section>
      ) : (
        <div className="route-visual-grid">
          <section className="panel">
            <div className="section-head">
              <h2>Interactive Route Map</h2>
              <span className="hint">
                {isRoad ? 'Road travel geometry' : 'Straight-line Haversine segments'}
              </span>
            </div>
            <RouteMap
              depot={routeData?.depot}
              stops={stops}
              routeGeometry={routeData?.routeGeometry}
              isRoadRoute={isRoad}
            />
          </section>

          <section className="panel">
            <h2>Optimized Delivery Sequence</h2>
            <p className="hint">
              Scheduled time slots are preserved first, then stops are ordered for shortest path.
            </p>
            <ol className="stop-sequence-list" aria-label="Optimized delivery sequence">
              {stops.map((stop, idx) => {
                const risk = normalizeRiskLevel(stop.risk);
                const seq = stop.sequence ?? idx + 1;
                return (
                  <li
                    key={stop.orderId || seq}
                    className={`stop-card ${risk === 'high' ? 'stop-card-high-risk' : ''}`}
                  >
                    <div className="stop-card-head">
                      <div className="stop-title-row">
                        <span className={`stop-seq-badge risk-pin-${risk}`}>#{seq}</span>
                        <div>
                          <strong>{stop.name}</strong>
                          <small>{stop.address}</small>
                        </div>
                      </div>
                      <span className={`pill risk-${risk}`}>
                        {risk}
                        {stop.riskScore !== null && stop.riskScore !== undefined
                          ? ` · ${stop.riskScore}`
                          : ''}
                      </span>
                    </div>

                    <div className="stop-meta-row">
                      <span>Slot: {stop.slotStart} IST</span>
                      {stop.estimatedArrivalTime && (
                        <span>
                          <strong>ETA: {stop.estimatedArrivalTime} IST</strong>
                        </span>
                      )}
                      {stop.estimatedTravelMinutes !== undefined &&
                        stop.estimatedTravelMinutes !== null && (
                          <span>Travel: ~{stop.estimatedTravelMinutes} min</span>
                        )}
                      <span>Visibility: {formatVisibility(stop.visibilityM)}</span>
                      {stop.legDistanceKm !== undefined && stop.legDistanceKm !== null && (
                        <span>
                          Leg: {stop.legDistanceKm} km ({isRoad ? 'road' : 'straight-line'})
                        </span>
                      )}
                      {stop.fogDelayMinutes > 0 && (
                        <span className="delay-chip">+{stop.fogDelayMinutes}m fog delay</span>
                      )}
                    </div>

                    {stop.warning && <p className="stop-warning-text">{stop.warning}</p>}
                  </li>
                );
              })}
            </ol>
          </section>
        </div>
      )}
    </section>
  );
}
