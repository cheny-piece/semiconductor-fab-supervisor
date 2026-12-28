const SHARED_THEME_KEY = "fab-platform-theme";
const LEGACY_FAB_THEME_KEY = "fab-supervisor-theme";

export function getApiBase() {
  if (typeof window === "undefined") return "";
  return window.location.pathname.startsWith("/fab") ? "/fab" : "";
}

export function apiUrl(path) {
  const normalized = path.startsWith("/") ? path : `/${path}`;
  return `${getApiBase()}${normalized}`;
}

export function ymsApiUrl(path) {
  const clean = String(path || "").replace(/^\/+/, "");
  return apiUrl(`/api/yms/${clean}`);
}

export function fdcApiUrl(path) {
  const clean = String(path || "").replace(/^\/+/, "");
  return apiUrl(`/api/fdc/${clean}`);
}

export function getPortalUrl() {
  if (typeof window === "undefined") return "/";
  return window.location.pathname.startsWith("/fab") ? "/" : null;
}

export function readSharedTheme() {
  if (typeof window === "undefined") return "dark";
  try {
    const params = new URLSearchParams(window.location.search);
    const qTheme = (params.get("theme") || "").trim().toLowerCase();
    if (qTheme === "dark" || qTheme === "light") {
      localStorage.setItem(SHARED_THEME_KEY, qTheme);
      localStorage.setItem(LEGACY_FAB_THEME_KEY, qTheme);
      return qTheme;
    }
    const stored = localStorage.getItem(SHARED_THEME_KEY) || localStorage.getItem(LEGACY_FAB_THEME_KEY);
    if (stored === "dark" || stored === "light") return stored;
  } catch {
    // ignore storage errors
  }
  return "dark";
}

export function writeSharedTheme(theme) {
  if (typeof window === "undefined") return;
  if (theme !== "dark" && theme !== "light") return;
  try {
    localStorage.setItem(SHARED_THEME_KEY, theme);
    localStorage.setItem(LEGACY_FAB_THEME_KEY, theme);
  } catch {
    // ignore storage errors
  }
}
