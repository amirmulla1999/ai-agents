import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AIUsage } from "../components/AIUsage";
import { mockFetch, renderWithProviders } from "./utils";

const RESETS = "2026-12-12T00:00:00+00:00";

describe("AIUsage", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("shows today's requests against the limit", async () => {
    mockFetch((c) => (c.path === "/ai-usage" ? { json: { used: 12, limit: 300, resets_at: RESETS } } : undefined));
    renderWithProviders(<AIUsage />);
    expect(await screen.findByText(/12 of 300 AI requests used today/)).toBeInTheDocument();
    expect(screen.getByRole("progressbar", { name: "AI requests used today" })).toHaveAttribute("aria-valuenow", "12");
  });

  it("says what still works once the limit is reached", async () => {
    mockFetch((c) => (c.path === "/ai-usage" ? { json: { used: 5, limit: 5, resets_at: RESETS } } : undefined));
    renderWithProviders(<AIUsage />);
    expect(await screen.findByText(/work without AI until it resets/)).toBeInTheDocument();
  });

  it("has no bar when there is no limit", async () => {
    mockFetch((c) => (c.path === "/ai-usage" ? { json: { used: 3, limit: 0, resets_at: RESETS } } : undefined));
    renderWithProviders(<AIUsage />);
    expect(await screen.findByText(/There is no daily limit/)).toBeInTheDocument();
    expect(screen.queryByRole("progressbar")).toBeNull();
  });
});
