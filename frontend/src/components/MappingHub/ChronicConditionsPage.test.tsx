import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import ChronicConditionsPage from "./ChronicConditionsPage";

vi.mock("@/hooks/useAuth", () => ({ useAuth: () => ({ currentUser: { id: 2, is_staff: false } }) }));

const mockHub = vi.hoisted(() => ({
  fetchChronicConditions: vi.fn(),
  fetchChronicConditionFrequency: vi.fn(),
  fetchChronicConditionOverrides: vi.fn(),
  createChronicConditionOverride: vi.fn(),
  updateChronicConditionOverride: vi.fn(),
  deleteChronicConditionOverride: vi.fn(),
}));
vi.mock("@/api/mappingHub", () => mockHub);

function renderPage(url = "/chronic-conditions") {
  return render(<MemoryRouter initialEntries={[url]}><ChronicConditionsPage /></MemoryRouter>);
}

describe("ChronicConditionsPage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockHub.fetchChronicConditions.mockResolvedValue({
      count: 2, page: 1, page_size: 50, release: "v2027.1",
      results: [
        { code: "E03.9", description: "Hypothyroidism", indicator: 1, chronic: true, decided_by: "ahrq" },
        { code: "M85.80", description: "Bone density disorder", indicator: 0, chronic: true, decided_by: "override" },
      ],
    });
    mockHub.fetchChronicConditionFrequency.mockResolvedValue({
      count: 1, page: 1, page_size: 50, uncoded_patients: 3,
      results: [{ code: "E03.9", description: "Hypothyroidism", indicator: 1, chronic: true, decided_by: "ahrq", patients: 1200 }],
    });
    mockHub.fetchChronicConditionOverrides.mockResolvedValue([
      { id: 1, code: "M85.8", is_chronic: true, label: "Osteopenia", notes: "" },
    ]);
  });

  it("opens on the AHRQ list and marks what an override decided", async () => {
    renderPage();
    expect(await screen.findByText("Hypothyroidism")).toBeInTheDocument();
    expect(screen.getByText("Override")).toBeInTheDocument();
    expect(screen.getByText(/v2027\.1/)).toBeInTheDocument();
  });

  it("searches and filters by indicator", async () => {
    renderPage();
    await screen.findByText("Hypothyroidism");
    fireEvent.change(screen.getByLabelText("AHRQ indicator"), { target: { value: "1" } });
    await waitFor(() => expect(mockHub.fetchChronicConditions).toHaveBeenLastCalledWith(expect.objectContaining({ indicator: "1", page: 1 })));
    fireEvent.change(screen.getByLabelText("Search codes and names"), { target: { value: "thyroid" } });
    fireEvent.keyDown(screen.getByLabelText("Search codes and names"), { key: "Enter" });
    await waitFor(() => expect(mockHub.fetchChronicConditions).toHaveBeenLastCalledWith(expect.objectContaining({ search: "thyroid" })));
  });

  it("shows the overrides on their own tab", async () => {
    renderPage();
    await screen.findByText("Hypothyroidism");
    fireEvent.click(screen.getByRole("tab", { name: "Overrides" }));
    expect(await screen.findByText("Osteopenia")).toBeInTheDocument();
  });

  it("shows how many patients carry each code", async () => {
    renderPage("/chronic-conditions?tab=frequency");
    expect(await screen.findByText("1,200")).toBeInTheDocument();
    expect(screen.getByText(/3 patient conditions carry no ICD-10-CM code/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("PHR treats as"), { target: { value: "true" } });
    await waitFor(() => expect(mockHub.fetchChronicConditionFrequency).toHaveBeenLastCalledWith(expect.objectContaining({ chronic: "true" })));
  });
});
