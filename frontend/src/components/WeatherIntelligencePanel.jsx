import { useState } from 'react';
import {
  classifyForecastState,
  formatVisibility,
  normalizeRiskProvider,
  visibilityZoneLabel,
} from '../utils/weatherFormat';

const PRESETS = [
  { label: 'Dense Fog (150m)', value: 150 },
  { label: 'Moderate Fog (350m)', value: 350 },
  { label: 'Clear Sky (1200m)', value: 1200 },
];

export default function WeatherIntelligencePanel({
  weather,
  loadingWeather,
  busy,
  dataSource,
  backendProvider,
  availableCells = [],
  availableHours = [],
  onSimulate,
  onReset,
  onRefreshWeather,
}) {
  const [visibilityM, setVisibilityM] = useState(150);
  const [locationCell, setLocationCell] = useState('ALL');
  const [hour, setHour] = useState('ALL');

  const providerLoading =
    loadingWeather && !weather?.riskProvider && !backendProvider && dataSource === 'api';
  const provider = normalizeRiskProvider(
    weather?.riskProvider || backendProvider,
    dataSource,
  );
  const forecastState = classifyForecastState({
    source: weather?.source,
    fetchedAt: weather?.fetchedAt,
    isStale: weather?.isStale,
  });

  const activeOverridesCount = weather?.activeOverrides?.length || 0;
  const hasSimulation =
    forecastState.kind === 'simulated' || activeOverridesCount > 0;

  async function applySimulation(e) {
    e.preventDefault();
    await onSimulate({ locationCell, hour, visibilityM });
  }

  async function applyPreset(val) {
    setVisibilityM(val);
    await onSimulate({ locationCell, hour, visibilityM: val });
  }

  async function handleReset() {
    await onReset({ locationCell, hour });
  }

  return (
    <section className="panel weather-panel" aria-label="Weather and risk intelligence">
      <div className="weather-header">
        <div>
          <p className="eyebrow">WEATHER &amp; AWS LAMBDA RISK ENGINE</p>
          <h2>Fog Risk Scoring &amp; Simulation</h2>
          <p className="hint">
            All risk scoring requests flow through FastAPI (<code>/api/weather</code> &amp;{' '}
            <code>/api/simulate</code>) without direct AWS calls from the browser.
          </p>
        </div>

        <div className="provider-box">
          <span className="provider-label">Risk Calculation Provider</span>
          <span
            className={`provider-badge ${providerLoading ? 'provider-loading' : `provider-${provider.tone}`}`}
            data-testid="risk-provider-badge"
          >
            {providerLoading ? 'Checking backend…' : provider.label}
          </span>
          {!providerLoading && provider.id === 'aws_lambda' && weather?.lambdaFunctionName && (
            <small>Function: {weather.lambdaFunctionName}</small>
          )}
          {!providerLoading && provider.id === 'local_risk_engine' && (
            <small>FastAPI local rule engine (AWS Lambda disabled)</small>
          )}
          {!providerLoading && provider.id === 'local_fallback' && (
            <small>Browser fallback mode (FastAPI offline)</small>
          )}
        </div>
      </div>

      <div className="weather-grid">
        <div className="weather-status-card">
          <div className="weather-metric-row">
            <div>
              <span className="meta-label">Active Visibility</span>
              <strong className="visibility-readout">
                {loadingWeather ? 'Updating…' : formatVisibility(weather?.visibilityM)}
              </strong>
            </div>
            <div>
              <span className="meta-label">Forecast Source</span>
              <span className={`pill forecast-${forecastState.kind}`} data-testid="weather-source-badge">
                {forecastState.label}
              </span>
            </div>
            <div>
              <span className="meta-label">Forecast Freshness</span>
              <strong>{forecastState.freshnessText}</strong>
              {weather?.fetchedAt && <small>{weather.fetchedAt}</small>}
            </div>
          </div>

          <div className="scoring-architecture">
            <div className="arch-flow">
              <span className="arch-node">React UI</span>
              <span aria-hidden="true">→</span>
              <span className="arch-node">FastAPI /api</span>
              <span aria-hidden="true">→</span>
              <span className={`arch-node arch-${provider.tone}`}>
                {provider.label}
              </span>
            </div>
            <div className="rule-legend" aria-label="Risk scoring rules">
              <span className="rule-chip risk-high">&lt;200m: +60 pts (High ≥60)</span>
              <span className="rule-chip risk-medium">200–500m: +35 pts (Med 35–59)</span>
              <span className="rule-chip risk-low">&gt;500m: +0 pts (Low &lt;35)</span>
              <span className="rule-chip risk-unknown">No forecast: Unknown</span>
              <span className="rule-chip">+10 failed attempt (cap 20) · +10 unconfirmed · +10 incomplete</span>
            </div>
          </div>
        </div>

        <form className="simulator-card" onSubmit={applySimulation}>
          <div className="simulator-top">
            <div>
              <h3>Fog Visibility Simulator</h3>
              <p className="hint">
                Slide visibility down to simulate dense winter fog and trigger automatic risk
                recalculation across scheduled orders.
              </p>
            </div>
            {hasSimulation && <span className="pill forecast-simulated">Override active</span>}
          </div>

          <div className="fields">
            <label>
              Location cell
              <select
                aria-label="Simulation location cell"
                value={locationCell}
                disabled={busy}
                onChange={(e) => setLocationCell(e.target.value)}
              >
                <option value="ALL">All active cells</option>
                {availableCells.map((cell) => (
                  <option key={cell} value={cell}>
                    {cell}
                  </option>
                ))}
              </select>
            </label>

            <label>
              Slot hour (IST)
              <select
                aria-label="Simulation slot hour"
                value={hour}
                disabled={busy}
                onChange={(e) => setHour(e.target.value)}
              >
                <option value="ALL">All delivery slots</option>
                {availableHours.map((h) => (
                  <option key={h} value={h}>
                    {h}
                  </option>
                ))}
              </select>
            </label>
          </div>

          <label className="slider-label">
            <span className="slider-head">
              <span>Simulated visibility: <strong>{visibilityM} m</strong></span>
              <span className="hint">{visibilityZoneLabel(visibilityM)}</span>
            </span>
            <input
              type="range"
              aria-label="Fog visibility slider (meters)"
              min={50}
              max={1500}
              step={10}
              value={visibilityM}
              disabled={busy}
              onChange={(e) => setVisibilityM(Number(e.target.value))}
            />
          </label>

          <div className="preset-row">
            {PRESETS.map((preset) => (
              <button
                key={preset.value}
                type="button"
                className="secondary btn-sm"
                disabled={busy}
                onClick={() => applyPreset(preset.value)}
              >
                {preset.label}
              </button>
            ))}
          </div>

          <div className="simulator-actions">
            <button type="submit" disabled={busy}>
              {busy ? 'Recalculating…' : 'Apply Fog Simulation'}
            </button>
            <button
              type="button"
              className="secondary"
              disabled={busy}
              onClick={handleReset}
            >
              Reset to Live Weather
            </button>
            {onRefreshWeather && (
              <button
                type="button"
                className="secondary"
                disabled={busy}
                onClick={onRefreshWeather}
              >
                Refresh Open-Meteo
              </button>
            )}
          </div>
        </form>
      </div>
    </section>
  );
}
