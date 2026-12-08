import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { LabResultCard, LabResultValue } from "@/federation/types";

import { LabValueCard } from "./LabValueCard";

function value(v: number, unit: string | null): LabResultValue {
  return {
    measurement_id: 1,
    value: v,
    value_string: null,
    unit,
    status: "unknown" as LabResultValue["status"],
    measured_at: "2026-07-18",
    range_low: null,
    range_high: null,
    source: "device",
    lab_name: null,
    report_filename: null,
  };
}

function card(conceptCode: string, unit: string, name: string): LabResultCard {
  return {
    concept_id: 1,
    concept_code: conceptCode,
    concept_name: name,
    original_name: null,
    vocabulary_id: "LOINC",
    category: "Vitals",
    values: [value(72, unit)],
  };
}

describe("LabValueCard units (#3140)", () => {
  it("spells a heart rate's per-minute unit as bpm", () => {
    render(<LabValueCard card={card("8867-4", "/min", "Heart rate")} onNavigate={() => {}} />);

    expect(screen.getByText("bpm")).toBeInTheDocument();
    expect(screen.queryByText("/min")).not.toBeInTheDocument();
  });

  it("keeps the shared per-minute code for a respiratory rate", () => {
    render(<LabValueCard card={card("9279-1", "/min", "Respiratory rate")} onNavigate={() => {}} />);

    expect(screen.getByText("/min")).toBeInTheDocument();
    expect(screen.queryByText("bpm")).not.toBeInTheDocument();
  });
});
