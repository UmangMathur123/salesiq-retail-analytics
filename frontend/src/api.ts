export type UserRole = "Viewer" | "Analyst" | "Admin";

export interface User {
  user_id: string;
  workspace_id: string;
  email: string;
  role: UserRole;
  active: boolean;
  created_at: string;
}

const API_BASE = "/api/v1";

function getAuthHeaders(): HeadersInit {
  const token = localStorage.getItem("ssip_token");
  const csrf = localStorage.getItem("ssip_csrf");
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
  };
  if (token) headers["Authorization"] = `Bearer ${token}`;
  if (csrf) headers["X-CSRF-Token"] = csrf;
  return headers;
}

export async function apiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      ...getAuthHeaders(),
      ...(init.headers || {}),
    },
    credentials: "include",
  });
  if (!res.ok) {
    let errBody: { code?: string; message?: string; request_id?: string } = {};
    try {
      errBody = await res.json();
    } catch {
      errBody = { message: res.statusText };
    }
    throw new Error(errBody.message || `Request failed (${res.status})`);
  }
  return res.json() as Promise<T>;
}

export async function downloadCsv(exportType: "forecasts" | "recommendations", nodeId?: string): Promise<void> {
  const token = localStorage.getItem("ssip_token");
  const qs = nodeId ? `?node_id=${encodeURIComponent(nodeId)}` : "";
  const res = await fetch(`${API_BASE}/exports/${exportType}${qs}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
    credentials: "include",
  });
  if (!res.ok) throw new Error(`Export failed (${res.status})`);
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `ssip_${exportType}.csv`;
  a.click();
  URL.revokeObjectURL(url);
}
