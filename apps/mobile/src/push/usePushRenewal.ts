/**
 * Keep this device's Web Push subscription current while the owner uses the
 * app: when it opens and each time it comes back to the foreground. Silent:
 * no prompt, no message; a failure waits for the next time.
 */
import { useEffect, useRef } from 'react';
import { AppState } from 'react-native';

import type { ApiClient } from '@/api/client';

import { currentEnv, pushSupport, renewal, setWanted, wanted } from './webPush';
import type { Env } from './webPush';

type Call = <T>(fn: (api: ApiClient) => Promise<T>) => Promise<T>;

export interface Renewer {
  renewal: typeof renewal;
}

/** One renewal pass. Exported for tests. */
export async function renewOnce(call: Call, env: Env | null, browser: Renewer = { renewal }): Promise<boolean> {
  if (pushSupport(env) !== 'supported') return false;
  const config = await call((api) => api.pushConfig());
  if (!config.public_key) return false;
  // Turned on before this flag existed: the server's record says so.
  if (config.subscribed && !wanted()) setWanted(true);
  const sub = await browser.renewal(config.public_key, config.endpoint_sha256);
  if (!sub) return false;
  await call((api) => api.putPushSubscription(sub));
  return true;
}

export function usePushRenewal(call: Call, active: boolean, env?: Env | null): void {
  const busy = useRef(false);
  // Read once: the environment doesn't change while the app runs.
  const envRef = useRef(env === undefined ? currentEnv() : env);
  useEffect(() => {
    if (!active) return;
    const run = () => {
      if (busy.current) return;
      busy.current = true;
      renewOnce(call, envRef.current)
        .catch(() => undefined)
        .finally(() => {
          busy.current = false;
        });
    };
    run();
    const sub = AppState.addEventListener('change', (state) => {
      if (state === 'active') run();
    });
    return () => sub?.remove();
  }, [call, active]);
}
