"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError } from "@/lib/api";

export interface Loaded<T> {
  data: T | undefined;
  error: ApiError | null;
  reload: () => Promise<void>;
}

/**
 * Loads data on mount and whenever `key` changes. While `pollMs(data)` returns a number the data is
 * refreshed at that interval, e.g. while a meeting is still processing.
 */
export function useLoad<T>(load: () => Promise<T>, key: string, pollMs?: (data: T) => number | null): Loaded<T> {
  const [data, setData] = useState<T>();
  const [error, setError] = useState<ApiError | null>(null);
  const loader = useRef(load);
  loader.current = load;
  const generation = useRef(0);

  const reload = useCallback(async () => {
    const mine = ++generation.current;
    try {
      const result = await loader.current();
      if (mine !== generation.current) return; // a newer request has started
      setData(result);
      setError(null);
    } catch (caught) {
      if (mine !== generation.current) return;
      setError(caught instanceof ApiError ? caught : new ApiError("Something went wrong.", 0));
    }
  }, []);

  useEffect(() => {
    setData(undefined);
    void reload();
  }, [key, reload]);

  const interval = data === undefined || !pollMs ? null : pollMs(data);
  useEffect(() => {
    if (interval === null) return;
    const timer = setInterval(() => void reload(), interval);
    return () => clearInterval(timer);
  }, [interval, reload]);

  return { data, error, reload };
}
