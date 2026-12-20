import '@testing-library/jest-dom/vitest';
import 'fake-indexeddb/auto';
import { afterEach } from 'vitest';
import { cleanup } from '@testing-library/react';
import { clearAllOfflineData } from '../offline/agentDb';

afterEach(async () => {
  cleanup();
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.history.pushState({}, '', '/');
  Object.defineProperty(window.navigator, 'onLine', {
    configurable: true,
    value: true,
  });
  await clearAllOfflineData().catch(() => {});
});
