import { fireEvent, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import initScript from "../../public/theme-init.js?raw";
import type { User } from "../api/types";
import { AuthContext } from "../auth";
import { Layout } from "../components/Layout";
import { AccountPage } from "../pages/Account";
import {
  ACCENTS,
  DEFAULT_THEME,
  THEME_KEY,
  applyTheme,
  getThemePrefs,
  parseThemePrefs,
  readThemePrefs,
  setThemePrefs,
  startTheme,
  type ThemePrefs,
} from "../theme";
import { mockFetch, renderWithProviders } from "./utils";

const root = document.documentElement;

/** Stand-in for window.matchMedia (jsdom has none); `flip` changes the OS setting and notifies. */
function fakeSystemDark(initial: boolean) {
  let matches = initial;
  const listeners = new Set<() => void>();
  Object.defineProperty(window, "matchMedia", {
    configurable: true,
    writable: true,
    value: () => ({
      get matches() {
        return matches;
      },
      addEventListener: (_: string, l: () => void) => listeners.add(l),
      removeEventListener: (_: string, l: () => void) => listeners.delete(l),
    }),
  });
  return {
    flip(value: boolean) {
      matches = value;
      listeners.forEach((l) => l());
    },
  };
}

function resetRoot() {
  root.classList.remove("dark");
  root.removeAttribute("data-accent");
  root.removeAttribute("data-text");
}

const rootState = () => ({ dark: root.classList.contains("dark"), accent: root.getAttribute("data-accent"), text: root.getAttribute("data-text") });

beforeEach(() => {
  localStorage.clear();
  setThemePrefs(DEFAULT_THEME);
  localStorage.clear();
  resetRoot();
});

afterEach(() => {
  delete (window as { matchMedia?: unknown }).matchMedia;
});

describe("theme preferences", () => {
  it("falls back to the defaults for missing, broken or non-object data", () => {
    for (const raw of [null, "", "not json{", "42", "null", "[]", '"dark"']) {
      expect(parseThemePrefs(raw)).toEqual(DEFAULT_THEME);
    }
  });

  it("keeps valid fields and replaces invalid ones one by one", () => {
    expect(parseThemePrefs('{"mode":"dark","accent":"rose","text":"large"}')).toEqual({ mode: "dark", accent: "rose", text: "large" });
    expect(parseThemePrefs('{"mode":"dim","accent":"amber","text":"large"}')).toEqual({ ...DEFAULT_THEME, text: "large" });
    expect(parseThemePrefs('{"mode":"light","accent":7}')).toEqual({ ...DEFAULT_THEME, mode: "light" });
  });

  it("reads from localStorage under hirefinch.theme", () => {
    localStorage.setItem(THEME_KEY, JSON.stringify({ mode: "light", accent: "blue", text: "standard" }));
    expect(readThemePrefs()).toEqual({ mode: "light", accent: "blue", text: "standard" });
    localStorage.setItem(THEME_KEY, "{oops");
    expect(readThemePrefs()).toEqual(DEFAULT_THEME);
  });

  it("applies the dark class and the accent and text attributes", () => {
    applyTheme({ mode: "dark", accent: "violet", text: "large" });
    expect(rootState()).toEqual({ dark: true, accent: "violet", text: "large" });
    applyTheme({ mode: "light", accent: "indigo", text: "standard" });
    expect(rootState()).toEqual({ dark: false, accent: null, text: null });
  });

  it("follows the OS setting in system mode, without matchMedia meaning light", () => {
    applyTheme({ ...DEFAULT_THEME, mode: "system" });
    expect(root.classList.contains("dark")).toBe(false);
    fakeSystemDark(true);
    applyTheme({ ...DEFAULT_THEME, mode: "system" });
    expect(root.classList.contains("dark")).toBe(true);
  });

  it("saves and applies changes, merging with the current preferences", () => {
    setThemePrefs({ mode: "dark" });
    setThemePrefs({ accent: "fuchsia" });
    expect(getThemePrefs()).toEqual({ mode: "dark", accent: "fuchsia", text: "standard" });
    expect(JSON.parse(localStorage.getItem(THEME_KEY)!)).toEqual({ mode: "dark", accent: "fuchsia", text: "standard" });
    expect(rootState()).toEqual({ dark: true, accent: "fuchsia", text: null });
  });

  it("tracks the OS setting live and picks up changes from other tabs", () => {
    const system = fakeSystemDark(false);
    startTheme();
    setThemePrefs({ mode: "system" });
    expect(root.classList.contains("dark")).toBe(false);
    system.flip(true);
    expect(root.classList.contains("dark")).toBe(true);

    localStorage.setItem(THEME_KEY, JSON.stringify({ mode: "light", accent: "rose", text: "large" }));
    window.dispatchEvent(new StorageEvent("storage", { key: THEME_KEY }));
    expect(getThemePrefs()).toEqual({ mode: "light", accent: "rose", text: "large" });
    expect(rootState()).toEqual({ dark: false, accent: "rose", text: "large" });
  });
});

describe("public/theme-init.js", () => {
  const stored: (ThemePrefs | string | null)[] = [
    null,
    "{broken",
    { mode: "dark", accent: "indigo", text: "standard" },
    { mode: "light", accent: "blue", text: "large" },
    { mode: "system", accent: "rose", text: "standard" },
    ...ACCENTS.map((accent) => ({ mode: "dark" as const, accent, text: "large" as const })),
  ];

  for (const systemDark of [false, true]) {
    it(`sets the same attributes as applyTheme (OS ${systemDark ? "dark" : "light"})`, () => {
      fakeSystemDark(systemDark);
      for (const value of [...stored, '{"mode":"neon","accent":"lime","text":"huge"}']) {
        if (value === null) localStorage.removeItem(THEME_KEY);
        else localStorage.setItem(THEME_KEY, typeof value === "string" ? value : JSON.stringify(value));
        resetRoot();
        new Function(initScript)();
        const fromInit = rootState();
        resetRoot();
        applyTheme(readThemePrefs());
        expect(fromInit).toEqual(rootState());
      }
    });
  }
});

const me: User = {
  id: 1,
  email: "person@example.com",
  full_name: "Pat Example",
  role: "user",
  status: "active",
  email_verified: true,
  created_at: null,
  last_login_at: null,
};

describe("Appearance controls", () => {
  it("changes mode, accent and text size from the Account page", async () => {
    mockFetch((c) => (c.path === "/account/extension-tokens" ? { json: [] } : undefined));
    renderWithProviders(
      <AuthContext.Provider value={me}>
        <AccountPage />
      </AuthContext.Provider>,
    );
    const user = userEvent.setup();

    expect(screen.getByRole("radio", { name: "System" })).toBeChecked();
    await user.click(screen.getByRole("radio", { name: "Dark" }));
    expect(screen.getByRole("radio", { name: "Dark" })).toBeChecked();
    expect(root.classList.contains("dark")).toBe(true);

    const accents = screen.getByRole("group", { name: "Accent colour" });
    expect(accents).toBeInTheDocument();
    for (const name of ["Indigo", "Blue", "Violet", "Fuchsia", "Rose"]) {
      expect(screen.getByRole("radio", { name })).toBeInTheDocument();
    }
    expect(screen.getByRole("radio", { name: "Indigo" })).toBeChecked();
    await user.click(screen.getByRole("radio", { name: "Rose" }));
    expect(root.getAttribute("data-accent")).toBe("rose");

    await user.click(screen.getByRole("radio", { name: "Large" }));
    expect(root.getAttribute("data-text")).toBe("large");
    expect(JSON.parse(localStorage.getItem(THEME_KEY)!)).toEqual({ mode: "dark", accent: "rose", text: "large" });

    // Native radios: the arrow keys move within a group.
    screen.getByRole("radio", { name: "Rose" }).focus();
    await user.keyboard("{ArrowLeft}");
    expect(screen.getByRole("radio", { name: "Fuchsia" })).toBeChecked();
    expect(root.getAttribute("data-accent")).toBe("fuchsia");

    await user.click(screen.getByRole("radio", { name: "Light" }));
    expect(root.classList.contains("dark")).toBe(false);
  });

  it("cycles light, dark and system from the header toggle", () => {
    setThemePrefs({ mode: "light" });
    renderWithProviders(<Layout user={me}>content</Layout>);
    // One toggle in the phone header and one in the desktop sidebar; CSS shows one of them.
    const toggle = () => screen.getAllByRole("button", { name: /^Theme:/ })[0];
    expect(toggle()).toHaveAccessibleName("Theme: Light. Switch to dark");
    fireEvent.click(toggle());
    expect(getThemePrefs().mode).toBe("dark");
    expect(root.classList.contains("dark")).toBe(true);
    expect(toggle()).toHaveAccessibleName("Theme: Dark. Switch to system");
    fireEvent.click(toggle());
    expect(getThemePrefs().mode).toBe("system");
    fireEvent.click(toggle());
    expect(getThemePrefs().mode).toBe("light");
  });
});
