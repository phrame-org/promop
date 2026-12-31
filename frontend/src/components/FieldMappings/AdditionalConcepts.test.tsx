import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { vi, describe, it, expect, beforeEach } from "vitest";
import AdditionalConcepts from "./AdditionalConcepts";

const mockGet = vi.fn();
const mockPost = vi.fn();
const mockPatch = vi.fn();
const mockDelete = vi.fn();

vi.mock("@/api/axios", () => ({
  default: {
    get: (...a: unknown[]) => mockGet(...a),
    post: (...a: unknown[]) => mockPost(...a),
    patch: (...a: unknown[]) => mockPatch(...a),
    delete: (...a: unknown[]) => mockDelete(...a),
  },
}));

const extra = (over = {}) => ({
  id: 7, concept_id: 11, concept_name: "Other concept", vocabulary_id: "SNOMED",
  concept_code: "123", status: "proposed", ...over,
});

describe("AdditionalConcepts", () => {
  beforeEach(() => { vi.clearAllMocks(); });

  it("lists the further concepts of the mapping", async () => {
    mockGet.mockResolvedValueOnce({ data: [extra()] });
    render(<AdditionalConcepts mappingId={5} canApprove />);
    expect(await screen.findByText(/Other concept/)).toBeInTheDocument();
    expect(mockGet).toHaveBeenCalledWith("/v1/field-mappings/5/additional-concepts/");
  });

  it("says none when there are none", async () => {
    mockGet.mockResolvedValueOnce({ data: [] });
    render(<AdditionalConcepts mappingId={5} canApprove />);
    expect(await screen.findByText("None.")).toBeInTheDocument();
  });

  it("an approver adds a searched concept as approved", async () => {
    mockGet.mockResolvedValueOnce({ data: [] }); // list
    mockGet.mockResolvedValueOnce({ data: { results: [{ concept_id: 11, concept_name: "Hit", concept_code: "9", vocabulary_id: "LOINC" }] } });
    mockPost.mockResolvedValueOnce({ data: extra({ status: "approved" }) });
    mockGet.mockResolvedValueOnce({ data: [extra({ status: "approved" })] });
    render(<AdditionalConcepts mappingId={5} canApprove />);
    fireEvent.change(screen.getByLabelText("Search for an additional concept"), { target: { value: "hemo" } });
    fireEvent.click(await screen.findByText(/Hit/));
    await waitFor(() => expect(mockPost).toHaveBeenCalledWith(
      "/v1/field-mappings/5/additional-concepts/", { concept_id: 11, status: "approved" }));
  });

  it("a curator who cannot approve adds a proposal and sees no Approve", async () => {
    mockGet.mockResolvedValueOnce({ data: [extra()] });
    mockGet.mockResolvedValueOnce({ data: { results: [{ concept_id: 12, concept_name: "Hit", concept_code: "9", vocabulary_id: "LOINC" }] } });
    mockPost.mockResolvedValueOnce({ data: extra() });
    mockGet.mockResolvedValueOnce({ data: [extra()] });
    render(<AdditionalConcepts mappingId={5} canApprove={false} />);
    await screen.findByText(/Other concept/);
    expect(screen.queryByText("Approve")).toBeNull();
    fireEvent.change(screen.getByLabelText("Search for an additional concept"), { target: { value: "hemo" } });
    fireEvent.click(await screen.findByText(/Hit/));
    await waitFor(() => expect(mockPost).toHaveBeenCalledWith(
      "/v1/field-mappings/5/additional-concepts/", { concept_id: 12 }));
  });

  it("approves, removes and shows a refusal", async () => {
    mockGet.mockResolvedValue({ data: [extra()] });
    mockPatch.mockResolvedValueOnce({ data: extra({ status: "approved" }) });
    mockDelete.mockRejectedValueOnce({ response: { data: { detail: "Nope." } } });
    render(<AdditionalConcepts mappingId={5} canApprove />);
    fireEvent.click(await screen.findByText("Approve"));
    await waitFor(() => expect(mockPatch).toHaveBeenCalledWith(
      "/v1/field-mappings/5/additional-concepts/7/", { status: "approved" }));
    fireEvent.click(await screen.findByLabelText("Remove Other concept"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Nope.");
  });
});
