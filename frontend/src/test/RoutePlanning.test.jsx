import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import App from '../App';

function jsonResponse(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

describe('Route Planning Page & Weather Connection', () => {
  const nowIso = '2026-12-20T09:00:00Z';

  beforeEach(() => {
    window.sessionStorage.setItem('lastmileiq.auth.token', 'jwt-owner-route');
    window.sessionStorage.setItem(
      'lastmileiq.auth.user',
      JSON.stringify({ username: 'owner-demo', role: 'owner', name: 'Owner' }),
    );
  });

  it('integrates POST /api/routes/plan, distinguishes Haversine vs Amazon Location Service, highlights high-risk stops, and refreshes on fog simulation', async () => {
    let fogApplied = false;
    let routeMode = 'haversine'; // 'haversine' | 'als' | 'empty' | 'error'
    const routeRequests = [];

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, opts) => {
      if (url === '/api/auth/me') return jsonResponse({ username: 'owner-demo', role: 'owner' });
      if (String(url).startsWith('/api/orders?')) {
        return jsonResponse({
          items: [
            {
              orderId: 'o1',
              name: 'Stop One',
              address: '10 Taj Rd',
              lat: 27.175,
              lng: 78.015,
              slotStart: '09:00',
              status: 'pending',
              risk: fogApplied ? 'high' : 'low',
              riskScore: fogApplied ? 70 : 10,
              agentId: 'agent-asha',
            },
          ],
          counts: { total: 1, pending: 1, delivered: 0, failed: 0 },
        });
      }
      if (String(url).startsWith('/api/weather')) {
        return jsonResponse({
          riskProvider: 'AWS Lambda',
          source: fogApplied ? 'simulated' : 'live',
          visibilityM: fogApplied ? 150 : 1100,
          fetchedAt: nowIso,
        });
      }
      if (String(url).startsWith('/api/notifications?')) {
        return jsonResponse({ provider: 'local_simulation', dlqMetrics: null, items: [] });
      }
      if (url === '/api/simulate' && opts?.method === 'POST') {
        const body = JSON.parse(opts.body);
        fogApplied = !body.clear;
        return jsonResponse({ updatedOrders: 1, riskProvider: 'AWS Lambda' });
      }
      if (url === '/api/routes/plan' && opts?.method === 'POST') {
        const body = JSON.parse(opts.body);
        routeRequests.push(body);

        if (routeMode === 'error') {
          return jsonResponse({ error: 'Route planner unavailable' }, 500);
        }
        if (routeMode === 'empty') {
          return jsonResponse({
            date: body.date,
            agentId: body.agentId,
            depot: { name: 'Agra Depot', lat: 27.1767, lng: 78.0081 },
            stops: [],
            distanceKm: 0,
            estimatedMinutes: 0,
            distanceProvider: 'Haversine straight-line distance',
            isRoadRoute: false,
            warnings: [],
          });
        }
        if (routeMode === 'als') {
          return jsonResponse({
            date: body.date,
            agentId: body.agentId,
            depot: { name: 'Agra Depot', lat: 27.1767, lng: 78.0081 },
            distanceProvider: 'Amazon Location Service travel distance',
            source: 'amazon_location',
            isRoadRoute: true,
            distanceKm: 14.8,
            estimatedMinutes: 38,
            warnings: ['Road route calculated via Amazon Location Service.'],
            stops: [
              {
                sequence: 1,
                orderId: 'o1',
                name: 'Stop One',
                address: '10 Taj Rd',
                lat: 27.175,
                lng: 78.015,
                slotStart: '09:00',
                status: 'pending',
                risk: fogApplied ? 'high' : 'low',
                riskScore: fogApplied ? 70 : 10,
                visibilityM: fogApplied ? 150 : 1100,
                legDistanceKm: 5.4,
              },
            ],
          });
        }

        return jsonResponse({
          date: body.date,
          agentId: body.agentId,
          depot: { name: 'Agra Depot', lat: 27.1767, lng: 78.0081 },
          distanceProvider: 'Haversine straight-line distance',
          source: 'haversine_fallback',
          isRoadRoute: false,
          distanceKm: 11.2,
          estimatedMinutes: fogApplied ? 41 : 25,
          warnings: fogApplied
            ? ['Dense fog (150m): +8m heuristic delay on Stop #1.']
            : ['Estimated straight-line Haversine distance.'],
          stops: [
            {
              sequence: 1,
              orderId: 'o1',
              name: 'Stop One',
              address: '10 Taj Rd',
              lat: 27.175,
              lng: 78.015,
              slotStart: '09:00',
              status: 'pending',
              risk: fogApplied ? 'high' : 'low',
              riskScore: fogApplied ? 70 : 10,
              visibilityM: fogApplied ? 150 : 1100,
              legDistanceKm: 3.1,
              fogDelayMinutes: fogApplied ? 8 : 0,
              warning: fogApplied ? 'Dense fog (150m): late-risk warning' : null,
            },
            {
              sequence: 2,
              orderId: 'o2',
              name: 'Stop Two',
              address: '25 Civil Lines',
              lat: 27.198,
              lng: 78.012,
              slotStart: '12:00',
              status: 'pending',
              risk: 'medium',
              riskScore: 45,
              visibilityM: 350,
              legDistanceKm: 8.1,
              fogDelayMinutes: 4,
            },
          ],
        });
      }
      return jsonResponse({}, 404);
    });

    render(<App />);

    const nav = await screen.findByRole('navigation', { name: 'Role navigation' });
    fireEvent.click(within(nav).getByRole('button', { name: 'Route Planning' }));

    // Shows Haversine straight-line distance and straight-line route distinction
    await waitFor(() => {
      expect(screen.getByTestId('distance-provider-badge')).toHaveTextContent(
        'Haversine straight-line distance',
      );
    });
    expect(screen.getByTestId('route-type-badge')).toHaveTextContent(
      /Estimated straight-line route/i,
    );
    expect(screen.getByTestId('route-distance')).toHaveTextContent('11.20 km');
    expect(screen.getByTestId('leaflet-route-map')).toBeInTheDocument();
    expect(screen.getByText('#1')).toBeInTheDocument();
    expect(screen.getByText('#2')).toBeInTheDocument();

    // Trigger connected fog simulation from Route Planning -> automatically re-plans route & highlights high-risk stop
    fireEvent.click(screen.getByRole('button', { name: 'Simulate Dense Fog (150m)' }));
    await waitFor(() => {
      expect(
        screen.getByText(/Dense fog \(150m\): \+8m heuristic delay on Stop #1/i),
      ).toBeInTheDocument();
    });
    const sequenceList = screen.getByRole('list', { name: 'Optimized delivery sequence' });
    const highRiskCard = within(sequenceList).getByText('Stop One').closest('li');
    expect(highRiskCard).toHaveClass('stop-card-high-risk');
    expect(within(sequenceList).getByText('+8m fog delay')).toBeInTheDocument();

    // Switch backend to Amazon Location Service travel distance & select agent-asha
    routeMode = 'als';
    fireEvent.change(screen.getByLabelText('Delivery agent'), { target: { value: 'agent-asha' } });
    await waitFor(() => {
      expect(screen.getByTestId('distance-provider-badge')).toHaveTextContent(
        'Amazon Location Service travel distance',
      );
    });
    expect(screen.getByTestId('route-type-badge')).toHaveTextContent(
      'Road network travel distance',
    );
    expect(screen.getByTestId('route-distance')).toHaveTextContent('14.80 km');
    expect(
      routeRequests.some((r) => r.agentId === 'agent-asha' || r.agentUsername === 'agent-asha'),
    ).toBe(true);

    // Empty route state
    routeMode = 'empty';
    fireEvent.click(screen.getByRole('button', { name: 'Plan Optimized Route' }));
    expect(await screen.findByText(/No active stops found for agent/i)).toBeInTheDocument();

    // API error state
    routeMode = 'error';
    fireEvent.click(screen.getByRole('button', { name: 'Plan Optimized Route' }));
    expect(await screen.findByText('Route planner unavailable')).toBeInTheDocument();
  });
});
