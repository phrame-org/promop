import { normalizedLabValue } from '@/utils/normalizedLabs';
import { useMemo } from "react";
import { useInfiniteOmopQuery } from "@/hooks/useInfiniteOmopQuery";
import type { MeasurementRow } from "@/types/omop";
import type { LabResultValue, LabValueStatus } from "@/federation/types";

function deriveStatus(
  value: number | null,
  rangeLow: number | null,
  rangeHigh: number | null,
): LabValueStatus {
  if (value == null || (rangeLow == null && rangeHigh == null)) return "unknown";
  if (rangeLow != null && value < rangeLow) return "below";
  if (rangeHigh != null && value > rangeHigh) return "above";
  return "in_range";
}

/** One row as the labs views read it; `normalized` applies the instance's
 *  canonical unit where a preference exists. Shared by History and the Labs
 *  tab so a new read field lands in both (#3140). */
export function measurementToLabValue(
  m: MeasurementRow,
  { normalized = false }: { normalized?: boolean } = {},
): LabResultValue {
  const source: LabResultValue = {
    normalized: m.normalized,
    measurement_id: m.measurement_id,
    value: m.value_as_number,
    value_string: m.value_as_string,
    // The proven unit (#2249), not the source one a converted row keeps (#3140).
    unit: m.stored_unit ?? null,
    conceptCode: m.concept_code ?? null,
    status: deriveStatus(m.value_as_number, m.range_low, m.range_high),
    measured_at: m.measurement_date ?? m.measurement_datetime ?? "",
    range_low: m.range_low,
    range_high: m.range_high,
    source: m.measurement_source_value,
    lab_name: null,
    report_filename: null,
  };
  return normalized ? normalizedLabValue(source) : source;
}

export interface LabMeasurementGroup {
  sourceValue: string;
  unit: string;
  /** What the group measures, so only a heart rate's `/min` reads bpm (#3140). */
  conceptCode: string | null;
  values: LabResultValue[];
}

/**
 * Fetches all measurements for a person and groups them by source_value.
 * Used by LabsTab to show trend chart icons next to fields with 3+ data points.
 */
export function useLabMeasurements(personId: number | undefined) {
  const { allResults, isLoading } = useInfiniteOmopQuery<MeasurementRow>(
    "measurements",
    personId,
  );

  const grouped = useMemo(() => {
    const map = new Map<string, MeasurementRow[]>();
    for (const m of allResults) {
      const key = m.measurement_source_value;
      if (!key) continue;
      const group = map.get(key);
      if (group) group.push(m);
      else map.set(key, [m]);
    }
    const result = new Map<string, LabMeasurementGroup>();
    for (const [key, items] of map) {
      // The first proven unit, so an unproven row's `null` does not become the
      // "" the chart's filter keeps while the proven rows drop out (#3140).
      const normalized = items.find((m) => m.normalized?.unit)?.normalized?.unit;
      const stored = items.find((m) => m.stored_unit)?.stored_unit;
      const withCode = items.find((m) => m.concept_code) ?? items[0];
      result.set(key, {
        sourceValue: key,
        unit: normalized ?? stored ?? "",
        conceptCode: withCode.concept_code ?? null,
        values: items.map((m) => measurementToLabValue(m, { normalized: true })),
      });
    }
    return result;
  }, [allResults]);

  return { grouped, isLoading };
}
