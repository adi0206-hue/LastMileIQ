/**
 * Weather visibility, forecast freshness, and risk provider display helpers.
 * Never classifies missing forecasts as low risk; never mislabels local engines as AWS Lambda.
 */

export function normalizeRiskProvider(rawProvider, dataSource = 'api') {
  if (dataSource === 'fallback') {
    return { id: 'local_fallback', label: 'Local fallback', tone: 'fallback' };
  }

  if (rawProvider && typeof rawProvider === 'object') {
    const isAws = Boolean(rawProvider.isAws) && !rawProvider.fallbackUsed;
    const executedOn = String(rawProvider.executedOn || '').toLowerCase();
    const backend = String(rawProvider.backend || rawProvider.provider || '').toLowerCase();
    if (isAws || executedOn === 'aws_lambda' || backend === 'aws_lambda') {
      return { id: 'aws_lambda', label: 'AWS Lambda', tone: 'aws' };
    }
    if (rawProvider.fallbackUsed || executedOn === 'local_fallback') {
      return { id: 'local_fallback', label: 'Local fallback', tone: 'fallback' };
    }
    return { id: 'local_risk_engine', label: 'Local risk engine', tone: 'local' };
  }

  const raw = String(rawProvider || '').trim();
  const key = raw.toLowerCase().replace(/[\s-]+/g, '_');

  if (key === 'aws_lambda' || key === 'lambda' || key === 'aws') {
    return { id: 'aws_lambda', label: 'AWS Lambda', tone: 'aws' };
  }
  if (key === 'local_fallback' || key === 'fallback' || key === 'browser_fallback') {
    return { id: 'local_fallback', label: 'Local fallback', tone: 'fallback' };
  }
  if (key === 'local_risk_engine' || key === 'local_engine' || key === 'local' || key === 'local_rule_engine') {
    return { id: 'local_risk_engine', label: 'Local risk engine', tone: 'local' };
  }

  return { id: 'local_risk_engine', label: 'Local risk engine', tone: 'local' };
}

export function formatVisibility(visibilityM) {
  if (visibilityM === null || visibilityM === undefined || visibilityM === '') {
    return 'Unknown';
  }
  const num = Number(visibilityM);
  if (!Number.isFinite(num) || num < 0) return 'Unknown';
  return `${Math.round(num)} m`;
}

export function formatAgeMinutes(fetchedAt, nowMs = Date.now()) {
  if (!fetchedAt) return { ageMinutes: null, text: 'Not fetched' };
  const parsed = Date.parse(fetchedAt);
  if (Number.isNaN(parsed)) return { ageMinutes: null, text: 'Unknown age' };

  const diffMin = Math.max(0, Math.round((nowMs - parsed) / 60000));
  if (diffMin < 1) return { ageMinutes: diffMin, text: 'Just now' };
  if (diffMin < 60) return { ageMinutes: diffMin, text: `${diffMin}m ago` };
  const hours = Math.floor(diffMin / 60);
  const mins = diffMin % 60;
  return {
    ageMinutes: diffMin,
    text: mins ? `${hours}h ${mins}m ago` : `${hours}h ago`,
  };
}

export function classifyForecastState(
  { source, fetchedAt, isStale, staleAfterMinutes = 90 } = {},
  nowMs = Date.now(),
) {
  const normSource = String(source || '').trim().toLowerCase();
  const { ageMinutes, text: freshnessText } = formatAgeMinutes(fetchedAt, nowMs);

  if (normSource === 'simulated') {
    return {
      kind: 'simulated',
      label: 'Simulated weather',
      freshnessText: fetchedAt ? freshnessText : 'Active override',
      ageMinutes,
    };
  }

  if (!fetchedAt || normSource === 'unknown' || normSource === 'missing') {
    return {
      kind: 'unknown',
      label: 'Missing forecast',
      freshnessText: 'No forecast',
      ageMinutes: null,
    };
  }

  if (isStale === true || (ageMinutes !== null && ageMinutes > staleAfterMinutes)) {
    return {
      kind: 'stale',
      label: 'Stale forecast',
      freshnessText,
      ageMinutes,
    };
  }

  return {
    kind: 'live',
    label: 'Live weather',
    freshnessText,
    ageMinutes,
  };
}

export function normalizeRiskLevel(risk) {
  const val = String(risk || '').trim().toLowerCase();
  if (val === 'high' || val === 'medium' || val === 'low') return val;
  return 'unknown';
}

export function computeRiskCounts(items = []) {
  const counts = { high: 0, medium: 0, low: 0, unknown: 0 };
  for (const item of items) {
    counts[normalizeRiskLevel(item?.risk)] += 1;
  }
  return counts;
}

export function deriveLocationCell(lat, lng) {
  const nLat = Number(lat);
  const nLng = Number(lng);
  if (!Number.isFinite(nLat) || !Number.isFinite(nLng)) return null;
  return `${nLat.toFixed(2)},${nLng.toFixed(2)}`;
}

export function extractLocationCellsAndHours(items = []) {
  const cells = new Set();
  const hours = new Set();
  for (const item of items) {
    const cell = item.locationCell || deriveLocationCell(item.lat, item.lng);
    if (cell) cells.add(cell);
    if (item.slotStart) hours.add(item.slotStart);
  }
  return {
    cells: Array.from(cells).sort(),
    hours: Array.from(hours).sort(),
  };
}

export function visibilityZoneLabel(visibilityM) {
  const num = Number(visibilityM);
  if (!Number.isFinite(num)) return 'Unknown';
  if (num < 200) return 'Dense fog (+60 risk pts)';
  if (num <= 500) return 'Moderate fog (+35 risk pts)';
  return 'Clear visibility (+0 risk pts)';
}

export function normalizeNotificationProvider(rawProvider, dataSource = 'api') {
  if (dataSource === 'fallback') {
    return { id: 'local_simulation', label: 'Local simulation', tone: 'local' };
  }
  const key = String(rawProvider || '')
    .trim()
    .toLowerCase()
    .replace(/[\s&-]+/g, '_');

  if (
    key === 'aws' ||
    key === 'amazon_sqs_and_sns' ||
    key === 'aws_sqs_sns' ||
    key === 'aws_sqs' ||
    key === 'sqs_sns' ||
    key === 'sqs' ||
    key === 'sns'
  ) {
    return { id: 'aws_sqs_sns', label: 'Amazon SQS and SNS', tone: 'aws' };
  }
  return { id: 'local_simulation', label: 'Local simulation', tone: 'local' };
}

export function normalizeNotificationStatus(rawStatus) {
  const val = String(rawStatus || '')
    .trim()
    .toLowerCase();
  if (val === 'successful' || val === 'succeeded' || val === 'sent' || val === 'delivered') {
    return 'successful';
  }
  if (val === 'retrying' || val === 'retry') return 'retrying';
  if (val === 'processing' || val === 'in_progress') return 'processing';
  if (val === 'failed' || val === 'dlq' || val === 'dead_letter') return 'failed';
  return 'pending';
}

export function computeNotificationCounts(items = []) {
  const counts = {
    pending: 0,
    processing: 0,
    successful: 0,
    retrying: 0,
    failed: 0,
  };
  for (const item of items) {
    counts[normalizeNotificationStatus(item?.status)] += 1;
  }
  return counts;
}

export function normalizeDistanceProvider(rawProvider, rawSource, dataSource = 'api') {
  if (dataSource === 'fallback') {
    return {
      id: 'haversine',
      label: 'Haversine straight-line distance',
      routeTypeLabel: 'Estimated straight-line route (not road network)',
      isRoadRoute: false,
      tone: 'fallback',
    };
  }

  const combined = `${rawProvider || ''} ${rawSource || ''}`
    .trim()
    .toLowerCase()
    .replace(/[\s-]+/g, '_');

  if (
    combined.includes('amazon_location') ||
    combined.includes('location_service') ||
    combined.includes('road_network_matrix') ||
    combined === 'aws_location' ||
    combined.includes('als') ||
    combined === 'road' ||
    combined === 'travel_distance'
  ) {
    return {
      id: 'amazon_location',
      label: 'Amazon Location Service travel distance',
      routeTypeLabel: 'Road network travel route',
      isRoadRoute: true,
      tone: 'aws',
    };
  }

  return {
    id: 'haversine',
    label: 'Haversine straight-line distance',
    routeTypeLabel: 'Estimated straight-line route (not road network)',
    isRoadRoute: false,
    tone: 'local',
  };
}
