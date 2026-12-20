/**
 * Runtime configuration for LastMileIQ frontend.
 *
 * Local dev: requests use relative /api URLs proxied by Vite to http://localhost:8000.
 * AWS: set VITE_API_BASE_URL to the API Gateway URL printed as the `ApiUrl` stack output
 * (e.g. https://abc123.execute-api.ap-south-1.amazonaws.com); sign-in is then a real Amazon Cognito login.
 */
export function readConfig(env = import.meta.env) {
  const requestedDataMode = (env.VITE_DATA_MODE || 'hybrid').trim().toLowerCase();
  const dataMode = requestedDataMode === 'api-only' ? 'api-only' : 'hybrid';

  const origin = (env.VITE_API_BASE_URL || '').trim().replace(/\/+$/, '');
  const apiBase = origin ? `${origin}/api` : '/api';
  const showDemoLogin = (env.VITE_SHOW_DEMO_LOGIN || 'true').trim().toLowerCase() !== 'false';

  return {
    apiBase,
    apiOrigin: origin || null,
    dataMode,
    showDemoLogin,
    defaultSlotCapacity: 8,
  };
}

export const appConfig = readConfig();
