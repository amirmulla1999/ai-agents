import { screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { JobSummary, Preferences } from "../api/types";
import { JobsPage } from "../pages/Jobs";
import { PreferencesForm } from "../pages/Profile";
import { formatSalary, lpaInPreferredCurrency, preferredCurrency } from "../salary";
import { mockFetch, renderWithProviders } from "./utils";

afterEach(() => vi.unstubAllGlobals());

function job(id: number, pay: Partial<JobSummary>): JobSummary {
  return {
    id, title: `Engineer ${id}`, company: "Acme", location: "Remote", work_mode: "remote", source: "mock",
    url: `https://jobs.example.com/${id}`, status: "discovered", status_reason: null, liveness: "active",
    posted_at: "2026-12-01", discovered_at: "2026-12-01T10:00:00Z", salary_text: null, salary_min_lpa: null,
    salary_max_lpa: null, salary_min: null, salary_max: null, salary_currency: null, salary_period: null,
    experience_min: null, experience_max: null, apply_method: "manual", duplicate_of_id: null, flags: {},
    score: 80, band: "good", confidence: "high", ...pay,
  } as JobSummary;
}

describe("pay as written", () => {
  it("formats each currency and period the way people write it", () => {
    const pay = (salary_min: number | null, salary_max: number | null, salary_currency: string, salary_period: JobSummary["salary_period"]) =>
      formatSalary({ salary_text: "ignored", salary_min, salary_max, salary_currency, salary_period });
    expect(pay(120000, 150000, "USD", "year")).toBe("$120k–150k a year");
    expect(pay(3000000, 4000000, "INR", "year")).toBe("₹30–40 LPA");
    expect(pay(null, 4000000, "INR", "year")).toBe("up to ₹40 LPA");
    expect(pay(450, 550, "GBP", "day")).toBe("£450–550 a day");
    expect(pay(25, 25, "GBP", "hour")).toBe("£25 an hour");
    expect(pay(4000, 5000, "EUR", "month")).toBe("€4,000–5,000 a month");
    expect(pay(90000, 110000, "CAD", "year")).toBe("CAD 90k–110k a year");
    // Jobs saved before the currency was kept show their stored text.
    expect(formatSalary({ salary_text: "₹ 25 - 35 LPA" })).toBe("₹ 25 - 35 LPA");
    expect(formatSalary({ salary_text: null })).toBeNull();
  });

  it("shows the jobs list with each salary in its own currency", async () => {
    mockFetch((call) => {
      if (call.path.startsWith("/jobs?"))
        return {
          json: {
            total: 3,
            items: [
              job(1, { salary_text: "$120,000 - $150,000", salary_min: 120000, salary_max: 150000, salary_currency: "USD", salary_period: "year", salary_max_lpa: 126 }),
              job(2, { salary_text: "CTC 30-40 LPA", salary_min: 3000000, salary_max: 4000000, salary_currency: "INR", salary_period: "year", salary_max_lpa: 40 }),
              job(3, { salary_text: "£450 - £550 per day", salary_min: 450, salary_max: 550, salary_currency: "GBP", salary_period: "day" }),
            ],
          },
        };
      if (call.path === "/sources" || call.path === "/saved-searches") return { json: [] };
      return undefined;
    });
    renderWithProviders(<JobsPage />, { route: "/jobs" });
    expect((await screen.findAllByText("$120k–150k a year")).length).toBeGreaterThan(0);
    expect(screen.getAllByText("₹30–40 LPA").length).toBeGreaterThan(0);
    expect(screen.getAllByText("£450–550 a day").length).toBeGreaterThan(0);
    expect(screen.queryByText("$120,000 - $150,000")).not.toBeInTheDocument();
  });
});

describe("minimum pay in your currency", () => {
  it("uses your country's currency when it has a rate, else your only rate", () => {
    expect(preferredCurrency("United States", { USD: 84, EUR: 91 })).toBe("USD");
    expect(preferredCurrency("United States", { EUR: 91 })).toBe("EUR");
    expect(preferredCurrency(null, { USD: 84, EUR: 91 })).toBeNull();
    expect(preferredCurrency("India", {})).toBeNull();
    expect(lpaInPreferredCurrency(30, "United Kingdom", { GBP: 106 })).toBe("About £28.3k a year (GBP = ₹106)");
    expect(lpaInPreferredCurrency(null, "United Kingdom", { GBP: 106 })).toBeNull();
  });

  it("keeps the minimum in LPA and shows it in dollars beside the field", () => {
    const prefs: Preferences = {
      target_roles: ["Engineer"], min_compensation_lpa: 30, target_compensation_lpa: [30, 40], fx_rates_to_inr: { USD: 84 },
      preferred_locations: [], work_modes: ["remote"], onsite_only_in_preferred_locations: false, target_companies: [],
      excluded_companies: [], excluded_keywords: [], max_experience_gap_years: 2, max_posting_age_days: 7, include_undated: false,
      weights: { technical: 40, experience: 20, role: 15, domain: 5, location: 10, compensation: 10 },
      thresholds: { high: 80, good: 65, review: 50 },
    };
    renderWithProviders(<PreferencesForm initial={prefs} country="United States" />);
    expect(screen.getByText("Minimum compensation (LPA)")).toBeInTheDocument();
    expect(screen.getByText("About $35.7k a year (USD = ₹84)")).toBeInTheDocument();
  });
});
