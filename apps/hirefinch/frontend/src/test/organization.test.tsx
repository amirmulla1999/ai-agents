import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { MyOrganizations, OrganizationDetail, OrgPermissions } from "../api/organizations";
import { RegisterPage } from "../pages/AuthPages";
import { OrganizationPage } from "../pages/Organization";
import { mockFetch, renderWithProviders } from "./utils";
import { expectAccessible } from "./a11y";

const OWNER: OrgPermissions = { edit: true, edit_domain: true, verify: true, invite: false, invite_admins: true, manage_roles: true };
const NONE: OrgPermissions = { edit: false, edit_domain: false, verify: false, invite: false, invite_admins: false, manage_roles: false };

function org(over: Partial<OrganizationDetail> = {}): OrganizationDetail {
  return {
    id: 7,
    name: "Acme Robotics",
    domain: "acme.example.com",
    website: "https://acme.example.com",
    logo_url: null,
    size: "51-200",
    industry: "Robotics",
    hq_country: "IN",
    verified: false,
    verified_at: null,
    verification_method: null,
    created_at: "2026-12-11T10:00:00Z",
    my_role: "owner",
    my_member_id: 1,
    permissions: OWNER,
    members: [{ id: 1, email: "riya@example.com", full_name: "Riya", role: "owner", status: "active", joined_at: "2026-12-11T10:00:00Z", invited_at: null, is_me: true }],
    ...over,
  };
}

const list = (detail: OrganizationDetail | null, extra: Partial<MyOrganizations> = {}): MyOrganizations => ({
  account_type: "employer",
  organizations: detail ? [detail] : [],
  invitations: [],
  ...extra,
});

describe("Organisation page", () => {
  it("creates an organisation with cleaned-up fields, then shows it", async () => {
    let created: OrganizationDetail | null = null;
    const calls = mockFetch(({ method, path, body }) => {
      if (method === "GET" && path === "/organizations") return { json: list(created) };
      if (method === "POST" && path === "/organizations") {
        const b = body as { name: string; domain: string };
        created = org({ name: b.name, domain: b.domain });
        return { status: 201, json: created };
      }
      if (method === "GET" && path === "/organizations/7") return { json: created };
    });
    const user = userEvent.setup();
    const { container } = renderWithProviders(<OrganizationPage />, { route: "/organization" });

    const create = await screen.findByRole("button", { name: "Create organisation" });
    await expectAccessible(container, { page: false });
    expect(create).toBeDisabled();
    await user.type(screen.getByLabelText("Company name"), "Acme Robotics");
    await user.type(screen.getByLabelText(/^Company domain/), "acme.example.com");
    await user.type(screen.getByLabelText(/Headquarters country/), "in");
    await user.click(create);

    expect(await screen.findByText("Company profile")).toBeInTheDocument();
    expect(screen.getByText("Not verified")).toBeInTheDocument();
    const post = calls.find((c) => c.method === "POST" && c.path === "/organizations");
    expect(post?.body).toEqual({
      name: "Acme Robotics",
      domain: "acme.example.com",
      website: null,
      logo_url: null,
      size: null,
      industry: null,
      hq_country: "IN",
    });
  });

  it("sends the verification email and keeps the team locked until the organisation is verified", async () => {
    const detail = org();
    const calls = mockFetch(({ method, path }) => {
      if (path === "/organizations") return { json: list(detail) };
      if (path === "/organizations/7") return { json: detail };
      if (method === "POST" && path === "/organizations/7/verification") {
        return { status: 202, json: { message: "Check jane@acme.example.com for a link.", sent: false, dev_link: "http://localhost/organization/verify?token=t0k3n" } };
      }
    });
    const user = userEvent.setup();
    renderWithProviders(<OrganizationPage />, { route: "/organization" });

    expect(await screen.findByText("Verify the organisation to invite your team.")).toBeInTheDocument();
    expect(screen.queryByLabelText("Invite by work email")).not.toBeInTheDocument();
    expect(screen.getByLabelText(/^Your work email/)).toHaveAttribute("placeholder", "you@acme.example.com");
    await user.type(screen.getByLabelText(/^Your work email/), "jane@acme.example.com");
    await user.click(screen.getByRole("button", { name: /send verification email/i }));

    expect(await screen.findByText("Check jane@acme.example.com for a link.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "http://localhost/organization/verify?token=t0k3n" })).toBeInTheDocument();
    expect(calls.find((c) => c.path === "/organizations/7/verification")?.body).toEqual({ email: "jane@acme.example.com" });
  });

  it("lets an owner of a verified organisation invite, but shows a recruiter a read-only page", async () => {
    let detail = org({ verified: true, verified_at: "2026-12-11T11:00:00Z", verification_method: "work_email", permissions: { ...OWNER, verify: false, edit_domain: false, invite: true } });
    const calls = mockFetch(({ method, path }) => {
      if (path === "/organizations") return { json: list(detail) };
      if (path === "/organizations/7") return { json: detail };
      if (method === "POST" && path === "/organizations/7/invitations") {
        return { status: 201, json: { message: "Invitation sent.", sent: true } };
      }
    });
    const user = userEvent.setup();
    const view = renderWithProviders(<OrganizationPage />, { route: "/organization" });

    const invite = await screen.findByLabelText("Invite by work email");
    expect(screen.getByLabelText(/^Company domain/)).toBeDisabled(); // a verified domain is fixed
    const role = screen.getByLabelText("Role");
    expect(within(role).getAllByRole("option").map((o) => o.textContent)).toEqual(["Recruiter", "Admin"]);
    await user.type(invite, "rex@acme.example.com");
    await user.click(screen.getByRole("button", { name: "Send invitation" }));
    expect(await screen.findByText("Invitation sent.")).toBeInTheDocument();
    expect(calls.find((c) => c.path === "/organizations/7/invitations")?.body).toEqual({ email: "rex@acme.example.com", role: "recruiter" });
    view.unmount();

    detail = org({
      verified: true,
      my_role: "recruiter",
      my_member_id: 2,
      permissions: NONE,
      members: [
        { id: 1, email: "riya@acme.example.com", full_name: "Riya", role: "owner", status: "active", joined_at: null, invited_at: null, is_me: false },
        { id: 2, email: "rex@acme.example.com", full_name: null, role: "recruiter", status: "active", joined_at: null, invited_at: null, is_me: true },
      ],
    });
    renderWithProviders(<OrganizationPage />, { route: "/organization" });
    expect(await screen.findByText("Only owners and admins can edit the company profile.")).toBeInTheDocument();
    expect(screen.getByLabelText("Company name")).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Save profile" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Invite by work email")).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/Role of/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Remove" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Leave" })).toBeInTheDocument();
  });

  it("accepts an invitation", async () => {
    let joined = false;
    const calls = mockFetch(({ method, path }) => {
      if (path === "/organizations") {
        return {
          json: joined
            ? list(org({ my_role: "recruiter", permissions: NONE }))
            : list(null, { account_type: "seeker", invitations: [{ organization_id: 7, name: "Acme Robotics", domain: "acme.example.com", verified: true, role: "recruiter", invited_at: null }] }),
        };
      }
      if (method === "POST" && path === "/organizations/7/invitations/accept") {
        joined = true;
        return { json: org({ my_role: "recruiter", permissions: NONE }) };
      }
      if (path === "/organizations/7") return { json: org({ my_role: "recruiter", permissions: NONE }) };
    });
    const user = userEvent.setup();
    renderWithProviders(<OrganizationPage />, { route: "/organization" });
    expect(await screen.findByText(/join as recruiter/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Accept" }));
    expect(await screen.findByText("Company profile")).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText(/join as recruiter/)).not.toBeInTheDocument());
    expect(calls.some((c) => c.path === "/organizations/7/invitations/accept" && c.method === "POST")).toBe(true);
  });
});

describe("Register: I'm hiring", () => {
  it("registers an employer account", async () => {
    const calls = mockFetch(({ method, path }) => {
      if (path === "/auth/google/config") return { json: { enabled: false } };
      if (method === "POST" && path === "/auth/register") return { status: 202, json: { message: "Check your email." } };
    });
    const user = userEvent.setup();
    renderWithProviders(<RegisterPage />, { route: "/register" });

    expect(screen.getByRole("radio", { name: /looking for a job/i })).toBeChecked();
    await user.click(screen.getByRole("radio", { name: /i'm hiring/i }));
    await user.type(screen.getByLabelText("Email"), "hiring@acme.example.com");
    await user.type(screen.getByLabelText("Password"), "a long enough password");
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: /create account/i }));

    expect(await screen.findByText(/open Organisation to create your company page/)).toBeInTheDocument();
    expect(calls.find((c) => c.path === "/auth/register")?.body).toMatchObject({ email: "hiring@acme.example.com", account_type: "employer" });
  });
});
