import { useMemo, useState } from 'react';
import {
  computeNotificationCounts,
  normalizeNotificationProvider,
  normalizeNotificationStatus,
  normalizeRiskLevel,
} from '../utils/weatherFormat';

const STATUS_FILTERS = ['all', 'pending', 'processing', 'successful', 'retrying', 'failed'];

export default function NotificationReliabilityPanel({
  notificationsData,
  loading,
  busy,
  dataSource,
  onRefresh,
  onTriggerDemoFailure,
  onReplayDlq,
}) {
  const [statusFilter, setStatusFilter] = useState('all');
  const [highRiskOnly, setHighRiskOnly] = useState(false);

  const items = Array.isArray(notificationsData?.items) ? notificationsData.items : [];
  const counts = useMemo(() => computeNotificationCounts(items), [items]);

  const providerLoading = loading && !notificationsData?.provider && dataSource === 'api';
  const provider = normalizeNotificationProvider(notificationsData?.provider, dataSource);
  const dlq = notificationsData?.dlqMetrics || null;

  const filteredItems = useMemo(() => {
    return items.filter((item) => {
      const statusOk =
        statusFilter === 'all' || normalizeNotificationStatus(item.status) === statusFilter;
      const riskOk = !highRiskOnly || normalizeRiskLevel(item.risk) === 'high';
      return statusOk && riskOk;
    });
  }, [items, statusFilter, highRiskOnly]);

  const highRiskCount = useMemo(
    () => items.filter((i) => normalizeRiskLevel(i.risk) === 'high').length,
    [items],
  );

  return (
    <section className="reliability-stack" aria-label="Notification reliability dashboard">
      <section className="panel">
        <div className="weather-header">
          <div>
            <p className="eyebrow">NOTIFICATION RELIABILITY · OUTBOX / SQS / SNS / DLQ</p>
            <h2>Notification Pipeline &amp; Dead-Letter Queue</h2>
            <p className="hint">
              All queue, delivery, and DLQ telemetry is fetched strictly through authorized FastAPI
              endpoints (<code>/api/notifications</code>). React never accesses SQS, SNS, or
              CloudWatch directly.
            </p>
          </div>

          <div className="provider-box">
            <span className="provider-label">Active Notification Provider</span>
            <span
              className={`provider-badge ${providerLoading ? 'provider-loading' : `provider-${provider.tone}`}`}
              data-testid="notification-provider-badge"
            >
              {providerLoading ? 'Checking backend…' : provider.label}
            </span>
            {!providerLoading && provider.id === 'aws_sqs_sns' && (
              <small>
                {notificationsData?.queueName ? `Queue: ${notificationsData.queueName}` : 'SQS -> Lambda -> SNS active'}
              </small>
            )}
            {!providerLoading && provider.id === 'local_simulation' && (
              <small>Local simulation active (no live AWS SQS/SNS)</small>
            )}
          </div>
        </div>

        <div className="scoring-architecture">
          <div className="arch-flow" aria-label="Notification delivery architecture">
            <span className="arch-node">FastAPI Outbox</span>
            <span aria-hidden="true">→</span>
            {provider.id === 'aws_sqs_sns' ? (
              <>
                <span className="arch-node arch-aws">Amazon SQS</span>
                <span aria-hidden="true">→</span>
                <span className="arch-node arch-aws">Notification Lambda</span>
                <span aria-hidden="true">→</span>
                <span className="arch-node arch-aws">Amazon SNS</span>
                <span aria-hidden="true">·</span>
                <span className="arch-node">DLQ (3 receives) + CloudWatch Alarm</span>
              </>
            ) : (
              <span className="arch-node">Local Simulation Worker (SQS/SNS disabled)</span>
            )}
          </div>
        </div>

        <div className="stats stats-5 reliability-kpis" aria-label="Notification status metrics">
          <article className="panel kpi">
            <span>Pending</span>
            <strong>{counts.pending}</strong>
          </article>
          <article className="panel kpi">
            <span>Processing</span>
            <strong>{counts.processing}</strong>
          </article>
          <article className="panel kpi kpi-delivered">
            <span>Successful</span>
            <strong>{counts.successful}</strong>
          </article>
          <article className="panel kpi kpi-pending">
            <span>Retrying</span>
            <strong>{counts.retrying}</strong>
          </article>
          <article className="panel kpi kpi-failed">
            <span>Failed / DLQ</span>
            <strong>{counts.failed}</strong>
          </article>
        </div>

        <div className="weather-grid">
          <div className="weather-status-card" aria-label="Dead-letter queue metrics">
            <h3>Dead-Letter Queue (DLQ) &amp; CloudWatch Metrics</h3>
            {dlq ? (
              <dl className="detail-grid">
                <div>
                  <dt>DLQ Queue</dt>
                  <dd>{dlq.dlqName || 'Reported by backend'}</dd>
                </div>
                <div>
                  <dt>DLQ Messages Visible</dt>
                  <dd>
                    <strong>
                      {dlq.approximateNumberOfMessages !== null &&
                      dlq.approximateNumberOfMessages !== undefined
                        ? dlq.approximateNumberOfMessages
                        : 'Not reported'}
                    </strong>
                  </dd>
                </div>
                <div>
                  <dt>Main Queue Depth</dt>
                  <dd>
                    {dlq.mainQueueDepth !== null && dlq.mainQueueDepth !== undefined
                      ? dlq.mainQueueDepth
                      : 'Not reported'}
                  </dd>
                </div>
                <div>
                  <dt>CloudWatch Alarm State</dt>
                  <dd>
                    <span
                      className={`pill ${
                        dlq.alarmState === 'ALARM'
                          ? 'risk-high'
                          : dlq.alarmState === 'OK'
                            ? 'risk-low'
                            : 'risk-unknown'
                      }`}
                    >
                      {dlq.alarmState || 'Not reported'}
                    </span>
                  </dd>
                </div>
              </dl>
            ) : (
              <div className="empty-state" data-testid="dlq-unavailable">
                <p>
                  DLQ &amp; CloudWatch metrics are unavailable (not reported by backend or running in
                  Local simulation). Metrics are never fabricated.
                </p>
              </div>
            )}
          </div>

          <div className="simulator-card">
            <div className="simulator-top">
              <div>
                <h3>Demo-Only Failure Controls</h3>
                <p className="hint">
                  Triggers a synthetic <strong>demo-only forced failure</strong> notification to
                  verify retry &amp; DLQ visibility. Never used for real customer alerts.
                </p>
              </div>
              <span className="pill demo-failure-pill">Demo-only</span>
            </div>

            <div className="simulator-actions">
              <button
                type="button"
                className="danger-btn"
                disabled={busy || notificationsData?.allowDemoForcedFailure === false}
                title={
                  notificationsData?.allowDemoForcedFailure === false
                    ? 'Set ALLOW_DEMO_FORCED_FAILURE=true on backend to enable forced DLQ failure'
                    : 'Trigger a synthetic demo-only forced failure'
                }
                onClick={onTriggerDemoFailure}
              >
                Simulate Demo Failure
              </button>
              <button
                type="button"
                className="secondary"
                disabled={busy}
                onClick={onReplayDlq}
              >
                Replay Failed / DLQ
              </button>
              <button
                type="button"
                className="secondary"
                disabled={busy || loading}
                onClick={onRefresh}
              >
                {loading ? 'Refreshing…' : 'Refresh Events'}
              </button>
            </div>
            {notificationsData?.allowDemoForcedFailure === false && (
              <small className="hint">
                Demo forced failure is disabled by backend config (<code>ALLOW_DEMO_FORCED_FAILURE=false</code>).
              </small>
            )}
          </div>
        </div>
      </section>

      <section className="panel">
        <div className="table-toolbar">
          <div>
            <h2>Notification History ({filteredItems.length})</h2>
            <p className="hint">
              High-risk delivery alerts recorded: {highRiskCount}. Retry attempts and errors are
              shown directly from backend telemetry.
            </p>
          </div>

          <div className="toolbar-controls">
            <label className="check">
              <input
                type="checkbox"
                checked={highRiskOnly}
                onChange={(e) => setHighRiskOnly(e.target.checked)}
              />{' '}
              High-risk deliveries only
            </label>

            <div className="filter-pills" role="group" aria-label="Filter notifications by status">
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
        </div>

        {loading && !items.length ? (
          <p role="status">Loading notification events…</p>
        ) : !filteredItems.length ? (
          <div className="empty-state">
            <p>No notification events match the current filter.</p>
          </div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Event &amp; Order</th>
                  <th>Risk</th>
                  <th>Status</th>
                  <th>Retry Info</th>
                  <th>Channel / Message ID</th>
                  <th>Updated (UTC)</th>
                </tr>
              </thead>
              <tbody>
                {filteredItems.map((n) => {
                  const normStatus = normalizeNotificationStatus(n.status);
                  const normRisk = normalizeRiskLevel(n.risk);
                  const attempts = n.attempts ?? 0;
                  const maxAttempts = n.maxAttempts ?? 3;

                  return (
                    <tr key={n.notificationId || `${n.orderId}-${n.createdAt}`}>
                      <td>
                        <strong>{n.customerName || n.orderId}</strong>
                        <small>{n.eventType || 'notification'} · Order {n.orderId}</small>
                        {n.isDemoFailure && (
                          <span className="pill demo-failure-pill">DEMO-ONLY FORCED FAILURE</span>
                        )}
                      </td>
                      <td>
                        <span className={`pill risk-${normRisk}`}>{normRisk}</span>
                      </td>
                      <td>
                        <span className={`pill notif-${normStatus}`}>{normStatus}</span>
                      </td>
                      <td>
                        <strong>
                          Attempt {attempts} / {maxAttempts}
                        </strong>
                        {n.nextRetryAt && <small>Next retry: {n.nextRetryAt}</small>}
                        {n.lastError && <small className="sync-error-note">{n.lastError}</small>}
                      </td>
                      <td>
                        <span>{n.channel || provider.label}</span>
                        {n.messageId && <small><code>{n.messageId}</code></small>}
                      </td>
                      <td>
                        <small>{n.updatedAt || n.createdAt || '—'}</small>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </section>
  );
}
