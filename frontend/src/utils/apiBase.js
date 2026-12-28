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

export function getPlatformUrls() {
  if (typeof window === "undefined") {
    return { fab: "/fab/", yms: "/yms/", fdc: "/yms/?view=fdc", protocol: "/fab/?tab=protocol", portal: "/" };
  }
  const underSubpath = window.location.pathname.startsWith("/fab");
  if (underSubpath) {
    return {
      fab: "/fab/",
      yms: "/yms/",
      fdc: "/yms/?view=fdc",
      protocol: "/fab/?tab=protocol",
      portal: "/",
    };
  }
  const { protocol, hostname } = window.location;
  const ymsOrigin = `${protocol}//${hostname}:8002`;
  return {
    fab: "/",
    yms: `${ymsOrigin}/`,
    fdc: `${ymsOrigin}/?view=fdc`,
    protocol: "/?tab=protocol",
    portal: null,
  };
}

export function buildYmsDeepLink({ lotId, waferId, incidentId, theme } = {}) {
  const { yms } = getPlatformUrls();
  const params = new URLSearchParams();
  params.set("view", "yms");
  params.set("from", "fab");
  if (lotId) params.set("lot_id", String(lotId));
  if (waferId) params.set("wafer_id", String(waferId));
  if (incidentId) params.set("incident_id", String(incidentId));
  if (theme === "dark" || theme === "light") params.set("theme", theme);
  return `${yms}?${params.toString()}`;
}

export function buildFdcDeepLink({ waferId, chamber, incidentId, theme } = {}) {
  const { yms } = getPlatformUrls();
  const params = new URLSearchParams();
  params.set("view", "fdc");
  params.set("from", "fab");
  if (waferId) params.set("wafer_id", String(waferId));
  if (chamber) params.set("chamber", String(chamber));
  if (incidentId) params.set("incident_id", String(incidentId));
  if (theme === "dark" || theme === "light") params.set("theme", theme);
  return `${yms}?${params.toString()}`;
}
