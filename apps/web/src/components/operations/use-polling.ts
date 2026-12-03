"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

import { ApiError } from "@/lib/api/client";

export interface Polled<T> {
  data: T | null;
  error: string | null;
  loading: boolean;
  /** When the data shown was fetched (client clock). */
  updatedAt: Date | null;
  refresh: () => void;
}

/**
 * Fetch, then re-fetch every `intervalMs` while the tab is visible. Hidden tabs do not poll; the
 * data refreshes as soon as the tab becomes visible again. `deps` restart the cycle (filters).
 * Pass intervalMs = 0 to fetch once (and on refresh()).
 */
export function usePolling<T>(
  load: (signal: AbortSignal) => Promise<T>,
  deps: readonly unknown[],
  intervalMs = 15_000,
): Polled<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);
  const [tick, setTick] = useState(0);
  // Loading = the latest finished fetch was for other inputs (data from them stays visible).
  const depsKey = JSON.stringify(deps);
  const [doneKey, setDoneKey] = useState<string | null>(null);
  const loadRef = useRef(load);
  useLayoutEffect(() => {
    loadRef.current = load;
  });

  const refresh = useCallback(() => setTick((n) => n + 1), []);

  useEffect(() => {
    let controller: AbortController | null = null;
    let timer: number | undefined;
    let stopped = false;

    const run = async () => {
      controller?.abort();
      controller = new AbortController();
      try {
        const result = await loadRef.current(controller.signal);
        if (stopped) return;
        setData(result);
        setError(null);
        setUpdatedAt(new Date());
      } catch (err) {
        if (stopped || controller.signal.aborted) return;
        setError(err instanceof ApiError || err instanceof Error ? err.message : "Request failed.");
      } finally {
        if (!stopped) setDoneKey(depsKey);
      }
    };

    const schedule = () => {
      window.clearTimeout(timer);
      if (intervalMs > 0 && document.visibilityState === "visible") {
        timer = window.setTimeout(async () => {
          await run();
          if (!stopped) schedule();
        }, intervalMs);
      }
    };

    const onVisibility = () => {
      if (document.visibilityState === "visible") {
        void run().then(() => !stopped && schedule());
      } else {
        window.clearTimeout(timer);
      }
    };

    void run().then(() => !stopped && schedule());
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      stopped = true;
      controller?.abort();
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, intervalMs, tick]);

  return { data, error, loading: doneKey !== depsKey, updatedAt, refresh };
}
