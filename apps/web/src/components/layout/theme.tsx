"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useSyncExternalStore } from "react";

export type ThemePreference = "light" | "dark" | "system";

const STORAGE_KEY = "dp-theme";

/**
 * Runs before first paint (inlined in the root layout) so the stored theme never flashes. Kept as
 * a string: it must not depend on the React bundle.
 */
export const THEME_BOOT_SCRIPT = `(function(){try{var t=localStorage.getItem("${STORAGE_KEY}")||"system";var d=t==="dark"||(t==="system"&&window.matchMedia("(prefers-color-scheme: dark)").matches);document.documentElement.classList.toggle("dark",d);}catch(e){}})();`;

interface ThemeContextValue {
  preference: ThemePreference;
  resolved: "light" | "dark";
  setPreference: (next: ThemePreference) => void;
}

const ThemeContext = createContext<ThemeContextValue | null>(null);

function systemDark(): boolean {
  return typeof window !== "undefined" && window.matchMedia("(prefers-color-scheme: dark)").matches;
}

function apply(resolved: "light" | "dark", animate: boolean) {
  const root = document.documentElement;
  if (animate) {
    root.classList.add("theme-transition");
    window.setTimeout(() => root.classList.remove("theme-transition"), 300);
  }
  root.classList.toggle("dark", resolved === "dark");
}

// ------------------------------------------------------------------ persisted UI preferences

/** In-memory copy so preferences still work for the session when storage is unavailable. */
const memory = new Map<string, string>();
const listeners = new Set<() => void>();

function subscribeStorage(callback: () => void) {
  listeners.add(callback);
  window.addEventListener("storage", callback);
  return () => {
    listeners.delete(callback);
    window.removeEventListener("storage", callback);
  };
}

function readStored(key: string): string | null {
  if (memory.has(key)) return memory.get(key) ?? null;
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeStored(key: string, value: string) {
  memory.set(key, value);
  try {
    window.localStorage.setItem(key, value);
  } catch {
    /* kept in memory for this session */
  }
  for (const l of listeners) l();
}

function subscribeSystem(callback: () => void) {
  const media = window.matchMedia("(prefers-color-scheme: dark)");
  media.addEventListener("change", callback);
  return () => media.removeEventListener("change", callback);
}

export function ThemeProvider({ children }: { children: React.ReactNode }) {
  // Server snapshot: "system"/light; the boot script already applied the real class before paint.
  const raw = useSyncExternalStore(subscribeStorage, () => readStored(STORAGE_KEY), () => null);
  const preference: ThemePreference = raw === "light" || raw === "dark" ? raw : "system";
  const sysDark = useSyncExternalStore(subscribeSystem, systemDark, () => false);
  const dark = preference === "system" ? sysDark : preference === "dark";

  // Keep the class in step with the stored preference and the OS. Reads the real values, not the
  // rendered ones: during hydration the rendered snapshot is the server's ("system").
  useEffect(() => {
    const stored = readStored(STORAGE_KEY);
    const pref = stored === "light" || stored === "dark" ? stored : "system";
    apply(pref === "system" ? (systemDark() ? "dark" : "light") : pref, false);
  }, [raw, sysDark]);

  const setPreference = useCallback((next: ThemePreference) => {
    writeStored(STORAGE_KEY, next);
    apply(next === "system" ? (systemDark() ? "dark" : "light") : next, true);
  }, []);

  const value = useMemo<ThemeContextValue>(
    () => ({ preference, resolved: dark ? "dark" : "light", setPreference }),
    [preference, dark, setPreference],
  );
  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

export function useTheme(): ThemeContextValue {
  const ctx = useContext(ThemeContext);
  // Outside the provider (tests, isolated renders) the theme is light and cannot change.
  return ctx ?? { preference: "system", resolved: "light", setPreference: () => undefined };
}

/** A boolean UI preference persisted in localStorage (sidebar collapse, panel visibility). */
export function useStoredFlag(key: string, initial: boolean): [boolean, (next: boolean) => void] {
  const raw = useSyncExternalStore(subscribeStorage, () => readStored(key), () => null);
  const value = raw === "1" ? true : raw === "0" ? false : initial;
  const set = useCallback((next: boolean) => writeStored(key, next ? "1" : "0"), [key]);
  return [value, set];
}
