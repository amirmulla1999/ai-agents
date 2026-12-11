// Every page through axe-core, with small realistic API answers. A new page belongs in PAGES.
import { screen } from "@testing-library/react";
import type { ReactElement } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { User } from "../api/types";
import { AuthContext } from "../auth";
import { Layout } from "../components/Layout";
import { AccountPage } from "../pages/Account";
import { AuditPage } from "../pages/Audit";
import { DashboardPage } from "../pages/Dashboard";
import { JobsPage } from "../pages/Jobs";
import { ForgotPasswordPage, LoginPage, PrivacyPage, RegisterPage, ResetPasswordPage } from "../pages/AuthPages";
import { AutomationPage } from "../pages/Automation";
import { OutreachPage } from "../pages/Outreach";
import { ProfilePage } from "../pages/Profile";
import { QueuePage } from "../pages/Queue";
import { ResumeStudioPage } from "../pages/ResumeStudio";
import { TrackerPage } from "../pages/Tracker";
import { expectAccessible } from "./a11y";
// The backend's own defaults (Profile(), starter_preferences(), AutomationPolicy()), so forms render as for a new account.
import defaults from "./fixtures/defaults.json";
import { mockFetch, renderWithProviders } from "./utils";

const me: User = {
  id: 1, email: "riya@example.com", full_name: "Riya Sharma", role: "user", status: "active", email_verified: true,
  created_at: "2026-01-01T00:00:00Z", last_login_at: null, account_type: "seeker",
};

const API: Record<string, unknown> = {
  "/auth/google/config": { enabled: false },
  "/privacy/contact": { email: "privacy@example.com" },
  "/account/consents": {
    notice_version: "2026-12-12",
    purposes: [
      { purpose: "service", title: "Using HireFinch", text: "t", without: "w", required: true, granted: true, decided_at: null, notice_version: null },
      { purpose: "ai", title: "AI help", text: "t", without: "w", required: false, granted: null, decided_at: null, notice_version: null },
    ],
  },
  "/ai-usage": { used: 12, limit: 200, resets_at: "2026-12-13T00:00:00Z" },
  "/account/extension-tokens": [],
  "/applications": [],
  "/applications/queue": { applications: [], approvals: [], resume_ready_jobs: [] },
  "/outreach": { contacts: [], drafts: [] },
  "/resumes/versions": [],
  "/follow-ups": [],
  "/profile": { profile: defaults.profile, preferences: defaults.preferences, candidate: null },
  "/resumes/masters": [],
  "/resumes/candidates": { search_paths: [], files: [] },
  "/automation": {
    policy: defaults.policy, paused: false, emergency_stop: false, stop_reason: null, confirmation_phrase: "I understand",
    limits: { max_resumes: 5, max_boards_per_source: 50, max_career_pages: 20, min_discovery_minutes: 30, daily_outreach_cap: 20, daily_application_cap: 20 },
  },
  "/notifications": [],
  "/audit": { total: 1, items: [{ id: 1, at: "2026-12-12T08:00:00Z", actor: "user", action: "consent.granted", level: "info",
    entity_type: null, entity_id: null, message: "AI help: consent given", details: {} }] },
  "/saved-searches": [],
  "/sources": [],
  "/jobs/regions": { regions: [] },
  "/jobs": { total: 0, items: [] },
  "/dashboard": {
    metrics: { discovered_today: 3, high_match: 1, awaiting_resume_review: 0, applications_submitted: 2, recruiters_contacted: 0,
      pending_approvals: 0, interviews: 1, needs_attention: 0, failed_applications: 0, dead_notifications: 0 },
    funnel: { discovered: 10, applied: 2, interview: 1 }, trend: [{ date: "2026-12-11", discovered: 3, applied: 1 }], summary: {},
    recent_activity: [], warnings: [{ level: "info", message: "Upload a resume to get matches." }], mode: "supervised", paused: false,
    emergency_stop: false,
  },
};

function serve() {
  mockFetch(({ method, path }) => {
    if (method !== "GET") return undefined;
    const key = Object.keys(API).find((k) => path === k || path.startsWith(`${k}?`));
    return key ? { json: API[key] } : undefined;
  });
}

// Signed-in pages render inside the app shell, as in the app; sign-in pages stand alone.
const inApp = (page: ReactElement) => (
  <AuthContext.Provider value={me}>
    <Layout user={me}>{page}</Layout>
  </AuthContext.Provider>
);

// [name, page, route, text that shows once its data has loaded]
const PAGES: [string, () => ReactElement, string?, RegExp?][] = [
  ["sign in", () => <LoginPage onSignedIn={() => undefined} />, "/login"],
  ["sign up", () => <RegisterPage />, "/register"],
  ["forgot password", () => <ForgotPasswordPage />, "/forgot-password"],
  ["reset password", () => <ResetPasswordPage />, "/reset-password#token=abc"],
  ["privacy notice", () => <PrivacyPage />, "/privacy"],
  ["account", () => inApp(<AccountPage />)],
  ["dashboard", () => inApp(<DashboardPage />), "/", /Upload a resume to get matches/],
  ["jobs", () => inApp(<JobsPage />), "/jobs"],
  ["profile", () => inApp(<ProfilePage />), "/", /Self-identification/],
  ["automation", () => inApp(<AutomationPage />), "/", /Recruiter emails per day/],
  ["tracker", () => inApp(<TrackerPage />)],
  ["approvals queue", () => inApp(<QueuePage />)],
  ["outreach", () => inApp(<OutreachPage />)],
  ["resume studio", () => inApp(<ResumeStudioPage />)],
  ["activity log", () => inApp(<AuditPage />), "/", /AI help: consent given/],
];

describe("accessibility", () => {
  afterEach(() => vi.unstubAllGlobals());

  it.each(PAGES)("%s has no axe violations", async (_name, page, route, ready) => {
    serve();
    const { container } = renderWithProviders(page(), { route: route ?? "/" });
    await screen.findAllByRole("heading");
    if (ready) expect((await screen.findAllByText(ready)).length).toBeGreaterThan(0);
    await new Promise((r) => setTimeout(r, 50)); // let the remaining queries settle
    expect(screen.queryByText(/no mock for/)).toBeNull(); // the page got its data, not an error
    await expectAccessible(container);
  });
});
