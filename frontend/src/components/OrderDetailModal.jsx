import {
  classifyForecastState,
  formatVisibility,
  normalizeRiskLevel,
  normalizeRiskProvider,
} from '../utils/weatherFormat';

export default function OrderDetailModal({ order, onClose, dataSource = 'api' }) {
  if (!order) return null;

  const riskLevel = normalizeRiskLevel(order.risk);
  const forecast = classifyForecastState({
    source: order.forecastSource,
    fetchedAt: order.forecastFetchedAt,
    isStale: order.forecastStale,
  });
  const provider = normalizeRiskProvider(order.riskProvider, dataSource);

  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="order-detail-title">
      <div className="panel modal-card">
        <div className="modal-header">
          <div>
            <p className="eyebrow">ORDER DETAIL</p>
            <h2 id="order-detail-title">{order.name}</h2>
          </div>
          <button type="button" className="secondary" onClick={onClose}>
            Close
          </button>
        </div>

        <dl className="detail-grid">
          <div>
            <dt>Order ID</dt>
            <dd><code>{order.orderId}</code></dd>
          </div>
          <div>
            <dt>Date &amp; Slot (IST)</dt>
            <dd>{order.date} · {order.slotStart}</dd>
          </div>
          <div>
            <dt>Status</dt>
            <dd><span className={`pill status-${order.status}`}>{order.status}</span></dd>
          </div>
          <div>
            <dt>Risk Classification &amp; Score</dt>
            <dd>
              <span className={`pill risk-${riskLevel}`}>
                {riskLevel} {order.riskScore !== null && order.riskScore !== undefined ? `· ${order.riskScore}/100` : '· —'}
              </span>
            </dd>
          </div>
          <div>
            <dt>Visibility</dt>
            <dd>{formatVisibility(order.visibilityM)}</dd>
          </div>
          <div>
            <dt>Forecast Source &amp; Freshness</dt>
            <dd>
              <span className={`pill forecast-${forecast.kind}`}>{forecast.label}</span>{' '}
              <small>{forecast.freshnessText}</small>
            </dd>
          </div>
          <div>
            <dt>Risk Provider</dt>
            <dd>
              <span className={`provider-badge provider-${provider.tone}`}>{provider.label}</span>
            </dd>
          </div>
          <div>
            <dt>Contact</dt>
            <dd>{order.contact}</dd>
          </div>
          <div className="detail-full">
            <dt>Address</dt>
            <dd>{order.address}</dd>
          </div>
          <div>
            <dt>Coordinates</dt>
            <dd>{order.lat}, {order.lng}</dd>
          </div>
          <div>
            <dt>Version / Sample</dt>
            <dd>v{order.version} · {order.isMock ? 'Mock data' : order.isSample ? 'Sample' : 'Standard'}</dd>
          </div>
          <div className="detail-full">
            <dt>Risk Reasons</dt>
            <dd>
              {Array.isArray(order.riskReason) && order.riskReason.length ? (
                <ul className="reason-list">
                  {order.riskReason.map((reason, idx) => (
                    <li key={idx}>{reason}</li>
                  ))}
                </ul>
              ) : (
                'None'
              )}
            </dd>
          </div>
          <div>
            <dt>Created At (UTC)</dt>
            <dd>{order.createdAt}</dd>
          </div>
          <div>
            <dt>Updated At (UTC)</dt>
            <dd>{order.updatedAt}</dd>
          </div>
        </dl>
      </div>
    </div>
  );
}
