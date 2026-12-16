/**
 * "This was deleted": a screen that deletes an item tells the lists that
 * show it, so they drop it at once (#627) instead of waiting for a reload
 * and then opening a 404.
 */
import { useEffect, useRef } from 'react';

type Kind = 'person';
const listeners = new Set<(kind: Kind, id: string) => void>();

/** Tell open lists that ``id`` is gone. */
export function notifyRemoved(kind: Kind, id: string): void {
  for (const fn of [...listeners]) fn(kind, id);
}

/** Run ``onRemoved(id)`` when an item of ``kind`` is deleted elsewhere. */
export function useRemoved(kind: Kind, onRemoved: (id: string) => void): void {
  const latest = useRef(onRemoved);
  useEffect(() => {
    latest.current = onRemoved;
  });
  useEffect(() => {
    const fn = (k: Kind, id: string) => {
      if (k === kind) latest.current(id);
    };
    listeners.add(fn);
    return () => {
      listeners.delete(fn);
    };
  }, [kind]);
}
