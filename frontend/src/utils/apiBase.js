export function getApiBase() {
  if (typeof window === "undefined") return "";
  return window.location.pathname.startsWith("/fab") ? "/fab" : "";
}

export function apiUrl(path) {
  const normalized = path.startsWith("/") ? path : `/${path}`;
  return `${getApiBase()}${normalized}`;
}
