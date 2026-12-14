// Appearance preferences: light/dark mode, accent colour and text size. Stored per browser in
// localStorage and applied as attributes on <html>, which src/theme.css turns into colour variables.
// public/theme-init.js applies the same attributes before the first paint; keep the two in step.

import { useSyncExternalStore } from "react";

export const THEME_MODES = ["light", "dark", "system"] as const;
export type ThemeMode = (typeof THEME_MODES)[number];

/** Accents whose 600 shade keeps white text at 4.5:1 or better; the first is the default. */
export const ACCENTS = ["indigo", "blue", "violet", "fuchsia", "rose"] as const;
export type Accent = (typeof ACCENTS)[number];

export const TEXT_SIZES = ["standard", "large"] as const;
export type TextSize = (typeof TEXT_SIZES)[number];

export type ThemePrefs = { mode: ThemeMode; accent: Accent; text: TextSize };

export const THEME_KEY = "hirefinch.theme";
export const DEFAULT_THEME: ThemePrefs = { mode: "system", accent: "indigo", text: "standard" };

const DARK_QUERY = "(prefers-color-scheme: dark)";

const oneOf = <T extends string>(options: readonly T[], value: unknown, fallback: T): T =>
  typeof value === "string" && (options as readonly string[]).includes(value) ? (value as T) : fallback;

/** Parse stored preferences; anything missing or invalid falls back to the default, field by field. */
export function parseThemePrefs(raw: string | null | undefined): ThemePrefs {
  let data: unknown = null;
  try {
    data = raw ? JSON.parse(raw) : null;
  } catch {
    data = null;
  }
  const obj = data && typeof data === "object" ? (data as Record<string, unknown>) : {};
  return {
    mode: oneOf(THEME_MODES, obj.mode, DEFAULT_THEME.mode),
    accent: oneOf(ACCENTS, obj.accent, DEFAULT_THEME.accent),
    text: oneOf(TEXT_SIZES, obj.text, DEFAULT_THEME.text),
  };
}

export function readThemePrefs(): ThemePrefs {
  try {
    return parseThemePrefs(window.localStorage.getItem(THEME_KEY));
  } catch {
    return { ...DEFAULT_THEME }; // storage blocked (privacy mode, sandboxed frame)
  }
}

function saveThemePrefs(prefs: ThemePrefs) {
  try {
    window.localStorage.setItem(THEME_KEY, JSON.stringify(prefs));
  } catch {
    // Not persisted; the choice still applies to this page.
  }
}

export function systemPrefersDark(): boolean {
  return typeof window.matchMedia === "function" && window.matchMedia(DARK_QUERY).matches;
}

export function isDark(mode: ThemeMode): boolean {
  return mode === "dark" || (mode === "system" && systemPrefersDark());
}

/** Set the `dark` class and the data-accent / data-text attributes that theme.css reads. */
export function applyTheme(prefs: ThemePrefs, root: HTMLElement = document.documentElement) {
  root.classList.toggle("dark", isDark(prefs.mode));
  if (prefs.accent === DEFAULT_THEME.accent) root.removeAttribute("data-accent");
  else root.setAttribute("data-accent", prefs.accent);
  if (prefs.text === "large") root.setAttribute("data-text", "large");
  else root.removeAttribute("data-text");
}

// ---------------------------------------------------------------- store shared by every useTheme()

let current: ThemePrefs = readThemePrefs();
const listeners = new Set<() => void>();
let started = false;

const emit = () => listeners.forEach((l) => l());

export function getThemePrefs(): ThemePrefs {
  return current;
}

export function setThemePrefs(patch: Partial<ThemePrefs>) {
  current = parseThemePrefs(JSON.stringify({ ...current, ...patch }));
  saveThemePrefs(current);
  applyTheme(current);
  emit();
}

/**
 * Apply the stored preferences and keep them live: follow the OS setting while the mode is "system",
 * and pick up changes made in other tabs. Safe to call more than once.
 */
export function startTheme() {
  current = readThemePrefs();
  applyTheme(current);
  if (started) return;
  started = true;
  if (typeof window.matchMedia === "function") {
    window.matchMedia(DARK_QUERY).addEventListener("change", () => {
      if (current.mode === "system") applyTheme(current);
    });
  }
  window.addEventListener("storage", (e) => {
    if (e.key !== THEME_KEY && e.key !== null) return; // null: storage was cleared
    current = readThemePrefs();
    applyTheme(current);
    emit();
  });
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Current appearance preferences and a setter that merges, saves and applies a change. */
export function useTheme(): [ThemePrefs, (patch: Partial<ThemePrefs>) => void] {
  const prefs = useSyncExternalStore(subscribe, getThemePrefs, getThemePrefs);
  return [prefs, setThemePrefs];
}
