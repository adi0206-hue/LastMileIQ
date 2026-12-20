/**
 * Centralized API service for LastMileIQ.
 * All endpoints use relative /api URLs proxied by Vite to http://localhost:8000:
 *   POST /api/auth/login
 *   POST /api/auth/logout
 *   GET  /api/auth/me
 *   POST /api/orders
 *   POST /api/orders/import
 *   GET  /api/orders
 *   POST /api/orders/{id}/reschedule-link
 *   GET  /api/weather
 *   POST /api/simulate
 *   GET  /api/reschedule/{id}?token=...
 *   POST /api/reschedule/{id}
 *   GET  /api/agent/orders?date=...
 *   POST /api/sync
 *   GET  /api/notifications?date=...
 *   POST /api/notifications/test-failure
 *   POST /api/notifications/replay-dlq
 *   POST /api/routes/plan
 */
import {
  ApiError,
  classifyRescheduleErrorCode,
  defaultOrdersAdapter,
  getDataSource,
  login,
  session,
  signOut,
  subscribeDataSource,
} from './adapters/ordersAdapter';

export { ApiError, classifyRescheduleErrorCode, getDataSource, subscribeDataSource };

export const authApi = {
  login,
  logout: signOut,
  me: session,
};

export const ordersApi = {
  list: (day, options) => defaultOrdersAdapter.listOrders(day, options),
  get: (id) => defaultOrdersAdapter.getOrder(id),
  create: (payload, idempotencyKey) => defaultOrdersAdapter.createOrder(payload, idempotencyKey),
  importCsv: (csv, sample, idempotencyKey) =>
    defaultOrdersAdapter.importOrders(csv, sample, idempotencyKey),
};

export const weatherApi = {
  get: (params) => defaultOrdersAdapter.getWeather(params),
  refresh: (date) => defaultOrdersAdapter.refreshWeather(date),
  simulate: (payload) => defaultOrdersAdapter.simulateFog(payload),
};

export const rescheduleApi = {
  createLink: (orderId) => defaultOrdersAdapter.generateRescheduleLink(orderId),
  getPortal: (orderId, token) => defaultOrdersAdapter.getReschedulePortal(orderId, token),
  submit: (orderId, payload) => defaultOrdersAdapter.submitReschedule(orderId, payload),
};

export const agentApi = {
  listDirectory: () => defaultOrdersAdapter.listAgents(),
  assignOrder: (orderId, payload) => defaultOrdersAdapter.assignOrder(orderId, payload),
  listAssigned: (day) => defaultOrdersAdapter.listAgentOrders(day),
  sync: (events) => defaultOrdersAdapter.syncAgentEvents(events),
};

export const notificationsApi = {
  list: (params) => defaultOrdersAdapter.listNotifications(params),
  triggerDemoFailure: (payload) => defaultOrdersAdapter.triggerDemoNotificationFailure(payload),
  replayDlq: (payload) => defaultOrdersAdapter.replayDlqNotifications(payload),
};

export const routesApi = {
  plan: (payload) => defaultOrdersAdapter.planRoute(payload),
};

export const listOrders = ordersApi.list;
export const getOrder = ordersApi.get;
export const createOrder = ordersApi.create;
export const importOrders = ordersApi.importCsv;
export const getWeather = weatherApi.get;
export const refreshWeather = weatherApi.refresh;
export const simulateFog = weatherApi.simulate;
export const generateRescheduleLink = rescheduleApi.createLink;
export const getReschedulePortal = rescheduleApi.getPortal;
export const submitReschedule = rescheduleApi.submit;
export const listAgents = agentApi.listDirectory;
export const assignOrderToAgent = agentApi.assignOrder;
export const listAgentOrders = agentApi.listAssigned;
export const syncAgentEvents = agentApi.sync;
export const listNotifications = notificationsApi.list;
export const triggerDemoNotificationFailure = notificationsApi.triggerDemoFailure;
export const replayDlqNotifications = notificationsApi.replayDlq;
export const planRoute = routesApi.plan;
export const probeBackend = () => defaultOrdersAdapter.probeBackend();
export const resetLocalFallback = (options) => defaultOrdersAdapter.resetLocalFallback(options);
