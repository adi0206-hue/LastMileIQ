import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import App from '../App';

function jsonResponse(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

describe('Notification Reliability Dashboard & Idempotent Submissions', () => {
  const nowIso = '2026-12-20T09:00:00Z';

  beforeEach(() => {
    window.sessionStorage.setItem('lastmileiq.auth.token', 'jwt-owner-rel');
    window.sessionStorage.setItem(
      'lastmileiq.auth.user',
      JSON.stringify({ username: 'owner-demo', role: 'owner', name: 'Owner' }),
    );
  });

  it('displays Amazon SQS & SNS provider, real DLQ metrics, retry info, high-risk filter, and demo-only failure badge', async () => {
    let demoTriggered = false;
    let replayed = false;

    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, opts) => {
      if (url === '/api/auth/me') return jsonResponse({ username: 'owner-demo', role: 'owner' });
      if (String(url).startsWith('/api/orders?')) {
        return jsonResponse({ items: [], counts: { total: 0, pending: 0, delivered: 0, failed: 0 } });
      }
      if (String(url).startsWith('/api/weather')) {
        return jsonResponse({ riskProvider: 'AWS Lambda', source: 'live', visibilityM: 900, fetchedAt: nowIso });
      }
      if (String(url).startsWith('/api/notifications?')) {
        const baseItems = [
          {
            notificationId: 'n-1',
            orderId: 'ord-1',
            customerName: 'Rohan Verma',
            risk: 'high',
            eventType: 'high_risk_reschedule_alert',
            channel: 'Amazon SNS',
            status: 'successful',
            attempts: 1,
            maxAttempts: 3,
            messageId: 'sqs-msg-111',
            isDemoFailure: false,
            updatedAt: nowIso,
          },
          {
            notificationId: 'n-2',
            orderId: 'ord-2',
            customerName: 'Priya Nair',
            risk: 'medium',
            eventType: 'slot_reminder',
            channel: 'Amazon SNS',
            status: 'retrying',
            attempts: 2,
            maxAttempts: 3,
            nextRetryAt: '2026-12-20T09:05:00Z',
            lastError: 'SNS transient throttle',
            messageId: 'sqs-msg-222',
            isDemoFailure: false,
            updatedAt: nowIso,
          },
          {
            notificationId: 'n-3',
            orderId: 'ord-3',
            customerName: 'Aarav Sharma',
            risk: 'low',
            eventType: 'dispatch_notice',
            channel: 'Amazon SNS',
            status: 'processing',
            attempts: 1,
            maxAttempts: 3,
            messageId: 'sqs-msg-333',
            isDemoFailure: false,
            updatedAt: nowIso,
          },
          {
            notificationId: 'n-4',
            orderId: 'ord-4',
            customerName: 'Meera Iyer',
            risk: 'high',
            eventType: 'high_risk_reschedule_alert',
            channel: 'Amazon SNS',
            status: 'pending',
            attempts: 0,
            maxAttempts: 3,
            messageId: 'sqs-msg-444',
            isDemoFailure: false,
            updatedAt: nowIso,
          },
        ];
        if (demoTriggered) {
          baseItems.unshift({
            notificationId: 'n-demo',
            orderId: 'ord-demo',
            customerName: 'Synthetic Demo Alert',
            risk: 'high',
            eventType: 'demo_forced_failure_test',
            channel: 'Amazon SQS -> DLQ',
            status: replayed ? 'successful' : 'failed',
            attempts: replayed ? 4 : 3,
            maxAttempts: 3,
            lastError: replayed ? null : 'Forced demo failure moved to DLQ after 3 receives',
            messageId: 'dlq-msg-999',
            isDemoFailure: true,
            updatedAt: nowIso,
          });
        }
        return jsonResponse({
          provider: 'Amazon SQS and SNS',
          queueName: 'lastmileiq-notifications-queue',
          dlqMetrics: {
            dlqName: 'lastmileiq-notifications-dlq',
            approximateNumberOfMessages: demoTriggered && !replayed ? 1 : 0,
            mainQueueDepth: 2,
            alarmState: demoTriggered && !replayed ? 'ALARM' : 'OK',
          },
          items: baseItems,
        });
      }
      if (url === '/api/notifications/test-failure' && opts?.method === 'POST') {
        demoTriggered = true;
        return jsonResponse({ ok: true });
      }
      if (url === '/api/notifications/replay-dlq' && opts?.method === 'POST') {
        replayed = true;
        return jsonResponse({ ok: true, replayed: 1 });
      }
      return jsonResponse({}, 404);
    });

    render(<App />);

    const nav = await screen.findByRole('navigation', { name: 'Role navigation' });
    fireEvent.click(within(nav).getByRole('button', { name: 'Notifications & Reliability' }));

    await waitFor(() => {
      expect(screen.getByTestId('notification-provider-badge')).toHaveTextContent(
        'Amazon SQS and SNS',
      );
    });
    expect(screen.getByText('lastmileiq-notifications-dlq')).toBeInTheDocument();
    expect(screen.getByText('Attempt 2 / 3')).toBeInTheDocument();
    expect(screen.getByText('SNS transient throttle')).toBeInTheDocument();

    // High-risk filter hides medium/low notifications
    fireEvent.click(screen.getByLabelText(/High-risk deliveries only/i));
    expect(screen.getByText('Rohan Verma')).toBeInTheDocument();
    expect(screen.queryByText('Priya Nair')).not.toBeInTheDocument();

    // Trigger demo-only forced failure -> shows DEMO-ONLY FORCED FAILURE badge & ALARM
    fireEvent.click(screen.getByRole('button', { name: 'Simulate Demo Failure' }));
    expect(await screen.findByText('DEMO-ONLY FORCED FAILURE')).toBeInTheDocument();
    expect(screen.getByText('ALARM')).toBeInTheDocument();

    // Replay DLQ -> returns to OK
    fireEvent.click(screen.getByRole('button', { name: 'Replay Failed / DLQ' }));
    await waitFor(() => {
      expect(screen.getByText('OK')).toBeInTheDocument();
    });
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/notifications/test-failure',
      expect.objectContaining({ method: 'POST' }),
    );
  });

  it('never fabricates DLQ metrics in Local simulation mode', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => {
      if (url === '/api/auth/me') return jsonResponse({ username: 'owner-demo', role: 'owner' });
      if (String(url).startsWith('/api/orders?')) {
        return jsonResponse({ items: [], counts: { total: 0, pending: 0, delivered: 0, failed: 0 } });
      }
      if (String(url).startsWith('/api/weather')) {
        return jsonResponse({ riskProvider: 'local_risk_engine', source: 'missing' });
      }
      if (String(url).startsWith('/api/notifications?')) {
        return jsonResponse({ provider: 'local_simulation', dlqMetrics: null, items: [] });
      }
      return jsonResponse({}, 404);
    });

    render(<App />);
    const nav = await screen.findByRole('navigation', { name: 'Role navigation' });
    fireEvent.click(within(nav).getByRole('button', { name: 'Notifications & Reliability' }));

    await waitFor(() => {
      expect(screen.getByTestId('notification-provider-badge')).toHaveTextContent(
        'Local simulation',
      );
    });
    expect(screen.getByTestId('dlq-unavailable')).toHaveTextContent(
      /Metrics are never fabricated/i,
    );
  });

  it('reuses identical Idempotency-Key on failed order retry, mints new key on next order, and renders partial CSV errors', async () => {
    const orderKeys = [];
    let failFirstOrderAttempt = true;

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, opts) => {
      if (url === '/api/auth/me') return jsonResponse({ username: 'owner-demo', role: 'owner' });
      if (String(url).startsWith('/api/orders?')) {
        return jsonResponse({ items: [], counts: { total: 0, pending: 0, delivered: 0, failed: 0 } });
      }
      if (String(url).startsWith('/api/weather')) {
        return jsonResponse({ riskProvider: 'local_risk_engine', source: 'missing' });
      }
      if (String(url).startsWith('/api/notifications?')) {
        return jsonResponse({ provider: 'local_simulation', dlqMetrics: null, items: [] });
      }
      if (url === '/api/orders' && opts?.method === 'POST') {
        orderKeys.push(opts.headers['Idempotency-Key']);
        if (failFirstOrderAttempt) {
          failFirstOrderAttempt = false;
          return jsonResponse({ error: 'Temporary server error' }, 500);
        }
        return jsonResponse({ orderId: 'ord-new', status: 'pending', version: 1 }, 201);
      }
      if (url === '/api/orders/import' && opts?.method === 'POST') {
        expect(opts.headers['Idempotency-Key']).toBeTruthy();
        return jsonResponse({
          created: 1,
          orderIds: ['ord-csv-1'],
          errors: [{ row: 3, error: 'Selected slot is full' }],
        });
      }
      return jsonResponse({}, 404);
    });

    render(<App />);
    const nav = await screen.findByRole('navigation', { name: 'Role navigation' });
    fireEvent.click(within(nav).getByRole('button', { name: 'Orders & Import' }));

    // Fill order form and fail first attempt
    const fillForm = (name) => {
      fireEvent.change(screen.getByLabelText('Customer name'), { target: { value: name } });
      fireEvent.change(screen.getByLabelText('Contact'), { target: { value: '9876543210' } });
      fireEvent.change(screen.getByLabelText('Address'), { target: { value: '12 MG Rd' } });
      fireEvent.change(screen.getByLabelText('Latitude'), { target: { value: '27.18' } });
      fireEvent.change(screen.getByLabelText('Longitude'), { target: { value: '78.01' } });
      fireEvent.change(screen.getByLabelText('Slot start (IST)'), { target: { value: '09:00' } });
    };

    fillForm('Asha Verma');
    fireEvent.click(screen.getByRole('button', { name: 'Create order' }));
    expect(await screen.findByText('Temporary server error')).toBeInTheDocument();

    // Retry exact same submission -> reuses same Idempotency-Key
    fireEvent.click(screen.getByRole('button', { name: 'Create order' }));
    expect(await screen.findByText('Order created.')).toBeInTheDocument();
    expect(orderKeys).toHaveLength(2);
    expect(orderKeys[0]).toBe(orderKeys[1]);

    // New order after success -> mints new Idempotency-Key
    fillForm('Second Customer');
    fireEvent.click(screen.getByRole('button', { name: 'Create order' }));
    await waitFor(() => expect(orderKeys).toHaveLength(3));
    expect(orderKeys[2]).not.toBe(orderKeys[1]);

    // Partial CSV import
    const csvContent = [
      'name,contact,address,lat,lng,date,slotStart',
      'Row 1,0000000001,Addr 1,27.17,78.01,2026-12-20,09:00',
      'Row 2,0000000002,Addr 2,27.17,78.01,2026-12-20,12:00',
    ].join('\n');
    const csvFile = new File([csvContent], 'partial.csv', { type: 'text/csv' });
    if (typeof csvFile.text !== 'function') csvFile.text = async () => csvContent;

    const fileInput = screen.getByLabelText('CSV file');
    fireEvent.change(fileInput, { target: { files: [csvFile] } });
    fireEvent.submit(fileInput.closest('form'));

    expect(await screen.findByText(/Partial import: 1 created, 1 failed/i)).toBeInTheDocument();
    expect(screen.getByText('Row 3: Selected slot is full')).toBeInTheDocument();
  });
});
