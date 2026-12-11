import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { Integrations } from "../api/types";
import { IntegrationsPage } from "../pages/Integrations";
import { mockFetch, renderWithProviders } from "./utils";
import { expectAccessible } from "./a11y";

const view = (kind: string, secrets: string[] = []) => ({ kind, configured: secrets.length > 0, config: {}, secrets_set: secrets });

const DATA: Integrations = {
  integrations: { email: view("email"), llm: view("llm"), jooble: view("jooble", ["api_key"]) },
  sources: [],
  notification_email_set: true,
  unsupported: [],
};

describe("IntegrationsPage", () => {
  it("never pre-fills a saved secret and sends a blank one as empty", async () => {
    const calls = mockFetch(({ method, path }) => {
      if (method === "GET" && path === "/integrations") return { json: DATA };
      if (method === "PUT" && path === "/integrations/jooble") return { json: view("jooble", ["api_key"]) };
    });
    const user = userEvent.setup();
    const { container } = renderWithProviders(<IntegrationsPage />);

    const heading = await screen.findByRole("heading", { name: /jooble job search/i });
    await user.click(within(heading).getByRole("button")); // sections start closed
    await expectAccessible(container, { page: false });
    const card = heading.closest("section")!;
    const secret = within(card).getByLabelText("API key") as HTMLInputElement;
    expect(secret.value).toBe("");
    expect(secret.type).toBe("password");
    expect(secret).toHaveAttribute("placeholder", expect.stringMatching(/saved/));

    await user.click(within(card).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calls.some((c) => c.method === "PUT")).toBe(true));
    const put = calls.find((c) => c.method === "PUT")!;
    expect(put.path).toBe("/integrations/jooble");
    expect(put.body).toEqual({ config: {}, secrets: { api_key: "" } });
  });

  it("finds a company's job board and follows it", async () => {
    const calls = mockFetch(({ method, path }) => {
      if (method === "GET" && path === "/integrations") return { json: DATA };
      if (method === "GET" && path.startsWith("/sources/find-company?q=Acme")) {
        return { json: { results: [{ kind: "greenhouse", token: "acme", company: "Acme", jobs: 12, india_jobs: 4, added: false }] } };
      }
      if (method === "POST" && path === "/sources/greenhouse/boards") return { json: [] };
    });
    const user = userEvent.setup();
    renderWithProviders(<IntegrationsPage />);

    await user.type(await screen.findByLabelText("Company name or careers link"), "Acme");
    await user.click(screen.getByRole("button", { name: /find/i }));
    expect(await screen.findByText(/Greenhouse · 12 open jobs · 4 in India/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByText("following")).toBeInTheDocument();
    expect(calls.find((c) => c.method === "POST")!.body).toEqual({ token: "acme", company: "Acme" });
  });
  it("explains what the company's website showed when no board is found, and follows a career page", async () => {
    const calls = mockFetch(({ method, path }) => {
      if (method === "GET" && path === "/integrations") return { json: DATA };
      if (method === "GET" && path.startsWith("/sources/find-company?q=Jp")) {
        return {
          json: {
            results: [],
            site: "https://jpmorgan.com",
            hints: [{ type: "unsupported", system: "Oracle Cloud HCM", url: "https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001" }],
          },
        };
      }
      if (method === "GET" && path.startsWith("/sources/find-company?q=Globex")) {
        return { json: { results: [], site: "https://globex.in", hints: [{ type: "career_page", url: "https://globex.in/careers", jobs: 3, added: false }] } };
      }
      if (method === "POST" && path === "/sources/career_page/pages") return { json: [] };
    });
    const user = userEvent.setup();
    renderWithProviders(<IntegrationsPage />);

    const box = await screen.findByLabelText("Company name or careers link");
    await user.type(box, "Jp morgan");
    await user.click(screen.getByRole("button", { name: /find/i }));
    expect(await screen.findByText("Oracle Cloud HCM")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "careers site" })).toHaveAttribute("href", "https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001");
    expect(screen.queryByText(/No job board found for/)).not.toBeInTheDocument();

    await user.clear(box);
    await user.type(box, "Globex");
    await user.click(screen.getByRole("button", { name: /find/i }));
    expect(await screen.findByText(/3 jobs published on the page itself/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByText("following")).toBeInTheDocument();
    expect(calls.find((c) => c.method === "POST")!.body).toEqual({ url: "https://globex.in/careers" });
  });
});
