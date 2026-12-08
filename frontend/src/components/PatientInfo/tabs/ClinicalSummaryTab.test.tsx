import { render, screen, fireEvent } from "@testing-library/react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import ClinicalSummaryTab from "./ClinicalSummaryTab";

// ---------------------------------------------------------------------------
// Mocks
// ---------------------------------------------------------------------------

const mockInfiniteQuery = vi.fn();
vi.mock("@/hooks/useInfiniteOmopQuery", () => ({
  useInfiniteOmopQuery: (...args: unknown[]) => mockInfiniteQuery(...args),
}));

vi.mock("../Section", () => ({
  default: ({ title, children }: { title: string; children: React.ReactNode }) => (
    <div data-testid={`section-${title}`}>{title}{children}</div>
  ),
}));

vi.mock("@/components/labs/LabTrendChart", () => ({
  LabTrendChart: ({ values, unit }: { values: unknown[]; unit: string }) => (
    <div data-testid="lab-trend-chart">
      Chart: {values.length} values, unit={unit}
    </div>
  ),
}));

vi.mock("@/components/UI/InfiniteScrollSentinel", () => ({
  InfiniteScrollSentinel: () => <div data-testid="scroll-sentinel" />,
}));

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function emptyQuery(_endpoint: string) {
  return {
    allResults: [],
    totalCount: 0,
    isLoading: false,
    hasNextPage: false,
    isFetchingNextPage: false,
    fetchNextPage: vi.fn(),
    data: { pages: [{ count: 0, next: null, previous: null, results: [] }] },
  };
}

function queryWith<T>(endpoint: string, rows: T[], total?: number) {
  return {
    allResults: rows,
    totalCount: total ?? rows.length,
    isLoading: false,
    hasNextPage: false,
    isFetchingNextPage: false,
    fetchNextPage: vi.fn(),
    data: {
      pages: [{ count: total ?? rows.length, next: null, previous: null, results: rows }],
    },
  };
}

function setupEmptyQueries() {
  mockInfiniteQuery.mockImplementation((endpoint: string) => emptyQuery(endpoint));
}

function renderTab(
  formData: Record<string, unknown> = {},
  onNavigateToLabs = vi.fn(),
) {
  return {
    onNavigateToLabs,
    ...render(
      <ClinicalSummaryTab formData={formData} onNavigateToLabs={onNavigateToLabs} />,
    ),
  };
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

beforeEach(() => {
  mockInfiniteQuery.mockReset();
});

describe("ClinicalSummaryTab — empty state", () => {
  it("renders global empty state when all domains are empty", () => {
    setupEmptyQueries();
    renderTab();
    expect(screen.getByText(/no clinical data yet/i)).toBeInTheDocument();
  });

  it("shows CTA link to Labs tab", () => {
    setupEmptyQueries();
    const { onNavigateToLabs } = renderTab();
    const link = screen.getByRole("button", { name: /labs tab/i });
    fireEvent.click(link);
    expect(onNavigateToLabs).toHaveBeenCalled();
  });

  it("does not show empty state when wearable data exists", () => {
    setupEmptyQueries();
    renderTab({ resting_heart_rate_avg_30d: 65 });
    expect(screen.queryByText(/no clinical data yet/i)).not.toBeInTheDocument();
  });
});

describe("ClinicalSummaryTab — conditions section", () => {
  it("renders condition rows", () => {
    mockInfiniteQuery.mockImplementation((endpoint: string) => {
      if (endpoint === "conditions") {
        return queryWith("conditions", [
          {
            condition_occurrence_id: 1,
            person: 100,
            condition_source_value: "Type 2 diabetes",
            condition_start_date: "2024-01-15",
            condition_end_date: null,
            condition_status_source_value: "active",
            condition_concept: 123,
            is_erroneous: false,
          },
        ]);
      }
      return emptyQuery(endpoint);
    });
    renderTab({ person_id: 100 });
    expect(screen.getByText("Type 2 diabetes")).toBeInTheDocument();
    expect(screen.getByText("active")).toBeInTheDocument();
  });
});

describe("ClinicalSummaryTab — medications section", () => {
  it("renders drug exposure rows", () => {
    mockInfiniteQuery.mockImplementation((endpoint: string) => {
      if (endpoint === "drug-exposures") {
        return queryWith("drug-exposures", [
          {
            drug_exposure_id: 1,
            person: 100,
            drug_source_value: "Metformin 500mg",
            drug_exposure_start_date: "2024-03-01",
            drug_exposure_end_date: null,
            days_supply: 30,
            drug_concept: 456,
            is_erroneous: false,
          },
        ]);
      }
      return emptyQuery(endpoint);
    });
    renderTab({ person_id: 100 });
    expect(screen.getByText("Metformin 500mg")).toBeInTheDocument();
    expect(screen.getByText("30")).toBeInTheDocument();
  });
});

describe("ClinicalSummaryTab — procedures section", () => {
  it("renders procedure rows", () => {
    mockInfiniteQuery.mockImplementation((endpoint: string) => {
      if (endpoint === "procedures") {
        return queryWith("procedures", [
          {
            procedure_occurrence_id: 1,
            person: 100,
            procedure_source_value: "Colonoscopy",
            procedure_date: "2024-06-15",
            procedure_end_date: null,
            procedure_concept: 789,
            is_erroneous: false,
          },
        ]);
      }
      return emptyQuery(endpoint);
    });
    renderTab({ person_id: 100 });
    expect(screen.getByText("Colonoscopy")).toBeInTheDocument();
  });
});

describe("ClinicalSummaryTab — lab results (measurements)", () => {
  it("shows trend chart for measurement groups with 3+ readings", () => {
    const measurements = [
      { measurement_id: 1, person: 100, measurement_source_value: "Hemoglobin", measurement_date: "2024-01-01", value_as_number: 14.0, unit_source_value: "g/dL", range_low: 12, range_high: 17, measurement_concept: 10, is_erroneous: false, value_as_string: null, measurement_datetime: null },
      { measurement_id: 2, person: 100, measurement_source_value: "Hemoglobin", measurement_date: "2024-02-01", value_as_number: 13.5, unit_source_value: "g/dL", range_low: 12, range_high: 17, measurement_concept: 10, is_erroneous: false, value_as_string: null, measurement_datetime: null },
      { measurement_id: 3, person: 100, measurement_source_value: "Hemoglobin", measurement_date: "2024-03-01", value_as_number: 14.2, unit_source_value: "g/dL", range_low: 12, range_high: 17, measurement_concept: 10, is_erroneous: false, value_as_string: null, measurement_datetime: null },
    ];
    mockInfiniteQuery.mockImplementation((endpoint: string) => {
      if (endpoint === "measurements") return queryWith("measurements", measurements);
      return emptyQuery(endpoint);
    });
    renderTab({ person_id: 100 });
    expect(screen.getByTestId("lab-trend-chart")).toBeInTheDocument();
    expect(screen.getByText(/3 values/)).toBeInTheDocument();
  });

  it("prints a table value with the shared number formatter (#2612)", () => {
    // The API sends a DecimalField as a string with all five stored places.
    const measurements = [
      { measurement_id: 1, person: 100, measurement_source_value: "Kappa/Lambda ratio", measurement_date: "2024-01-01", value_as_number: "52.38500", unit_source_value: null, range_low: null, range_high: null, measurement_concept: 10, is_erroneous: false, value_as_string: null, measurement_datetime: null },
      { measurement_id: 2, person: 100, measurement_source_value: "Kappa/Lambda ratio", measurement_date: "2024-02-01", value_as_number: "96.71500", unit_source_value: null, range_low: null, range_high: null, measurement_concept: 10, is_erroneous: false, value_as_string: null, measurement_datetime: null },
    ];
    mockInfiniteQuery.mockImplementation((endpoint: string) => {
      if (endpoint === "measurements") return queryWith("measurements", measurements);
      return emptyQuery(endpoint);
    });
    renderTab({ person_id: 100 });
    expect(screen.getByText("96.72")).toBeInTheDocument();
    expect(screen.getByText("52.38")).toBeInTheDocument();
    expect(screen.queryByText("96.71500")).not.toBeInTheDocument();
  });

  it("shows a string answer instead of a fabricated zero (#2612)", () => {
    // A null Decimal arrives as "": it is absent, not 0.
    const measurements = [
      { measurement_id: 1, person: 100, measurement_source_value: "Blood pressure", measurement_date: "2024-01-01", value_as_number: "", unit_source_value: "mm[Hg]", range_low: null, range_high: null, measurement_concept: 12, is_erroneous: false, value_as_string: "normal", measurement_datetime: null },
    ];
    mockInfiniteQuery.mockImplementation((endpoint: string) => {
      if (endpoint === "measurements") return queryWith("measurements", measurements);
      return emptyQuery(endpoint);
    });
    renderTab({ person_id: 100 });
    expect(screen.getByText("normal")).toBeInTheDocument();
    expect(screen.queryByText("0")).not.toBeInTheDocument();
  });

  it("keeps a qualitative reading in a table when the group grows (#2612)", () => {
    // The chart plots numeric values; a blank decimal would have been plotted
    // as 0 and the text answer would disappear with a third reading.
    const measurements = [
      { measurement_id: 1, person: 100, measurement_source_value: "Blood pressure", measurement_date: "2024-01-01", value_as_number: "", unit_source_value: null, range_low: null, range_high: null, measurement_concept: 12, is_erroneous: false, value_as_string: "normal", measurement_datetime: null },
      { measurement_id: 2, person: 100, measurement_source_value: "Blood pressure", measurement_date: "2024-02-01", value_as_number: "", unit_source_value: null, range_low: null, range_high: null, measurement_concept: 12, is_erroneous: false, value_as_string: "high", measurement_datetime: null },
      { measurement_id: 3, person: 100, measurement_source_value: "Blood pressure", measurement_date: "2024-03-01", value_as_number: "", unit_source_value: null, range_low: null, range_high: null, measurement_concept: 12, is_erroneous: false, value_as_string: "low", measurement_datetime: null },
    ];
    mockInfiniteQuery.mockImplementation((endpoint: string) => {
      if (endpoint === "measurements") return queryWith("measurements", measurements);
      return emptyQuery(endpoint);
    });
    renderTab({ person_id: 100 });
    expect(screen.queryByTestId("lab-trend-chart")).not.toBeInTheDocument();
    expect(screen.getByText("normal")).toBeInTheDocument();
    expect(screen.getByText("high")).toBeInTheDocument();
  });

  it("does not round a small nonzero result to zero (#2612)", () => {
    // A free-light-chain ratio of 0.004 is a result; the formatter must keep
    // it visible rather than printing "0".
    const measurements = [
      { measurement_id: 1, person: 100, measurement_source_value: "Kappa/Lambda ratio", measurement_date: "2024-01-01", value_as_number: "0.00400", unit_source_value: null, range_low: null, range_high: null, measurement_concept: 11, is_erroneous: false, value_as_string: null, measurement_datetime: null },
      { measurement_id: 2, person: 100, measurement_source_value: "Kappa/Lambda ratio", measurement_date: "2024-02-01", value_as_number: "0.00420", unit_source_value: null, range_low: null, range_high: null, measurement_concept: 11, is_erroneous: false, value_as_string: null, measurement_datetime: null },
    ];
    mockInfiniteQuery.mockImplementation((endpoint: string) => {
      if (endpoint === "measurements") return queryWith("measurements", measurements);
      return emptyQuery(endpoint);
    });
    renderTab({ person_id: 100 });
    expect(screen.getByText("0.004")).toBeInTheDocument();
    expect(screen.getByText("0.0042")).toBeInTheDocument();
    expect(screen.queryByText("0")).not.toBeInTheDocument();
  });

  it("does not show trend chart for groups with <3 readings", () => {
    const measurements = [
      { measurement_id: 1, person: 100, measurement_source_value: "Hemoglobin", measurement_date: "2024-01-01", value_as_number: 14.0, unit_source_value: "g/dL", range_low: 12, range_high: 17, measurement_concept: 10, is_erroneous: false, value_as_string: null, measurement_datetime: null },
      { measurement_id: 2, person: 100, measurement_source_value: "Hemoglobin", measurement_date: "2024-02-01", value_as_number: 13.5, unit_source_value: "g/dL", range_low: 12, range_high: 17, measurement_concept: 10, is_erroneous: false, value_as_string: null, measurement_datetime: null },
    ];
    mockInfiniteQuery.mockImplementation((endpoint: string) => {
      if (endpoint === "measurements") return queryWith("measurements", measurements);
      return emptyQuery(endpoint);
    });
    renderTab({ person_id: 100 });
    expect(screen.queryByTestId("lab-trend-chart")).not.toBeInTheDocument();
  });

  it("labels a converted value with its stored unit, not its source unit (#3140)", () => {
    // 1 g/dL was stored as 10 g/L: the source unit is what was sent, not the
    // unit of the number beside it.
    const measurements = [
      { measurement_id: 1, person: 100, measurement_source_value: "Albumin", concept_name: "Albumin", concept_code: "1751-7", measurement_date: "2024-01-01", value_as_number: "10.00000", stored_unit: "g/L", unit_source_value: "g/dL", range_low: null, range_high: null, measurement_concept: 10, is_erroneous: false, value_as_string: null, measurement_datetime: null },
    ];
    mockInfiniteQuery.mockImplementation((endpoint: string) => {
      if (endpoint === "measurements") return queryWith("measurements", measurements);
      return emptyQuery(endpoint);
    });
    renderTab({ person_id: 100 });
    expect(screen.getByText("g/L")).toBeInTheDocument();
    expect(screen.queryByText("g/dL")).not.toBeInTheDocument();
  });

  it("keeps the shared per-minute code for a respiratory rate (#3140)", () => {
    const measurements = [
      { measurement_id: 1, person: 100, measurement_source_value: "respiratory_rate", concept_name: "Respiratory rate", concept_code: "9279-1", measurement_date: "2024-01-01", value_as_number: 16, stored_unit: "/min", unit_source_value: "/min", range_low: null, range_high: null, measurement_concept: 20, is_erroneous: false, value_as_string: null, measurement_datetime: null },
    ];
    mockInfiniteQuery.mockImplementation((endpoint: string) => {
      if (endpoint === "measurements") return queryWith("measurements", measurements);
      return emptyQuery(endpoint);
    });
    renderTab({ person_id: 100 });
    expect(screen.getByText("/min")).toBeInTheDocument();
    expect(screen.queryByText("bpm")).not.toBeInTheDocument();
  });

  it("spells a heart rate's per-minute unit as bpm (#3140)", () => {
    const measurements = [
      { measurement_id: 1, person: 100, measurement_source_value: "heartrate", concept_name: "Heart rate", concept_code: "8867-4", measurement_date: "2024-01-01", value_as_number: 72, stored_unit: "/min", unit_source_value: "/min", range_low: null, range_high: null, measurement_concept: 21, is_erroneous: false, value_as_string: null, measurement_datetime: null },
    ];
    mockInfiniteQuery.mockImplementation((endpoint: string) => {
      if (endpoint === "measurements") return queryWith("measurements", measurements);
      return emptyQuery(endpoint);
    });
    renderTab({ person_id: 100 });
    expect(screen.getByText("bpm")).toBeInTheDocument();
    expect(screen.queryByText("/min")).not.toBeInTheDocument();
  });

  it("leaves the unit blank when none is proven (#3140)", () => {
    // The source unit says g/dL, but the sent number cannot prove which unit
    // the number is in: History must not label it.
    const measurements = [
      { measurement_id: 1, person: 100, measurement_source_value: "Albumin", concept_name: "Albumin", concept_code: "1751-7", measurement_date: "2024-01-01", value_as_number: "40.00000", stored_unit: null, unit_source_value: "g/dL", range_low: null, range_high: null, measurement_concept: 10, is_erroneous: false, value_as_string: null, measurement_datetime: null },
    ];
    mockInfiniteQuery.mockImplementation((endpoint: string) => {
      if (endpoint === "measurements") return queryWith("measurements", measurements);
      return emptyQuery(endpoint);
    });
    renderTab({ person_id: 100 });
    expect(screen.queryByText("g/dL")).not.toBeInTheDocument();
    expect(screen.getByText("\u2014")).toBeInTheDocument();
  });

  it("keeps a mixed-unit group in the table instead of charting one unit (#3140)", () => {
    // The newest row is unproven; the chart filters on one unit string, so a
    // chart here would drop the proven readings. The table shows all of them.
    const measurement = (id: number, date: string, stored: string | null, value: string) => ({
      measurement_id: id, person: 100, measurement_source_value: "Albumin",
      concept_name: "Albumin", concept_code: "1751-7", measurement_date: date,
      value_as_number: value, stored_unit: stored, unit_source_value: "g/dL",
      range_low: null, range_high: null, measurement_concept: 10,
      is_erroneous: false, value_as_string: null, measurement_datetime: null,
    });
    const measurements = [
      measurement(4, "2024-04-01", null, "41.00000"),
      measurement(3, "2024-03-01", "g/L", "40.00000"),
      measurement(2, "2024-02-01", "g/L", "39.00000"),
      measurement(1, "2024-01-01", "g/L", "38.00000"),
    ];
    mockInfiniteQuery.mockImplementation((endpoint: string) => {
      if (endpoint === "measurements") return queryWith("measurements", measurements);
      return emptyQuery(endpoint);
    });
    renderTab({ person_id: 100 });
    expect(screen.queryByTestId("lab-trend-chart")).not.toBeInTheDocument();
    expect(screen.getAllByText("g/L")).toHaveLength(3);
    // The unproven row keeps a blank unit and its value is still listed.
    expect(screen.getByText("41")).toBeInTheDocument();
  });

  it("spells each row's per-minute unit by its own concept (#3140)", () => {
    // Two feeds can share one source code text; the row, not the group,
    // decides whether its `/min` is beats or breaths.
    const measurements = [
      { measurement_id: 1, person: 100, measurement_source_value: "rate", concept_name: "Heart rate", concept_code: "8867-4", measurement_date: "2024-01-02", value_as_number: 72, stored_unit: "/min", unit_source_value: "/min", range_low: null, range_high: null, measurement_concept: 21, is_erroneous: false, value_as_string: null, measurement_datetime: null },
      { measurement_id: 2, person: 100, measurement_source_value: "rate", concept_name: "Respiratory rate", concept_code: "9279-1", measurement_date: "2024-01-01", value_as_number: 16, stored_unit: "/min", unit_source_value: "/min", range_low: null, range_high: null, measurement_concept: 20, is_erroneous: false, value_as_string: null, measurement_datetime: null },
    ];
    mockInfiniteQuery.mockImplementation((endpoint: string) => {
      if (endpoint === "measurements") return queryWith("measurements", measurements);
      return emptyQuery(endpoint);
    });
    renderTab({ person_id: 100 });
    expect(screen.getByText("bpm")).toBeInTheDocument();
    expect(screen.getByText("/min")).toBeInTheDocument();
  });
});

describe("ClinicalSummaryTab — observations section", () => {
  it("renders observation rows", () => {
    mockInfiniteQuery.mockImplementation((endpoint: string) => {
      if (endpoint === "observations") {
        return queryWith("observations", [
          {
            observation_id: 1,
            person: 100,
            observation_source_value: "Smoking status",
            observation_date: "2024-05-01",
            value_as_number: null,
            value_as_string: "Never smoker",
            value_source_value: null,
            observation_concept: 321,
            is_erroneous: false,
          },
        ]);
      }
      return emptyQuery(endpoint);
    });
    renderTab({ person_id: 100 });
    expect(screen.getByText("Smoking status")).toBeInTheDocument();
    expect(screen.getByText("Never smoker")).toBeInTheDocument();
  });

  it("prints an observation value with the shared number formatter (#2612)", () => {
    mockInfiniteQuery.mockImplementation((endpoint: string) => {
      if (endpoint === "observations") {
        return queryWith("observations", [
          {
            observation_id: 2,
            person: 100,
            observation_source_value: "Some ratio",
            observation_date: "2024-05-01",
            value_as_number: "96.71500",
            value_as_string: null,
            value_source_value: null,
            unit_source_value: "10*3/uL",
            observation_concept: 322,
            is_erroneous: false,
          },
        ]);
      }
      return emptyQuery(endpoint);
    });
    renderTab({ person_id: 100 });
    expect(screen.getByText("96.72")).toBeInTheDocument();
    expect(screen.queryByText("96.71500")).not.toBeInTheDocument();
  });

  it("keeps a qualitative answer when the decimal is blank (#2612)", () => {
    // DRF sends a null Decimal as "": it must not win over value_as_string.
    mockInfiniteQuery.mockImplementation((endpoint: string) => {
      if (endpoint === "observations") {
        return queryWith("observations", [
          {
            observation_id: 4,
            person: 100,
            observation_source_value: "Smoking status",
            observation_date: "2024-05-01",
            value_as_number: "",
            value_as_string: "Never smoker",
            value_source_value: null,
            unit_source_value: null,
            observation_concept: 324,
            is_erroneous: false,
          },
        ]);
      }
      return emptyQuery(endpoint);
    });
    renderTab({ person_id: 100 });
    expect(screen.getByText("Never smoker")).toBeInTheDocument();
    expect(screen.queryByText("0")).not.toBeInTheDocument();
  });

  it("does not round a small nonzero observation to zero (#2612)", () => {
    mockInfiniteQuery.mockImplementation((endpoint: string) => {
      if (endpoint === "observations") {
        return queryWith("observations", [
          {
            observation_id: 3,
            person: 100,
            observation_source_value: "Kappa/Lambda ratio",
            observation_date: "2024-05-01",
            value_as_number: "0.00400",
            value_as_string: null,
            value_source_value: null,
            observation_concept: 323,
            is_erroneous: false,
          },
        ]);
      }
      return emptyQuery(endpoint);
    });
    renderTab({ person_id: 100 });
    expect(screen.getByText("0.004")).toBeInTheDocument();
    expect(screen.queryByText("0")).not.toBeInTheDocument();
  });

  it("shows an observation's verified unit, and nothing when none is proven (#3140)", () => {
    mockInfiniteQuery.mockImplementation((endpoint: string) => {
      if (endpoint === "observations") {
        return queryWith("observations", [
          {
            observation_id: 5,
            person: 100,
            observation_source_value: "respiratory_rate",
            concept_name: "Respiratory rate",
            concept_code: "9279-1",
            observation_date: "2024-05-01",
            value_as_number: 16,
            value_as_string: null,
            value_source_value: null,
            stored_unit: "/min",
            unit_source_value: "/min",
            observation_concept: 325,
            is_erroneous: false,
          },
          {
            observation_id: 6,
            person: 100,
            observation_source_value: "Some ratio",
            observation_date: "2024-05-01",
            value_as_number: 2,
            value_as_string: null,
            value_source_value: "see note",
            stored_unit: null,
            unit_source_value: "10*3/uL",
            observation_concept: 326,
            is_erroneous: false,
          },
        ]);
      }
      return emptyQuery(endpoint);
    });
    renderTab({ person_id: 100 });
    expect(screen.getByText("/min")).toBeInTheDocument();
    // The raw source unit is never a label for a number the read cannot prove.
    expect(screen.queryByText("10*3/uL")).not.toBeInTheDocument();
  });
});

describe("ClinicalSummaryTab — wearables section", () => {
  it("renders wearable data from formData fields", () => {
    setupEmptyQueries();
    renderTab({
      person_id: 100,
      resting_heart_rate_avg_30d: 65,
      median_daily_steps_30d: 8500,
      wearable_last_sync_at: "2024-07-01T00:00:00Z",
    });
    expect(screen.getByText("65 bpm")).toBeInTheDocument();
    expect(screen.getByText("8,500 steps/day")).toBeInTheDocument();
  });

  it("shows empty wearable section when no wearable data", () => {
    // Need at least one domain to have data so global empty state doesn't show
    mockInfiniteQuery.mockImplementation((endpoint: string) => {
      if (endpoint === "conditions") {
        return queryWith("conditions", [
          { condition_occurrence_id: 1, person: 100, condition_source_value: "Test", condition_start_date: "2024-01-01", condition_end_date: null, condition_status_source_value: null, condition_concept: 1, is_erroneous: false },
        ]);
      }
      return emptyQuery(endpoint);
    });
    renderTab({ person_id: 100 });
    expect(screen.getByText(/no wearable data/i)).toBeInTheDocument();
  });
});
