import { useCallback, useEffect, useRef, useState } from 'react';

/**
 * What to read again after a wearable sync, upload or delete (#3071).
 *
 * The rows are stored by the time the request answers, so the charts redraw at
 * once (`revision`). The record may not be: some syncs leave it to a background
 * worker that finishes later, so it is read at once and twice more. Held by
 * whoever outlives the tab, so that leaving the tab does not stop those reads.
 */

// How long after the previous read each later one starts: one at a time, so an
// older answer cannot land on a newer one.
const REREAD_DELAYS_MS = [3_000, 7_000];

export interface ReadingsRefresh {
  revision: number;
  readingsChanged: () => void;
}

export function useReadingsRefresh(onRefresh?: () => void | Promise<void>): ReadingsRefresh {
  const [revision, setRevision] = useState(0);
  const mounted = useRef(false);
  const timer = useRef<number | undefined>(undefined);
  const latest = useRef(0);
  // The newest callback: a read made later must not call an old one.
  const refresh = useRef(onRefresh);
  useEffect(() => {
    refresh.current = onRefresh;
  }, [onRefresh]);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      window.clearTimeout(timer.current);
    };
  }, []);

  const readingsChanged = useCallback(() => {
    const run = ++latest.current;
    window.clearTimeout(timer.current);
    setRevision(count => count + 1);
    const read = async (next: number) => {
      await refresh.current?.();
      if (!mounted.current || run !== latest.current || next >= REREAD_DELAYS_MS.length) return;
      timer.current = window.setTimeout(() => void read(next + 1), REREAD_DELAYS_MS[next]);
    };
    // A sync that answers after the page has closed still reads the record, once.
    void read(0);
  }, []);

  return { revision, readingsChanged };
}

/** The record's wearable values as one string: it changes when a re-derivation moved any of them. */
export function wearableValuesKey(record: Record<string, unknown> | undefined): string {
  return Object.keys(record ?? {})
    .filter(name => name.startsWith('wearable_') || name.endsWith('_30d'))
    .sort()
    .map(name => `${name}=${String(record?.[name])}`)
    .join('|');
}
