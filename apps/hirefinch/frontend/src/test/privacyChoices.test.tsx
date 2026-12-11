import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ConsentPrompt, PrivacyChoices, type Consents } from "../components/PrivacyChoices";
import { mockFetch, renderWithProviders } from "./utils";

const purpose = (key: string, title: string, granted: boolean | null, required = false) => ({
  purpose: key, title, text: `${title} text`, without: `${title} without`, required, granted,
  decided_at: granted === null ? null : "2026-12-12T00:00:00Z", notice_version: granted === null ? null : "2026-12-12",
});
const state = (ai: boolean | null, selfId: boolean | null): Consents => ({
  notice_version: "2026-12-12",
  purposes: [purpose("service", "Using HireFinch", true, true), purpose("ai", "AI help", ai), purpose("self_id", "Equal-opportunity answers", selfId)],
});

describe("privacy choices", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("lists every purpose and turns one off as easily as on", async () => {
    let current = state(true, null);
    const calls = mockFetch((c) => {
      if (c.path === "/account/consents") return { json: current };
      if (c.method === "PUT" && c.path === "/account/consents/ai") {
        current = state((c.body as { granted: boolean }).granted, null);
        return { json: current };
      }
    });
    renderWithProviders(<PrivacyChoices />);
    expect(await screen.findByText("Needed for the service")).toBeInTheDocument();
    expect(screen.getByText("Not answered")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Turn off" }));
    await waitFor(() => expect(calls.some((c) => c.method === "PUT" && JSON.stringify(c.body) === JSON.stringify({ granted: false, source: "settings" }))).toBe(true));
    expect(await screen.findAllByRole("button", { name: "Allow" })).toHaveLength(2);
  });

  it("asks once for what has not been answered, and records the answer as from the prompt", async () => {
    let current = state(null, true);
    const calls = mockFetch((c) => {
      if (c.path === "/account/consents") return { json: current };
      if (c.method === "PUT") {
        current = state((c.body as { granted: boolean }).granted, true);
        return { json: current };
      }
    });
    renderWithProviders(<ConsentPrompt />);
    expect(await screen.findByRole("heading", { name: /Your privacy choices/ })).toBeInTheDocument();
    expect(screen.queryByText("Equal-opportunity answers")).toBeNull(); // already answered
    fireEvent.click(screen.getByRole("button", { name: "Don't allow" }));
    await waitFor(() => expect(screen.queryByRole("heading", { name: /Your privacy choices/ })).toBeNull());
    expect(calls.find((c) => c.method === "PUT")?.body).toEqual({ granted: false, source: "prompt" });
  });
});
