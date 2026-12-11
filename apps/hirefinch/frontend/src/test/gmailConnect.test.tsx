import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ImapForm, type ConnectionActions } from "../components/ConnectionForms";
import { mockFetch, renderWithProviders } from "./utils";

const actions: ConnectionActions = { save: () => undefined, saving: false, saveError: null };
const empty = { kind: "imap", configured: false, config: {}, secrets_set: [] };
const connected = { kind: "imap", configured: true, config: { provider: "gmail_oauth", email: "me@gmail.com" }, secrets_set: ["refresh_token"] };

describe("Connect Gmail for job alerts", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("is offered only when the server has Google sign-in", () => {
    renderWithProviders(<ImapForm view={empty} actions={actions} />);
    expect(screen.queryByRole("button", { name: "Connect Gmail" })).not.toBeInTheDocument();
    expect(screen.getByText("IMAP host")).toBeInTheDocument();
  });

  it("sends the browser to Google's consent screen, and nowhere else", async () => {
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });
    let url = "https://evil.example/phish";
    const calls = mockFetch(({ method, path }) => (method === "POST" && path === "/integrations/gmail/start" ? { json: { url } } : undefined));
    const user = userEvent.setup();
    renderWithProviders(<ImapForm view={empty} actions={actions} gmailAvailable />);

    await user.click(screen.getByRole("button", { name: "Connect Gmail" }));
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(assign).not.toHaveBeenCalled();

    url = "https://accounts.google.com/o/oauth2/v2/auth?scope=gmail.readonly";
    await user.click(screen.getByRole("button", { name: "Connect Gmail" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith(url));
  });

  it("shows the connected mailbox and disconnects it", async () => {
    const calls = mockFetch(({ method, path }) => (method === "POST" && path === "/integrations/gmail/disconnect" ? { json: { disconnected: true } } : undefined));
    const user = userEvent.setup();
    renderWithProviders(<ImapForm view={connected} actions={actions} gmailAvailable />);
    expect(screen.getByText("me@gmail.com")).toBeInTheDocument();
    expect(screen.queryByText("IMAP host")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Disconnect" }));
    await waitFor(() => expect(calls.some((c) => c.path === "/integrations/gmail/disconnect")).toBe(true));
  });
});
