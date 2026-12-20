import { useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  assignOrderToAgent,
  createOrder,
  generateRescheduleLink,
  getOrder,
  getWeather,
  importOrders,
  listAgents,
  listNotifications,
  listOrders,
  planRoute,
  probeBackend,
  refreshWeather,
  replayDlqNotifications,
  resetLocalFallback,
  simulateFog,
  triggerDemoNotificationFailure,
} from '../api';
import { todayIST } from '../adapters/localFallbackStore';
import NotificationReliabilityPanel from '../components/NotificationReliabilityPanel';
import OrderDetailModal from '../components/OrderDetailModal';
import OrderForm from '../components/OrderForm';
import RoutePlanningPanel from '../components/RoutePlanningPanel';
import WeatherIntelligencePanel from '../components/WeatherIntelligencePanel';
import { IdempotencyKeyTracker } from '../utils/idempotency';
import {
  classifyForecastState,
  computeRiskCounts,
  extractLocationCellsAndHours,
  formatVisibility,
  normalizeRiskLevel,
} from '../utils/weatherFormat';

const SAMPLE_DATE = '2026-12-20';
const STATUS_FILTERS = ['all', 'pending', 'delivered', 'failed'];
const RISK_FILTERS = ['all', 'high', 'medium', 'low', 'unknown'];

export default function Dashboard({ activeTab = 'overview', dataSource = 'api' }) {
  const [day, setDay] = useState(todayIST);
  const [items, setItems] = useState([]);
  const [counts, setCounts] = useState({ total: 0, pending: 0, delivered: 0, failed: 0, rescheduled: 0 });
  const [backendProvider, setBackendProvider] = useState(null);
  const [weather, setWeather] = useState(null);
  const [loadingWeather, setLoadingWeather] = useState(false);

  const [statusFilter, setStatusFilter] = useState('all');
  const [riskFilter, setRiskFilter] = useState('all');
  const [searchQuery, setSearchQuery] = useState('');

  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [loadingList, setLoadingList] = useState(false);
  const [sample, setSample] = useState(true);
  const [file, setFile] = useState(null);
  const [selectedOrder, setSelectedOrder] = useState(null);
  // Held strictly in React memory (never persisted to storage or logged).
  const [generatedLink, setGeneratedLink] = useState(null);
  const [notificationsData, setNotificationsData] = useState(null);
  const [loadingNotifications, setLoadingNotifications] = useState(false);
  const [agentsDirectory, setAgentsDirectory] = useState([]);
  const [routeAgentId, setRouteAgentId] = useState('');
  const [routeData, setRouteData] = useState(null);
  const [loadingRoute, setLoadingRoute] = useState(false);
  const [routeError, setRouteError] = useState('');
  const [csvImportResult, setCsvImportResult] = useState(null);
  const [csvRetryHint, setCsvRetryHint] = useState('');

  const sequence = useRef(0);
  const routeSequence = useRef(0);
  const fileInputRef = useRef(null);
  const csvIdemTracker = useRef(new IdempotencyKeyTracker());

  async function refreshRoute(date = day, agentId = routeAgentId) {
    const reqId = ++routeSequence.current;
    setLoadingRoute(true);
    setRouteError('');
    try {
      const data = await planRoute({ date, agentId });
      if (reqId === routeSequence.current) {
        setRouteData(data);
      }
    } catch (err) {
      if (reqId === routeSequence.current) {
        setRouteError(err.message || 'Unable to plan route.');
      }
    } finally {
      if (reqId === routeSequence.current) {
        setLoadingRoute(false);
      }
    }
  }

  async function refresh(date = day) {
    const id = ++sequence.current;
    const rId = ++routeSequence.current;
    setLoadingList(true);
    setLoadingWeather(true);
    setLoadingNotifications(true);
    setLoadingRoute(true);
    setRouteError('');
    try {
      const [ordersRes, weatherRes, notifRes, agentsRes] = await Promise.all([
        listOrders(date),
        getWeather({ date }).catch((wErr) => ({ __weatherError: wErr.message })),
        listNotifications({ date }).catch((nErr) => ({ __notifError: nErr.message })),
        listAgents().catch(() => ({ agents: [] })),
      ]);

      if (id !== sequence.current) return;

      const dirAgents = Array.isArray(agentsRes?.agents) ? agentsRes.agents : [];
      setAgentsDirectory(dirAgents);
      const effectiveAgentId =
        dirAgents.length > 0 && !dirAgents.some((a) => a.id === routeAgentId)
          ? (dirAgents.find((agent) => ordersRes.items.some((order) => order.agentId === agent.id))?.id || dirAgents[0].id)
          : routeAgentId;
      if (effectiveAgentId !== routeAgentId) {
        setRouteAgentId(effectiveAgentId);
      }

      const routeRes = await planRoute({ date, agentId: effectiveAgentId }).catch((rErr) => ({
        __routeError: rErr.message || 'Unable to plan route.',
      }));

      if (id !== sequence.current) return;

      setItems(ordersRes.items);
      setCounts(ordersRes.counts);
      const orderProvider =
        ordersRes.riskProvider ||
        ordersRes.items.find((o) => o.riskProvider)?.riskProvider ||
        null;

      if (weatherRes && !weatherRes.__weatherError) {
        setWeather(weatherRes);
        setBackendProvider(weatherRes.riskProvider || orderProvider);
      } else {
        setWeather(null);
        setBackendProvider(orderProvider);
      }

      if (notifRes && !notifRes.__notifError) {
        setNotificationsData(notifRes);
      } else {
        setNotificationsData(null);
      }

      if (rId === routeSequence.current) {
        if (routeRes && !routeRes.__routeError) {
          setRouteData(routeRes);
        } else {
          setRouteData(null);
          if (routeRes?.__routeError) setRouteError(routeRes.__routeError);
        }
      }
    } catch (err) {
      if (id === sequence.current) {
        setError(err.message);
        setItems([]);
        setCounts({ total: 0, pending: 0, delivered: 0, failed: 0, rescheduled: 0 });
        setWeather(null);
        setNotificationsData(null);
        setRouteData(null);
      }
    } finally {
      if (id === sequence.current) {
        setLoadingList(false);
        setLoadingWeather(false);
        setLoadingNotifications(false);
      }
      if (rId === routeSequence.current) {
        setLoadingRoute(false);
      }
    }
  }

  useEffect(() => {
    setError('');
    refresh(day);
    return () => {
      sequence.current += 1;
      routeSequence.current += 1;
    };
  }, [day]);

  async function add(payload, idempotencyKey) {
    setBusy(true);
    setError('');
    setMessage('');
    try {
      await createOrder(payload, idempotencyKey);
      setMessage('Order created.');
      await refresh();
      return true;
    } catch (err) {
      setError(err.message);
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function upload(e) {
    e.preventDefault();
    if (!file) {
      setError('Please select a CSV file to upload.');
      return;
    }
    setBusy(true);
    setError('');
    setMessage('');
    setCsvImportResult(null);
    try {
      const csvText = await file.text();
      if (!csvText.trim()) {
        setError('Selected CSV file is empty.');
        return;
      }

      const { key, reused } = csvIdemTracker.current.getKeyFor({ csvText, sample });
      setCsvRetryHint(
        reused
          ? `Retried identical CSV upload with same Idempotency-Key (${key.slice(0, 8)}…).`
          : '',
      );

      const result = await importOrders(csvText, sample, key);
      const hasRowErrors = Array.isArray(result.errors) && result.errors.length > 0;
      setCsvImportResult({
        created: result.created,
        errors: result.errors || [],
        idempotencyKey: key,
      });

      if (hasRowErrors) {
        setMessage(
          `Partial CSV import: created ${result.created} order(s), ${result.errors.length} row(s) could not be written.`,
        );
      } else {
        setMessage(`Created ${result.created} order(s).`);
        csvIdemTracker.current.reset();
        setFile(null);
        if (fileInputRef.current) fileInputRef.current.value = '';
      }
      await refresh();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  function buildSimulationTargets(locationCell, hour) {
    // Person 1's FastAPI /api/simulate requires a concrete locationCell (or lat/lng)
    // and either hour="YYYY-MM-DDTHH:00" or date + slotStart="HH:MM".
    if (dataSource !== 'api') {
      return [{ locationCell, hour }];
    }

    const defaultCell = '27.18,78.01';
    const defaultSlots = ['09:00', '12:00', '15:00', '18:00'];

    if (locationCell !== 'ALL' && hour !== 'ALL') {
      return [{ locationCell, slotStart: hour }];
    }

    const pairs = new Map();
    for (const o of items) {
      const cell =
        locationCell !== 'ALL'
          ? locationCell
          : o.locationCell ||
            (Number.isFinite(Number(o.lat)) && Number.isFinite(Number(o.lng))
              ? `${Number(o.lat).toFixed(2)},${Number(o.lng).toFixed(2)}`
              : null);
      const slot = hour !== 'ALL' ? hour : o.slotStart;
      if (cell && slot) {
        pairs.set(`${cell}#${slot}`, { locationCell: cell, slotStart: slot });
      }
    }

    if (pairs.size > 0) {
      return Array.from(pairs.values());
    }

    const targetCell = locationCell !== 'ALL' ? locationCell : defaultCell;
    const targetSlots = hour !== 'ALL' ? [hour] : defaultSlots;
    return targetSlots.map((slotStart) => ({ locationCell: targetCell, slotStart }));
  }

  async function handleSimulate({ locationCell, hour, visibilityM }) {
    setBusy(true);
    setError('');
    setMessage('');
    try {
      const targets = buildSimulationTargets(locationCell, hour);
      let updatedTotal = 0;
      let lastProvider = null;
      for (const t of targets) {
        const res = await simulateFog({
          date: day,
          locationCell: t.locationCell,
          hour: t.hour,
          slotStart: t.slotStart,
          visibilityM,
          clear: false,
        });
        if (res?.riskProvider || res?.riskExecution) {
          lastProvider = res.riskProvider || res.riskExecution;
        }
        if (typeof res?.updatedOrders === 'number') updatedTotal += res.updatedOrders;
      }
      if (lastProvider) setBackendProvider(lastProvider);
      setMessage(
        `Applied simulated fog (${Math.round(visibilityM)} m) and refreshed risks for ${updatedTotal || 'affected'} order(s).`,
      );
      await refresh(day);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleResetSimulation({ locationCell, hour }) {
    setBusy(true);
    setError('');
    setMessage('');
    try {
      const targets = buildSimulationTargets(locationCell, hour);
      let lastProvider = null;
      for (const t of targets) {
        const res = await simulateFog({
          date: day,
          locationCell: t.locationCell,
          hour: t.hour,
          slotStart: t.slotStart,
          clear: true,
        });
        if (res?.riskProvider || res?.riskExecution) {
          lastProvider = res.riskProvider || res.riskExecution;
        }
      }
      if (lastProvider) setBackendProvider(lastProvider);
      setMessage('Cleared simulated fog override and restored live weather evaluation.');
      await refresh(day);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleRefreshOpenMeteo() {
    setBusy(true);
    setError('');
    setMessage('');
    try {
      const res = await refreshWeather(day);
      const checked = res?.checkedCells ?? 0;
      const updated = res?.updatedOrders ?? 0;
      setMessage(`Refreshed Open-Meteo forecasts (${checked} cell(s), updated ${updated} order(s)).`);
      await refresh(day);
    } catch (err) {
      setError(err.message || 'Unable to refresh Open-Meteo forecasts.');
    } finally {
      setBusy(false);
    }
  }

  async function openDetail(orderId) {
    setError('');
    try {
      const detail = await getOrder(orderId);
      setSelectedOrder(detail);
    } catch (err) {
      setError(err.message);
    }
  }

  async function handleGenerateLink(order) {
    setBusy(true);
    setError('');
    setMessage('');
    try {
      const res = await generateRescheduleLink(order.orderId);
      const relativePath =
        res.url && res.url.startsWith('/')
          ? res.url
          : res.token
            ? `/reschedule/${encodeURIComponent(order.orderId)}?token=${encodeURIComponent(res.token)}`
            : res.rescheduleUrl || '';
      const fullUrl =
        relativePath.startsWith('http') ? relativePath : `${window.location.origin}${relativePath}`;
      setGeneratedLink({
        orderId: order.orderId,
        customerName: order.name,
        relativePath,
        fullUrl,
        expiresAt: res.expiresAt || null,
        copied: false,
      });
    } catch (err) {
      setError(err.message || 'Unable to generate rescheduling link.');
    } finally {
      setBusy(false);
    }
  }

  async function copyGeneratedLink() {
    if (!generatedLink?.fullUrl) return;
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(generatedLink.fullUrl);
      }
      setGeneratedLink((prev) => (prev ? { ...prev, copied: true } : prev));
    } catch {
      setMessage('Copy the link from the box below.');
    }
  }

  async function retryBackend() {
    setBusy(true);
    setError('');
    setMessage('');
    const reachable = await probeBackend();
    if (reachable) {
      setMessage('Connected to FastAPI backend at http://localhost:8000.');
      await refresh();
    } else {
      setError(
        'FastAPI backend at http://localhost:8000 is still unavailable. Continuing with temporary mock data.',
      );
    }
    setBusy(false);
  }

  async function clearMockData() {
    resetLocalFallback({ clearOnly: true });
    setSelectedOrder(null);
    setMessage('Cleared temporary mock orders.');
    await refresh();
  }

  async function restoreMockSeed() {
    resetLocalFallback({ clearOnly: false });
    setSelectedOrder(null);
    setMessage('Restored labelled mock sample orders for today.');
    const today = todayIST();
    setDay(today);
    await refresh(today);
  }

  const riskCounts = useMemo(() => computeRiskCounts(items), [items]);
  const { cells: availableCells, hours: availableHours } = useMemo(
    () => extractLocationCellsAndHours(items),
    [items],
  );
  const availableAgents = useMemo(() => {
    if (agentsDirectory.length > 0) {
      return agentsDirectory;
    }
    const set = new Set();
    for (const item of items) {
      if (item.agentId) set.add(item.agentId);
    }
    const ids = Array.from(set).sort();
    return ids.length ? ids : ['agent-demo'];
  }, [agentsDirectory, items]);

  async function handleAssignAgent(orderId, nextAgentId) {
    if (!nextAgentId) return;
    setBusy(true);
    setError('');
    setMessage('');
    try {
      await assignOrderToAgent(orderId, { agentId: nextAgentId });
      setMessage('Assigned delivery order to agent.');
      await refresh(day);
    } catch (err) {
      setError(err.message || 'Unable to assign delivery agent.');
    } finally {
      setBusy(false);
    }
  }

  function handleRouteAgentChange(nextAgent) {
    setRouteAgentId(nextAgent);
    refreshRoute(day, nextAgent);
  }

  const filteredItems = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return items.filter((o) => {
      const statusOk = statusFilter === 'all' || o.status === statusFilter;
      const riskOk = riskFilter === 'all' || normalizeRiskLevel(o.risk) === riskFilter;
      const searchOk =
        !q ||
        o.name?.toLowerCase().includes(q) ||
        o.address?.toLowerCase().includes(q) ||
        o.slotStart?.includes(q) ||
        (Array.isArray(o.riskReason) && o.riskReason.some((r) => r.toLowerCase().includes(q)));
      return statusOk && riskOk && searchOk;
    });
  }, [items, statusFilter, riskFilter, searchQuery]);

  async function handleTriggerDemoFailure() {
    setBusy(true);
    setError('');
    setMessage('');
    try {
      await triggerDemoNotificationFailure({ date: day });
      setMessage(
        'Triggered synthetic demo-only forced notification failure. Inspect the Reliability panel below.',
      );
      await refresh(day);
    } catch (err) {
      setError(err.message || 'Unable to trigger demo notification failure.');
    } finally {
      setBusy(false);
    }
  }

  async function handleReplayDlq() {
    setBusy(true);
    setError('');
    setMessage('');
    try {
      const dlqIds = (notificationsData?.dlqItems || []).map((d) => d.id).filter(Boolean);
      const res = await replayDlqNotifications({ date: day, dlqIds });
      setMessage(`Replayed ${res?.replayed ?? 0} failed/retrying notification(s).`);
      await refresh(day);
    } catch (err) {
      setError(err.message || 'Unable to replay failed notifications.');
    } finally {
      setBusy(false);
    }
  }

  const showForms = activeTab === 'orders';
  const showWeatherPanel = activeTab === 'overview';
  const showRoutePanel = activeTab === 'routes';
  const showReliabilityPanel = activeTab === 'reliability';

  return (
    <main>
      {dataSource === 'fallback' && (
        <div className="fallback-banner" role="status">
          <div>
            <strong>Temporary Mock Data Mode:</strong> FastAPI backend at{' '}
            <code>http://localhost:8000</code> is unreachable. Weather scoring below uses the{' '}
            <strong>Local fallback</strong> rule engine on browser-only mock data (not AWS Lambda).
          </div>
          <div className="fallback-actions">
            <button type="button" className="secondary" disabled={busy} onClick={retryBackend}>
              Retry Backend
            </button>
            <button type="button" className="secondary" disabled={busy} onClick={clearMockData}>
              Clear Mock Data
            </button>
            <button type="button" className="secondary" disabled={busy} onClick={restoreMockSeed}>
              Seed Mock Today
            </button>
          </div>
        </div>
      )}

      <div className="heading">
        <div>
          <p className="eyebrow">OWNER OPERATIONS DASHBOARD</p>
          <h1>Delivery &amp; Weather Risk Overview</h1>
          <p>Weather-aware scheduling, fog risk scoring, and order intake · Asia/Kolkata</p>
        </div>
        <div className="date">
          <label>
            Delivery date
            <input
              type="date"
              value={day}
              required
              disabled={busy}
              onChange={(e) => e.target.value && setDay(e.target.value)}
            />
          </label>
          <button
            type="button"
            className="secondary"
            disabled={busy || day === SAMPLE_DATE}
            onClick={() => setDay(SAMPLE_DATE)}
          >
            Sample date ({SAMPLE_DATE})
          </button>
          <button
            type="button"
            className="secondary"
            disabled={busy || loadingList}
            onClick={() => refresh()}
          >
            {loadingList ? 'Loading…' : 'Refresh'}
          </button>
        </div>
      </div>

      <section className="stats stats-5" aria-label="Delivery summary metrics">
        <article className="panel kpi">
          <span>Total deliveries</span>
          <strong>{counts.total}</strong>
        </article>
        <article className="panel kpi kpi-pending">
          <span>Pending deliveries</span>
          <strong>{counts.pending}</strong>
        </article>
        <article className="panel kpi kpi-delivered">
          <span>Successful deliveries</span>
          <strong>{counts.delivered}</strong>
        </article>
        <article className="panel kpi kpi-failed">
          <span>Failed deliveries</span>
          <strong>{counts.failed}</strong>
        </article>
        <article className="panel kpi kpi-rescheduled">
          <span>Rescheduled deliveries</span>
          <strong>{counts.rescheduled ?? items.filter((x) => Boolean(x.rescheduledAt)).length}</strong>
        </article>
      </section>

      <section className="stats stats-4 risk-kpi-row" aria-label="Weather risk summary metrics">
        <article className="panel kpi risk-kpi-high">
          <span>High-risk deliveries</span>
          <strong>{riskCounts.high}</strong>
        </article>
        <article className="panel kpi risk-kpi-medium">
          <span>Medium-risk deliveries</span>
          <strong>{riskCounts.medium}</strong>
        </article>
        <article className="panel kpi risk-kpi-low">
          <span>Low-risk deliveries</span>
          <strong>{riskCounts.low}</strong>
        </article>
        <article className="panel kpi risk-kpi-unknown">
          <span>Unknown-risk deliveries</span>
          <strong>{riskCounts.unknown}</strong>
        </article>
      </section>

      {error && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
      {message && (
        <div className="notice" role="status">
          {message}
        </div>
      )}

      {generatedLink && (
        <section className="panel reschedule-link-banner" aria-label="Customer rescheduling link">
          <div>
            <strong>Customer Reschedule Link Ready ({generatedLink.customerName})</strong>
            <p className="hint">
              Share this single-use expiring link with the customer (no login required). Token is not
              saved to browser storage.
              {generatedLink.expiresAt ? ` Expires: ${generatedLink.expiresAt}` : ''}
            </p>
            <input
              type="text"
              readOnly
              aria-label="Generated rescheduling URL"
              value={generatedLink.fullUrl}
              onFocus={(e) => e.target.select()}
            />
          </div>
          <div className="fallback-actions">
            <button type="button" onClick={copyGeneratedLink}>
              {generatedLink.copied ? 'Copied!' : 'Copy Link'}
            </button>
            {generatedLink.relativePath.startsWith('/') && (
              <Link className="btn-link secondary" to={generatedLink.relativePath}>
                Open Customer Portal
              </Link>
            )}
            <button
              type="button"
              className="secondary"
              onClick={() => setGeneratedLink(null)}
            >
              Dismiss
            </button>
          </div>
        </section>
      )}

      {showWeatherPanel && (
        <WeatherIntelligencePanel
          weather={weather}
          loadingWeather={loadingWeather}
          busy={busy}
          dataSource={dataSource}
          backendProvider={backendProvider}
          availableCells={availableCells}
          availableHours={availableHours}
          onSimulate={handleSimulate}
          onReset={handleResetSimulation}
          onRefreshWeather={handleRefreshOpenMeteo}
        />
      )}

      {showRoutePanel && (
        <RoutePlanningPanel
          day={day}
          onDayChange={(nextDay) => setDay(nextDay)}
          agentId={routeAgentId}
          onAgentChange={handleRouteAgentChange}
          availableAgents={availableAgents}
          routeData={routeData}
          loadingRoute={loadingRoute}
          busy={busy}
          dataSource={dataSource}
          routeError={routeError}
          weather={weather}
          onPlanRoute={refreshRoute}
          onSimulateFog={handleSimulate}
          onResetFog={handleResetSimulation}
        />
      )}

      {showReliabilityPanel && (
        <NotificationReliabilityPanel
          notificationsData={notificationsData}
          loading={loadingNotifications}
          busy={busy}
          dataSource={dataSource}
          onRefresh={() => refresh(day)}
          onTriggerDemoFailure={handleTriggerDemoFailure}
          onReplayDlq={handleReplayDlq}
        />
      )}

      {showForms && (
        <div className="actions">
          <section className="panel">
            <h2>Add Delivery Order</h2>
            <OrderForm day={day} busy={busy} onSubmit={add} />
          </section>

          <section className="panel">
            <h2>Import Orders (CSV)</h2>
            <p>
              Upload up to 50 deliveries. Exact header:{' '}
              <code>name,contact,address,lat,lng,date,slotStart</code>
            </p>
            <form onSubmit={upload}>
              <input
                ref={fileInputRef}
                type="file"
                accept=".csv,text/csv"
                aria-label="CSV file"
                required
                onChange={(e) => {
                  setFile(e.target.files?.[0] || null);
                  setCsvImportResult(null);
                  setCsvRetryHint('');
                }}
              />
              <label className="check">
                <input
                  type="checkbox"
                  checked={sample}
                  onChange={(e) => {
                    setSample(e.target.checked);
                    setCsvRetryHint('');
                  }}
                />{' '}
                Label imported orders as sample data
              </label>
              {csvRetryHint && <small className="hint">{csvRetryHint}</small>}
              <button disabled={busy || !file}>{busy ? 'Uploading…' : 'Upload orders'}</button>
            </form>
            {csvImportResult && csvImportResult.errors.length > 0 && (
              <div className="partial-csv-box" role="status">
                <strong>
                  Partial import: {csvImportResult.created} created, {csvImportResult.errors.length}{' '}
                  failed
                </strong>
                <ul className="reason-list compact">
                  {csvImportResult.errors.map((rowErr) => (
                    <li key={rowErr.row}>
                      Row {rowErr.row}: {rowErr.error}
                    </li>
                  ))}
                </ul>
                <small>
                  Safe retry guidance: Do not re-upload already created rows in a new file. Retrying
                  this exact submission reuses the same Idempotency-Key; otherwise upload only the
                  corrected failed rows.
                </small>
              </div>
            )}
            <p className="hint">
              Switch the date selector to the date in your CSV (e.g. {SAMPLE_DATE} for{' '}
              <code>data/sample_orders.csv</code>) to view imported rows.
            </p>
          </section>
        </div>
      )}

      <section className="panel">
        <div className="table-toolbar">
          <div>
            <h2>Delivery Orders</h2>
            <p className="hint">
              Showing {filteredItems.length} of {items.length} orders for {day}
            </p>
          </div>
          <div className="toolbar-controls">
            <input
              type="search"
              aria-label="Filter orders"
              placeholder="Search customer, address, reason…"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
            />
            <div className="filter-group">
              <span className="filter-label">Status:</span>
              <div className="filter-pills" role="group" aria-label="Filter by status">
                {STATUS_FILTERS.map((status) => (
                  <button
                    key={status}
                    type="button"
                    className={`secondary btn-sm ${statusFilter === status ? 'filter-active' : ''}`}
                    onClick={() => setStatusFilter(status)}
                  >
                    {status}
                  </button>
                ))}
              </div>
            </div>
            <div className="filter-group">
              <span className="filter-label">Risk:</span>
              <div className="filter-pills" role="group" aria-label="Filter by risk">
                {RISK_FILTERS.map((risk) => (
                  <button
                    key={risk}
                    type="button"
                    className={`secondary btn-sm ${riskFilter === risk ? 'filter-active' : ''}`}
                    onClick={() => setRiskFilter(risk)}
                  >
                    {risk}
                  </button>
                ))}
              </div>
            </div>
          </div>
        </div>

        {loadingList && !items.length ? (
          <p role="status">Loading delivery orders…</p>
        ) : !filteredItems.length ? (
          <div className="empty-state">
            <p>
              {items.length
                ? 'No orders match the current search, status, or risk filter.'
                : `No orders scheduled for ${day}. Switch to Orders & Import to create one or upload a CSV.`}
            </p>
          </div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Customer</th>
                  <th>Slot (IST)</th>
                  <th>Status</th>
                  <th>Risk &amp; Score</th>
                  <th>Visibility &amp; Freshness</th>
                  <th>Risk Reasons</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {filteredItems.map((o) => {
                  const riskLevel = normalizeRiskLevel(o.risk);
                  const forecast = classifyForecastState({
                    source: o.forecastSource,
                    fetchedAt: o.forecastFetchedAt,
                    isStale: o.forecastStale,
                  });
                  const reasons = Array.isArray(o.riskReason) ? o.riskReason : [];

                  return (
                    <tr key={o.orderId}>
                      <td>
                        <strong>{o.name}</strong>
                        <small>{o.address}</small>
                        {o.rescheduledAt && <small className="rescheduled-tag">Rescheduled</small>}
                        {o.customerConfirmed && !o.rescheduledAt && (
                          <small className="confirmed-tag">Customer confirmed</small>
                        )}
                        {o.isMock && <small className="mock-tag">Mock data</small>}
                        {!o.isMock && o.isSample && <small>Sample</small>}
                      </td>
                      <td>{o.slotStart}</td>
                      <td>
                        <span className={`pill status-${o.status}`}>{o.status}</span>
                      </td>
                      <td>
                        <span className={`pill risk-${riskLevel}`}>
                          {riskLevel}
                          {o.riskScore !== null && o.riskScore !== undefined
                            ? ` · ${o.riskScore}`
                            : ' · —'}
                        </span>
                      </td>
                      <td>
                        <div className="weather-cell">
                          <strong>{formatVisibility(o.visibilityM)}</strong>
                          <span className={`pill forecast-${forecast.kind}`}>
                            {forecast.label}
                          </span>
                          <small>{forecast.freshnessText}</small>
                        </div>
                      </td>
                      <td className="reasons-cell">
                        {reasons.length ? (
                          <ul className="reason-list compact">
                            {reasons.map((r, idx) => (
                              <li key={idx}>{r}</li>
                            ))}
                          </ul>
                        ) : (
                          <small>No reasons recorded.</small>
                        )}
                      </td>
                      <td>
                        <div className="row-actions">
                          <button
                            type="button"
                            className="secondary btn-sm"
                            onClick={() => openDetail(o.orderId)}
                          >
                            Details
                          </button>
                          {o.status !== 'delivered' &&
                            (dataSource === 'fallback' ||
                              o.risk === 'high' ||
                              o.status === 'failed') && (
                              <button
                                type="button"
                                className="secondary btn-sm"
                                disabled={busy}
                                onClick={() => handleGenerateLink(o)}
                              >
                                Reschedule Link
                              </button>
                            )}
                          {agentsDirectory.length > 0 && o.status !== 'delivered' && (
                            <select
                              aria-label={`Assign agent for ${o.name}`}
                              className="assign-select"
                              value={o.agentId || ''}
                              disabled={busy}
                              onChange={(e) => handleAssignAgent(o.orderId, e.target.value)}
                            >
                              <option value="">Assign agent…</option>
                              {agentsDirectory.map((ag) => (
                                <option key={ag.id} value={ag.id}>
                                  {ag.displayName || ag.username}
                                </option>
                              ))}
                            </select>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <OrderDetailModal
        order={selectedOrder}
        dataSource={dataSource}
        onClose={() => setSelectedOrder(null)}
      />
    </main>
  );
}
