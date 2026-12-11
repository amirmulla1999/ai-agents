import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { FollowUps } from "../components/FollowUps";
import { OfferCard } from "../components/OfferCard";
import { SavedSearches, currentFilters } from "../components/SavedSearches";
import { mockFetch, renderWithProviders } from "./utils";

afterEach(() => vi.unstubAllGlobals());

describe("SavedSearches", () => {
  const values = { q: "java", location: "Pune", sort: "recent", page: "2", min_score: "" };

  it("keeps the filters, not the sort order or page", () => {
    expect(currentFilters(values)).toEqual({ q: "java", location: "Pune" });
  });

  it("saves the filters on screen under a name", async () => {
    const calls = mockFetch((c) =>
      c.path === "/saved-searches" && c.method === "GET" ? { json: [] } : c.method === "POST" ? { status: 201, json: { id: 1 } } : undefined,
    );
    renderWithProviders(<SavedSearches values={values} onApply={() => {}} />);
    fireEvent.click(await screen.findByRole("button", { name: /Save this search/ }));
    fireEvent.change(screen.getByLabelText("Name for this search"), { target: { value: "Pune Java" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST")).toBe(true));
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({ name: "Pune Java", filters: { q: "java", location: "Pune" }, notify: true });
  });

  it("applies a saved search and turns its emails off", async () => {
    const saved = [{ id: 4, name: "Remote Go", filters: { q: "go", min_score: 70, include_remote: true }, notify: true, notified_on: null }];
    const calls = mockFetch((c) => (c.path === "/saved-searches" ? { json: saved } : c.method === "PATCH" ? { json: saved[0] } : undefined));
    const onApply = vi.fn();
    renderWithProviders(<SavedSearches values={{ q: "" }} onApply={onApply} />);
    fireEvent.click(await screen.findByRole("button", { name: "Remote Go" }));
    expect(onApply).toHaveBeenCalledWith({ q: "go", min_score: "70", include_remote: "true" });
    fireEvent.click(screen.getByRole("button", { name: "Stop emailing new jobs for Remote Go" }));
    await waitFor(() => expect(calls.find((c) => c.method === "PATCH")?.body).toEqual({ notify: false }));
    expect(screen.queryByRole("button", { name: /Save this search/ })).toBeNull(); // no filters to save
  });
});

describe("FollowUps", () => {
  it("lists unanswered applications and snoozes one", async () => {
    const calls = mockFetch((c) =>
      c.path === "/follow-ups"
        ? { json: [{ id: 9, job_id: 31, title: "Backend Engineer", company: "Acme", due_at: "2026-12-10T00:00:00Z" }] }
        : c.path.startsWith("/follow-ups/9/")
          ? { json: {} }
          : undefined,
    );
    renderWithProviders(<FollowUps />);
    expect(await screen.findByRole("link", { name: "Backend Engineer" })).toHaveAttribute("href", "/jobs/31");
    fireEvent.click(screen.getByRole("button", { name: "Remind me in 3 days" }));
    await waitFor(() => expect(calls.find((c) => c.path === "/follow-ups/9/snooze")?.body).toEqual({ days: 3 }));
  });

  it("shows nothing when nothing is due", async () => {
    const calls = mockFetch((c) => (c.path === "/follow-ups" ? { json: [] } : undefined));
    const { container } = renderWithProviders(<FollowUps />);
    await waitFor(() => expect(calls.length).toBe(1));
    expect(container).toBeEmptyDOMElement();
  });
});

describe("OfferCard", () => {
  it("records an offer for a job you applied to", async () => {
    const calls = mockFetch((c) =>
      c.path === "/jobs/7/offer" ? { json: c.method === "PUT" ? { offer: c.body, status: "offer" } : { offer: null, status: "applied" } } : undefined,
    );
    renderWithProviders(<OfferCard jobId={7} status="applied" />);
    fireEvent.click(await screen.findByRole("button", { name: "Record an offer" }));
    fireEvent.change(screen.getByLabelText("Pay"), { target: { value: "3200000" } });
    fireEvent.change(screen.getByLabelText(/Answer by/), { target: { value: "2026-12-20" } });
    fireEvent.click(screen.getByRole("button", { name: "Save offer" }));
    await waitFor(() =>
      expect(calls.find((c) => c.method === "PUT")?.body).toEqual({ pay: 3200000, currency: "INR", period: "year", deadline: "2026-12-20", notes: null }),
    );
  });

  it("is hidden before you apply", () => {
    mockFetch(() => ({ json: { offer: null, status: "match_evaluated" } }));
    const { container } = renderWithProviders(<OfferCard jobId={7} status="match_evaluated" />);
    expect(container).toBeEmptyDOMElement();
  });
});
