/**
 * Saving the ECOG score sets its assessment date on the server (#2988). The
 * editor sends only the score, so it must read the record again to show the
 * date the server gave it.
 */
import { MemoryRouter } from "react-router-dom";
import { render, screen, fireEvent, waitFor, act } from "@testing-library/react";
import { vi, describe, it, expect, beforeEach, afterEach } from "vitest";
import PatientDetail from "./PatientDetail";
import { __resetWritableFieldsCache } from "@/hooks/useWritableFields";

vi.mock("@/api/axios", () => ({
  default: { get: vi.fn(), patch: vi.fn(), post: vi.fn() },
}));

vi.mock("react-router-dom", async importOriginal => ({
  ...await importOriginal<typeof import("react-router-dom")>(),
  useParams: () => ({ personId: "3542" }),
  useNavigate: () => vi.fn(),
}));

vi.mock("@/hooks/useVocabulary", () => ({
  useVocabulary: () => ({ options: [], source: null, loading: false }),
}));

import api from "@/api/axios";

const BEFORE = {
  id: 1, person_id: 3542, patient_name: "Alishia Tawny Howell",
  ecog_performance_status: 3, ecog_assessment_date: "2026-01-01",
};
const AFTER = { ...BEFORE, ecog_performance_status: 1, ecog_assessment_date: "2026-11-30" };

const DESCRIPTORS = {
  ecog_performance_status: {
    kind: "direct", writable: true, target: "patient_record", value_kind: "number",
  },
  // #3013: the day follows the score's fact, so the editor shows it read-only.
  ecog_assessment_date: {
    kind: "computed", writable: false, inputs: ["ecog_performance_status"],
    reason: "Date of the ECOG result. Set it with the Result date when you save the score.",
  },
};

let record = BEFORE;

beforeEach(() => {
  vi.clearAllMocks();
  __resetWritableFieldsCache();
  record = BEFORE;
  (api.get as ReturnType<typeof vi.fn>).mockImplementation((url: string) => {
    if (url.includes("writable-fields")) return Promise.resolve({ data: DESCRIPTORS });
    if (/\/v1\/patient-records\/\d+\//.test(url)) {
      return Promise.resolve({
        data: { patient_info: record, user: null, patient_name: record.patient_name },
      });
    }
    return Promise.resolve({ data: [] });
  });
  (api.patch as ReturnType<typeof vi.fn>).mockImplementation(() => {
    // There is no follow-up GET on this save, and the GET above keeps returning
    // the pre-save record: the editor must take the date from the PATCH response.
    return Promise.resolve({ data: AFTER });
  });
});

afterEach(() => {
  vi.useRealTimers();
});

function ecogTrigger(): HTMLElement {
  const label = screen.getByText("ECOG Performance Status");
  let node: HTMLElement | null = label;
  while (node && !node.querySelector('[role="combobox"]')) node = node.parentElement;
  return node!.querySelector('[role="combobox"]') as HTMLElement;
}

describe("PatientDetail - ECOG score save", () => {
  it("shows the assessment date the server set", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    render(<MemoryRouter><PatientDetail /></MemoryRouter>);
    await waitFor(() => expect(screen.getByDisplayValue("2026-01-01")).toBeInTheDocument());

    const trigger = ecogTrigger();
    fireEvent.pointerDown(trigger, { button: 0, ctrlKey: false, pointerType: "mouse" });
    fireEvent.click(trigger);
    await waitFor(() => expect(screen.getByRole("listbox")).toBeInTheDocument());
    fireEvent.click(screen.getByRole("option", { name: "1" }));
    await act(async () => {
      vi.advanceTimersByTime(2100);
    });

    await waitFor(() => expect(api.patch).toHaveBeenCalled());
    const [, body] = (api.patch as ReturnType<typeof vi.fn>).mock.calls.at(-1)!;
    expect(body).toEqual({ ecog_performance_status: "1" });
    await waitFor(() => expect(screen.getByDisplayValue("2026-11-30")).toBeInTheDocument());
  });
});
