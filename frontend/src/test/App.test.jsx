import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import App from '../App';
import { resetFallbackStore } from '../adapters/localFallbackStore';

describe('App FastAPI-compatible & mock fallback flows', () => {
  beforeEach(() => {
    // Pin "today" to the day before the demo sample date so these flows don't depend on the real clock
    // (the offline mock store seeds orders for the current IST day). Only Date is faked; timers stay real.
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2026-12-18T10:00:00+05:30'));
    resetFallbackStore({ clearOnly: false });
    vi.spyOn(globalThis, 'fetch').mockRejectedValue(new TypeError('Failed to fetch'));
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('renders login screen without Cognito or AWS env vars', async () => {
    render(<App />);
    expect(await screen.findByText(/Delivery Operations Portal/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Owner Demo' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Agent Demo' })).toBeInTheDocument();
  });

  it('renders owner KPI cards, weather intelligence panel, order creation, detail modal, and CSV upload', async () => {
    render(<App />);

    fireEvent.click(await screen.findByRole('button', { name: 'Owner Demo' }));

    expect(await screen.findByText(/Delivery & Weather Risk Overview/i)).toBeInTheDocument();
    expect(await screen.findByText(/Temporary Mock Data Mode:/i)).toBeInTheDocument();

    // 4 Delivery KPI cards + 4 Risk KPI cards
    expect(screen.getByText('Total deliveries')).toBeInTheDocument();
    expect(screen.getByText('Pending deliveries')).toBeInTheDocument();
    expect(screen.getByText('Successful deliveries')).toBeInTheDocument();
    expect(screen.getByText('Failed deliveries')).toBeInTheDocument();
    expect(screen.getByText('High-risk deliveries')).toBeInTheDocument();
    expect(screen.getByText('Medium-risk deliveries')).toBeInTheDocument();
    expect(screen.getByText('Low-risk deliveries')).toBeInTheDocument();
    expect(screen.getByText('Unknown-risk deliveries')).toBeInTheDocument();

    // Risk provider badge clearly states Local fallback when offline
    expect(screen.getByTestId('risk-provider-badge')).toHaveTextContent('Local fallback');

    // Switch to Orders & Import tab to create and upload orders
    const nav = screen.getByRole('navigation', { name: 'Role navigation' });
    fireEvent.click(within(nav).getByRole('button', { name: 'Orders & Import' }));

    // Switch to sample date 2026-12-20
    fireEvent.click(screen.getByRole('button', { name: /Sample date \(2026-12-20\)/i }));
    expect(await screen.findByText(/No orders scheduled for 2026-12-20/i)).toBeInTheDocument();

    // Client-side validation catches bad lat before API call
    fireEvent.change(screen.getByLabelText('Customer name'), { target: { value: 'Asha Verma' } });
    fireEvent.change(screen.getByLabelText('Contact'), { target: { value: '9876543210' } });
    fireEvent.change(screen.getByLabelText('Address'), { target: { value: '12 MG Road, Agra' } });
    fireEvent.change(screen.getByLabelText('Latitude'), { target: { value: '95' } });
    fireEvent.change(screen.getByLabelText('Longitude'), { target: { value: '78.015' } });
    fireEvent.change(screen.getByLabelText('Slot start (IST)'), { target: { value: '09:00' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create order' }));
    expect(await screen.findByText('Latitude must be between -90 and 90.')).toBeInTheDocument();

    // Fix latitude and submit
    fireEvent.change(screen.getByLabelText('Latitude'), { target: { value: '27.175' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create order' }));
    expect(await screen.findByText('Asha Verma')).toBeInTheDocument();

    // Open detail modal
    fireEvent.click(screen.getByRole('button', { name: 'Details' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('12 MG Road, Agra')).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Close' }));

    // Upload CSV
    const csvContent = [
      'name,contact,address,lat,lng,date,slotStart',
      'CSV Customer,0000000001,Stop 1,27.165,78.01,2026-12-20,12:00',
    ].join('\n');
    const csvFile = new File([csvContent], 'sample.csv', { type: 'text/csv' });
    if (typeof csvFile.text !== 'function') {
      csvFile.text = async () => csvContent;
    }
    const fileInput = screen.getByLabelText('CSV file');
    fireEvent.change(fileInput, { target: { files: [csvFile] } });
    fireEvent.submit(fileInput.closest('form'));

    expect(await screen.findByText('CSV Customer')).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByText('Created 1 order(s).')).toBeInTheDocument();
    });
  });

  it('renders agent role navigation and agent deliveries workspace on agent login', async () => {
    render(<App />);
    fireEvent.click(await screen.findByRole('button', { name: 'Agent Demo' }));

    expect(await screen.findByRole('heading', { name: 'Assigned Deliveries' })).toBeInTheDocument();
    const nav = screen.getByRole('navigation', { name: 'Role navigation' });
    expect(within(nav).getByRole('button', { name: 'Assigned Deliveries' })).toBeInTheDocument();
    expect(within(nav).getByRole('button', { name: 'Offline Sync' })).toBeInTheDocument();

    fireEvent.click(within(nav).getByRole('button', { name: 'Offline Sync' }));
    expect(await screen.findByRole('heading', { name: 'Offline Sync Queue' })).toBeInTheDocument();
  });
});
