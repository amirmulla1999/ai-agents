import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PrivacyContact } from "../components/PrivacyContact";
import { mockFetch, renderWithProviders } from "./utils";

describe("PrivacyContact", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("publishes the configured address", async () => {
    mockFetch((c) => (c.path === "/privacy/contact" ? { json: { email: "privacy@example.com" } } : undefined));
    renderWithProviders(<PrivacyContact />);
    expect(await screen.findByRole("link", { name: "privacy@example.com" })).toHaveAttribute("href", "mailto:privacy@example.com");
    expect(screen.getByText(/Data Protection Board of India/)).toBeInTheDocument();
  });

  it("points to the site administrator when none is set", async () => {
    mockFetch((c) => (c.path === "/privacy/contact" ? { json: { email: null } } : undefined));
    renderWithProviders(<PrivacyContact />);
    expect(await screen.findByText(/Write to the administrator of this site/)).toBeInTheDocument();
    expect(screen.queryByRole("link")).toBeNull();
  });
});
