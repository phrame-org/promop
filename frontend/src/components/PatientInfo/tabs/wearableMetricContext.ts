import { createContext } from 'react';
import type { OmopFocus } from '@/components/Patient/omopRows';

/** One device's own value of a 30-day field that two or more devices feed. */
export interface SourceValue {
  source: string;
  label: string;
  value: number | null;
}

export interface MetricContextValue {
  personId?: number;
  /** Set where the OMOP tab is offered: staff and org admins, outside patient mode. */
  onOpenOmopRows?: (focus: OmopFocus) => void;
  /** Set where the reader may open the mapping pages: a 30-day value then links to its source codes' mappings. */
  canOpenMappings?: boolean;
  /** Each device's own value, for the fields two or more devices feed. */
  sourceValues?: Record<string, SourceValue[]>;
  /** Draw each 30-day value's chart in place, with the value over it, instead of behind a button. */
  inlineCharts?: boolean;
}

export const MetricContext = createContext<MetricContextValue>({});
export const WearableMetricProvider = MetricContext.Provider;
