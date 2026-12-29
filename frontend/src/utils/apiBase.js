const SHARED_THEME_KEY = "fab-platform-theme";
const LEGACY_FAB_THEME_KEY = "fab-supervisor-theme";
const APPROVER_API_KEY_STORAGE = "fab-supervisor-approver-key";

export function readApproverApiKey() {
  if (typeof window === "undefined") return "";
  try {
    return (window.sessionStorage?.getItem(APPROVER_API_KEY_STORAGE) || "").trim();
  } catch {
    return "";
  }
}

export function writeApproverApiKey(rawKey) {
  if (typeof window === "undefined") return;
  try {
    const cleaned = String(rawKey || "").trim();
    if (cleaned) window.sessionStorage?.setItem(APPROVER_API_KEY_STORAGE, cleaned);
    else window.sessionStorage?.removeItem(APPROVER_API_KEY_STORAGE);
  } catch {
    // ignore storage errors
  }
}

export function buildApproverHeaders(extraHeaders = {}) {
  const headers = { ...extraHeaders };
  if (!headers["X-Role"] && !headers["x-role"]) {
    headers["X-Role"] = "approver";
  }
  const key = readApproverApiKey();
  if (key && !headers["X-API-Key"] && !headers["x-api-key"]) {
    headers["X-API-Key"] = key;
  }
  return headers;
}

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
