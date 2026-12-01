import { createContext } from 'react';
import type { OmopFocus } from '@/components/Patient/omopRows';

export interface MetricContextValue {
  personId?: number;
  /** Set where the OMOP tab is offered: staff and org admins, outside patient mode. */
  onOpenOmopRows?: (focus: OmopFocus) => void;
  /** Set where the reader may open the mapping pages: a 30-day value then links to its source codes' mappings. */
  canOpenMappings?: boolean;
  /** Changes when the record's readings do (its last sync), so a chart drawn in place reads again. */
  refreshKey?: string;
  /** Draw each 30-day value's chart in place, with the value over it, instead of behind a button. */
  inlineCharts?: boolean;
}

export const MetricContext = createContext<MetricContextValue>({});
export const WearableMetricProvider = MetricContext.Provider;
