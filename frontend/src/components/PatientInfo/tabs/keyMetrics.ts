import { createContext } from 'react';

/** What a chart's handle carries while it is dragged: the field's name. */
export const METRIC_MIME = 'application/x-promop-metric';
/** The label the tab shows for that field, so the strip names it the same. */
export const METRIC_LABEL_MIME = 'application/x-promop-metric-label';
export const MAX_KEY_METRICS = 5;

export interface KeyMetricsValue {
  pinned: string[];
  /** field -> the tab's label for it, where one was given when it was pinned. */
  labels: Record<string, string>;
  /** Adds the field to the strip, or takes it off. False when the strip is full. */
  toggle: (name: string, label?: string) => boolean;
}

export const KeyMetricsContext = createContext<KeyMetricsValue | null>(null);
