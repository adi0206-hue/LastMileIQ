import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import App from '../App';
import { resetFallbackStore } from '../adapters/localFallbackStore';

function jsonResponse(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

const BASE_PORTAL = {
  orderId: 'ord-cust-1',
  customerName: 'Rohan Verma',
  address: '7 Civil Lines, Agra',
  lat: 27.198,
  lng: 78.012,
  date: '2026-12-20',
  slotStart: '09:00',
  status: 'pending',
  risk: 'high',
  riskScore: 70,
  visibilityM: 150,
  customerConfirmed: false,
  version: 1,
  recommendedSlots: [
    {
      date: '2026-12-20',
      slotStart: '15:00',
      capacity: 8,
      booked: 3,
      remainingCapacity: 5,
      visibilityM: 1200,
      reasons: ['Clear visibility (1200m)', '5 of 8 spots remaining'],
    },
    {
      date: '2026-12-21',
      slotStart: '09:00',
      capacity: 8,
      booked: 1,
      remainingCapacity: 7,
      visibilityM: null,
      reasons: ['Weather forecast unavailable (unknown visibility)', '7 of 8 spots remaining'],
    },
  ],
};

describe('Customer Rescheduling Portal & Owner Reschedule Link Integration', () => {
  beforeEach(() => {
    resetFallbackStore({ clearOnly: false });
  });

  it('opens /reschedule/{id}?token=... without login, sends public GET/POST, and reschedules with address update', async () => {
    window.history.pushState({}, '', '/reschedule/ord-cust-1?token=raw-secret-tok-999');

    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, opts) => {
      if (url === '/api/reschedule/ord-cust-1?token=raw-secret-tok-999') {
        expect(opts?.headers?.Authorization).toBeUndefined();
        return jsonResponse(BASE_PORTAL);
      }
      if (url === '/api/reschedule/ord-cust-1' && opts?.method === 'POST') {
        expect(opts?.headers?.Authorization).toBeUndefined();
        const body = JSON.parse(opts.body);
        expect(body.token).toBe('raw-secret-tok-999');
        expect(body.action).toBe('reschedule');
        expect(body.slotStart).toBe('15:00');
        expect(body.address).toBe('22 MG Road, Agra');
        expect(body.lat).toBe(27.185);
        expect(body.lng).toBe(78.021);
        return jsonResponse({
          ok: true,
          action: 'reschedule',
          orderId: 'ord-cust-1',
          date: '2026-12-20',
          slotStart: '15:00',
          address: '22 MG Road, Agra',
          customerConfirmed: true,
          risk: 'low',
          riskScore: 0,
        });
      }
      return jsonResponse({ error: 'Not found' }, 404);
    });

    render(<App />);

    expect(await screen.findByText('Manage your delivery slot')).toBeInTheDocument();
    expect(screen.getByText('2026-12-20 · 09:00 IST')).toBeInTheDocument();
    expect(screen.getByText('Visibility 1200 m')).toBeInTheDocument();
    expect(screen.getByText('Unknown visibility')).toBeInTheDocument();
    expect(screen.getByText('Capacity: 5 / 8 left')).toBeInTheDocument();
    expect(screen.getByText('Clear visibility (1200m)')).toBeInTheDocument();

    // Open address correction and validate bad coords first
    fireEvent.click(screen.getByRole('button', { name: 'Correct Address / Pin' }));
    fireEvent.change(screen.getByLabelText('Delivery address'), {
      target: { value: '22 MG Road, Agra' },
    });
    fireEvent.change(screen.getByLabelText('Latitude'), { target: { value: '95' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save Address Only' }));
    expect(await screen.findByText('Latitude must be a number between -90 and 90.')).toBeInTheDocument();

    // Enter valid coordinates and choose recommended slot 15:00
    fireEvent.change(screen.getByLabelText('Latitude'), { target: { value: '27.185' } });
    fireEvent.change(screen.getByLabelText('Longitude'), { target: { value: '78.021' } });

    const chooseButtons = screen.getAllByRole('button', { name: 'Choose This Slot' });
    fireEvent.click(chooseButtons[0]);

    expect(await screen.findByText('Delivery slot rescheduled!')).toBeInTheDocument();
    expect(screen.getByText('15:00')).toBeInTheDocument();
    expect(screen.getByText('22 MG Road, Agra')).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(2);

    // Raw token must never be saved to localStorage or sessionStorage
    expect(JSON.stringify(window.localStorage)).not.toContain('raw-secret-tok-999');
    expect(JSON.stringify(window.sessionStorage)).not.toContain('raw-secret-tok-999');
  });

  it('supports confirming existing slot without booking another slot', async () => {
    window.history.pushState({}, '', '/reschedule/ord-cust-1?token=confirm-tok');
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, opts) => {
      if (String(url).startsWith('/api/reschedule/ord-cust-1?')) return jsonResponse(BASE_PORTAL);
      if (url === '/api/reschedule/ord-cust-1' && opts?.method === 'POST') {
        const body = JSON.parse(opts.body);
        expect(body.action).toBe('confirm');
        return jsonResponse({
          ok: true,
          action: 'confirm',
          date: '2026-12-20',
          slotStart: '09:00',
          address: BASE_PORTAL.address,
          customerConfirmed: true,
          risk: 'medium',
          riskScore: 60,
        });
      }
      return jsonResponse({}, 404);
    });

    render(<App />);
    fireEvent.click(await screen.findByRole('button', { name: 'Confirm Existing Slot' }));
    expect(await screen.findByText('Current slot confirmed!')).toBeInTheDocument();
  });

  it('displays expired-token, invalid-token, and full-slot states distinctly', async () => {
    // 1. Expired token (410)
    window.history.pushState({}, '', '/reschedule/ord-cust-1?token=expired-tok');
    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      jsonResponse({ error: 'This rescheduling link has expired' }, 410),
    );
    const { unmount } = render(<App />);
    expect(
      await screen.findByRole('heading', { name: 'This rescheduling link has expired' }),
    ).toBeInTheDocument();
    unmount();

    // 2. Invalid token (401)
    window.history.pushState({}, '', '/reschedule/ord-cust-1?token=bad-tok');
    vi.spyOn(globalThis, 'fetch').mockResolvedValueOnce(
      jsonResponse({ error: 'Invalid or already used rescheduling link' }, 401),
    );
    const view2 = render(<App />);
    expect(await screen.findByText('Invalid or already used link')).toBeInTheDocument();
    view2.unmount();

    // 3. Full slot (409)
    window.history.pushState({}, '', '/reschedule/ord-cust-1?token=valid-tok');
    vi.spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(jsonResponse(BASE_PORTAL))
      .mockResolvedValueOnce(jsonResponse({ error: 'Selected slot is full' }, 409));
    render(<App />);
    const chooseBtns = await screen.findAllByRole('button', { name: 'Choose This Slot' });
    fireEvent.click(chooseBtns[0]);
    expect(await screen.findByText(/Slot Unavailable:/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Refresh Available Slots' })).toBeInTheDocument();
  });

  it('shows rescheduled delivery count and generates copyable customer link on Owner Dashboard', async () => {
    vi.spyOn(globalThis, 'fetch').mockRejectedValue(new TypeError('Failed to fetch'));

    render(<App />);
    fireEvent.click(await screen.findByRole('button', { name: 'Owner Demo' }));

    expect(await screen.findByText('Rescheduled deliveries')).toBeInTheDocument();
    const linkButtons = await screen.findAllByRole('button', { name: 'Reschedule Link' });
    fireEvent.click(linkButtons[0]);

    const urlInput = await screen.findByLabelText('Generated rescheduling URL');
    expect(urlInput.value).toMatch(/\/reschedule\/mock-ord-\d+\?token=/);
    expect(screen.getByRole('link', { name: 'Open Customer Portal' })).toBeInTheDocument();

    // Open customer portal via the generated link in fallback mode
    fireEvent.click(screen.getByRole('link', { name: 'Open Customer Portal' }));
    await waitFor(() => {
      expect(screen.getByText('Manage your delivery slot')).toBeInTheDocument();
    });
  });
});
