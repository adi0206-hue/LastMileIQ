import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import App from '../App';

function jsonResponse(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

describe('Weather Intelligence & AWS Lambda /api integration', () => {
  beforeEach(() => {
    window.sessionStorage.setItem('lastmileiq.auth.token', 'jwt-owner-live');
    window.sessionStorage.setItem(
      'lastmileiq.auth.user',
      JSON.stringify({ username: 'owner-demo', role: 'owner', name: 'Owner' }),
    );
  });

  it('displays AWS Lambda provider, live/stale/simulated badges, refreshes after POST /api/simulate, and filters by risk & status', async () => {
    let simulated = false;
    const nowIso = new Date().toISOString();
    const staleIso = new Date(Date.now() - 140 * 60000).toISOString();

    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, opts) => {
      if (url === '/api/auth/me') {
        return jsonResponse({ username: 'owner-demo', role: 'owner' });
      }
      if (String(url).startsWith('/api/orders?')) {
        const items = simulated
          ? [
              {
                orderId: 'ord-1',
                name: 'Riya Gupta',
                address: 'Taj Nagri',
                slotStart: '09:00',
                status: 'pending',
                risk: 'high',
                riskScore: 70,
                visibilityM: 140,
                forecastSource: 'simulated',
                forecastFetchedAt: nowIso,
                forecastStale: false,
                riskReason: ['Dense fog 140m (<200m: +60)', 'Customer confirmation pending (+10)'],
                riskProvider: 'AWS Lambda',
              },
              {
                orderId: 'ord-2',
                name: 'Kabir Khan',
                address: 'Sadar Bazaar',
                slotStart: '12:00',
                status: 'delivered',
                risk: 'medium',
                riskScore: 45,
                visibilityM: 350,
                forecastSource: 'simulated',
                forecastFetchedAt: nowIso,
                forecastStale: false,
                riskReason: ['Moderate fog 350m (200–500m: +35)'],
                riskProvider: 'AWS Lambda',
              },
            ]
          : [
              {
                orderId: 'ord-1',
                name: 'Riya Gupta',
                address: 'Taj Nagri',
                slotStart: '09:00',
                status: 'pending',
                risk: 'low',
                riskScore: 10,
                visibilityM: 1200,
                forecastSource: 'live',
                forecastFetchedAt: nowIso,
                forecastStale: false,
                riskReason: ['Clear visibility 1200m (>500m: +0)'],
                riskProvider: 'AWS Lambda',
              },
              {
                orderId: 'ord-2',
                name: 'Kabir Khan',
                address: 'Sadar Bazaar',
                slotStart: '12:00',
                status: 'delivered',
                risk: 'unknown',
                riskScore: null,
                visibilityM: null,
                forecastSource: 'missing',
                forecastFetchedAt: null,
                forecastStale: false,
                riskReason: ['No forecast has been evaluated yet.'],
                riskProvider: 'AWS Lambda',
              },
              {
                orderId: 'ord-3',
                name: 'Neha Joshi',
                address: 'Kamla Nagar',
                slotStart: '15:00',
                status: 'failed',
                risk: 'medium',
                riskScore: 45,
                visibilityM: 400,
                forecastSource: 'live',
                forecastFetchedAt: staleIso,
                forecastStale: true,
                riskReason: ['Moderate fog 400m (200–500m: +35)', 'Stale forecast (>90m)'],
                riskProvider: 'AWS Lambda',
              },
            ];
        return jsonResponse({
          items,
          riskProvider: 'AWS Lambda',
          counts: {
            total: items.length,
            pending: items.filter((x) => x.status === 'pending').length,
            delivered: items.filter((x) => x.status === 'delivered').length,
            failed: items.filter((x) => x.status === 'failed').length,
          },
        });
      }
      if (String(url).startsWith('/api/weather')) {
        return jsonResponse(
          simulated
            ? {
                riskProvider: 'AWS Lambda',
                lambdaFunctionName: 'lastmileiq-weather-risk',
                source: 'simulated',
                visibilityM: 140,
                fetchedAt: nowIso,
                isStale: false,
                activeOverrides: [{ locationCell: 'ALL', hour: 'ALL', visibilityM: 140 }],
              }
            : {
                riskProvider: 'AWS Lambda',
                lambdaFunctionName: 'lastmileiq-weather-risk',
                source: 'live',
                visibilityM: 1200,
                fetchedAt: nowIso,
                isStale: false,
                activeOverrides: [],
              },
        );
      }
      if (url === '/api/simulate') {
        const body = JSON.parse(opts.body);
        simulated = !body.clear;
        return jsonResponse({
          updatedOrders: 2,
          riskProvider: 'AWS Lambda',
          cleared: Boolean(body.clear),
        });
      }
      return jsonResponse({ error: 'Not found' }, 404);
    });

    render(<App />);

    // Provider badge reflects real backend AWS Lambda response
    await waitFor(() => {
      expect(screen.getByTestId('risk-provider-badge')).toHaveTextContent('AWS Lambda');
    });
    expect(screen.getByText(/Function: lastmileiq-weather-risk/i)).toBeInTheDocument();
    expect(screen.getByTestId('weather-source-badge')).toHaveTextContent('Live weather');

    // Table and weather panel show live, missing, and stale forecasts
    expect(screen.getAllByText('1200 m').length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText('Live weather').length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText('Stale forecast')).toBeInTheDocument();
    expect(screen.getByText('Missing forecast')).toBeInTheDocument();

    // Risk filter: filter to "unknown"
    const riskGroup = screen.getByRole('group', { name: 'Filter by risk' });
    fireEvent.click(within(riskGroup).getByRole('button', { name: 'unknown' }));
    expect(screen.getByText('Kabir Khan')).toBeInTheDocument();
    expect(screen.queryByText('Riya Gupta')).not.toBeInTheDocument();

    // Reset risk filter to all and status filter to failed
    fireEvent.click(within(riskGroup).getByRole('button', { name: 'all' }));
    const statusGroup = screen.getByRole('group', { name: 'Filter by status' });
    fireEvent.click(within(statusGroup).getByRole('button', { name: 'failed' }));
    expect(screen.getByText('Neha Joshi')).toBeInTheDocument();
    expect(screen.queryByText('Riya Gupta')).not.toBeInTheDocument();
    fireEvent.click(within(statusGroup).getByRole('button', { name: 'all' }));

    // Adjust fog simulation slider to 140m and apply
    const slider = screen.getByLabelText('Fog visibility slider (meters)');
    fireEvent.change(slider, { target: { value: '140' } });
    fireEvent.click(screen.getByRole('button', { name: 'Apply Fog Simulation' }));

    await waitFor(() => {
      expect(screen.getByTestId('weather-source-badge')).toHaveTextContent('Simulated weather');
    });
    expect(screen.getByText('high · 70')).toBeInTheDocument();
    expect(screen.getByText('Dense fog 140m (<200m: +60)')).toBeInTheDocument();

    // Reset simulation back to live weather
    fireEvent.click(screen.getByRole('button', { name: 'Reset to Live Weather' }));
    await waitFor(() => {
      expect(screen.getByTestId('weather-source-badge')).toHaveTextContent('Live weather');
    });
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/simulate',
      expect.objectContaining({
        method: 'POST',
        body: expect.stringContaining('"clear":true'),
      }),
    );
  });

  it('displays Local risk engine when backend returns local_risk_engine', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => {
      if (url === '/api/auth/me') return jsonResponse({ username: 'owner-demo', role: 'owner' });
      if (String(url).startsWith('/api/orders?')) {
        return jsonResponse({ items: [], counts: { total: 0, pending: 0, delivered: 0, failed: 0 } });
      }
      if (String(url).startsWith('/api/weather')) {
        return jsonResponse({ riskProvider: 'local_risk_engine', source: 'live', visibilityM: 900, fetchedAt: new Date().toISOString() });
      }
      return jsonResponse({}, 404);
    });

    render(<App />);
    await waitFor(() => {
      expect(screen.getByTestId('risk-provider-badge')).toHaveTextContent('Local risk engine');
    });
  });
});
