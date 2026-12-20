import { useEffect, useRef } from 'react';
import L from 'leaflet';
import 'leaflet/dist/leaflet.css';
import { formatVisibility, normalizeRiskLevel } from '../utils/weatherFormat';

const RISK_COLORS = {
  high: '#c93b36',
  medium: '#d98218',
  low: '#1f8a5b',
  unknown: '#667674',
};

function escapeHtml(text) {
  return String(text || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

export default function RouteMap({ depot, stops = [], routeGeometry = null, isRoadRoute = false }) {
  const containerRef = useRef(null);
  const mapRef = useRef(null);
  const layerGroupRef = useRef(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return undefined;

    let map;
    try {
      const center = depot && Number.isFinite(Number(depot.lat)) && Number.isFinite(Number(depot.lng))
        ? [Number(depot.lat), Number(depot.lng)]
        : [27.1767, 78.0081];

      map = L.map(el, {
        center,
        zoom: 12,
        scrollWheelZoom: false,
      });

      L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
        attribution: '&copy; OpenStreetMap contributors',
        maxZoom: 19,
      }).addTo(map);

      layerGroupRef.current = L.layerGroup().addTo(map);
      mapRef.current = map;
    } catch {
      mapRef.current = null;
    }

    return () => {
      if (map) {
        try {
          map.remove();
        } catch {
          // Ignore teardown errors in non-visual test environments
        }
      }
      mapRef.current = null;
      layerGroupRef.current = null;
    };
  }, []);

  useEffect(() => {
    const map = mapRef.current;
    const layerGroup = layerGroupRef.current;
    if (!map || !layerGroup) return;

    layerGroup.clearLayers();
    const boundsPoints = [];

    if (depot && Number.isFinite(Number(depot.lat)) && Number.isFinite(Number(depot.lng))) {
      const depotLatLng = [Number(depot.lat), Number(depot.lng)];
      boundsPoints.push(depotLatLng);

      L.circleMarker(depotLatLng, {
        radius: 9,
        color: '#102c35',
        weight: 3,
        fillColor: '#ffffff',
        fillOpacity: 1,
      })
        .bindPopup(`<strong>Depot</strong><br/>${escapeHtml(depot.name || 'Dispatch Depot')}`)
        .addTo(layerGroup);
    }

    const stopLatLngs = [];
    stops.forEach((stop, idx) => {
      const lat = Number(stop.lat);
      const lng = Number(stop.lng);
      if (!Number.isFinite(lat) || !Number.isFinite(lng)) return;

      const latLng = [lat, lng];
      stopLatLngs.push(latLng);
      boundsPoints.push(latLng);

      const risk = normalizeRiskLevel(stop.risk);
      const color = RISK_COLORS[risk] || RISK_COLORS.unknown;
      const seq = stop.sequence ?? idx + 1;

      const icon = L.divIcon({
        className: 'route-seq-marker-wrap',
        html: `<div class="route-seq-marker risk-pin-${risk}" title="Stop ${seq}">${seq}</div>`,
        iconSize: [28, 28],
        iconAnchor: [14, 14],
      });

      const popupHtml = [
        `<strong>#${seq} ${escapeHtml(stop.name)}</strong>`,
        `${escapeHtml(stop.address)}`,
        `Slot: ${escapeHtml(stop.slotStart)} IST${stop.estimatedArrivalTime ? ` · ETA: <b>${escapeHtml(stop.estimatedArrivalTime)} IST</b>` : ''} · Risk: <b>${escapeHtml(risk)}</b>`,
        `Visibility: ${escapeHtml(formatVisibility(stop.visibilityM))}`,
        stop.warning ? `<span style="color:#9e221e">${escapeHtml(stop.warning)}</span>` : '',
      ]
        .filter(Boolean)
        .join('<br/>');

      L.marker(latLng, { icon })
        .bindPopup(popupHtml)
        .addTo(layerGroup);

      if (risk === 'high') {
        L.circleMarker(latLng, {
          radius: 18,
          color,
          weight: 2,
          dashArray: '4 4',
          fillColor: color,
          fillOpacity: 0.14,
        }).addTo(layerGroup);
      }
    });

    const lineCoords =
      Array.isArray(routeGeometry) && routeGeometry.length > 1
        ? routeGeometry
        : boundsPoints;

    if (lineCoords.length > 1) {
      L.polyline(lineCoords, {
        color: isRoadRoute ? '#176c62' : '#8a5a00',
        weight: isRoadRoute ? 4 : 3,
        opacity: 0.88,
        dashArray: isRoadRoute ? undefined : '8 8',
      }).addTo(layerGroup);
    }

    if (boundsPoints.length > 0) {
      try {
        map.fitBounds(boundsPoints, { padding: [32, 32], maxZoom: 14 });
        setTimeout(() => {
          try {
            map.invalidateSize();
          } catch {
            // Ignore in non-browser test envs
          }
        }, 120);
      } catch {
        // Ignore fitBounds failures when container has zero size
      }
    }
  }, [depot, stops, routeGeometry, isRoadRoute]);

  return (
    <div className="route-map-shell">
      <div
        ref={containerRef}
        className="route-map-canvas"
        data-testid="leaflet-route-map"
        aria-label="Delivery route map"
      />
      <div className="map-legend" aria-label="Map legend">
        <span className="legend-item">
          <span className="legend-dot dot-depot" /> Depot
        </span>
        <span className="legend-item">
          <span className="legend-dot dot-high" /> High risk
        </span>
        <span className="legend-item">
          <span className="legend-dot dot-medium" /> Medium risk
        </span>
        <span className="legend-item">
          <span className="legend-dot dot-low" /> Low risk
        </span>
        <span className="legend-item">
          <span className="legend-dot dot-unknown" /> Unknown risk
        </span>
        <span className="legend-item">
          <span className={`legend-line ${isRoadRoute ? 'line-road' : 'line-straight'}`} />
          {isRoadRoute ? 'Road route (Amazon Location Service)' : 'Straight-line estimate (Haversine)'}
        </span>
      </div>
    </div>
  );
}
