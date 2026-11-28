import { Circle, CircleMessage, CurrentUser, Tag, TagMediaItem } from "./types";

const API_BASE = import.meta.env.VITE_API_BASE_URL || "http://localhost:8000/api";

export const ADMIN_URL = (() => {
  try {
    return new URL("/admin/", API_BASE).toString();
  } catch {
    return "http://localhost:8000/admin/";
  }
})();

let authToken: string | null = localStorage.getItem("locus_token");
let refreshToken: string | null = localStorage.getItem("locus_refresh_token");
let inflightRefresh: Promise<string | null> | null = null;

export function setAuthToken(token: string | null, refresh?: string | null) {
  authToken = token;
  if (token) {
    localStorage.setItem("locus_token", token);
  } else {
    localStorage.removeItem("locus_token");
  }

  if (refresh !== undefined) {
    refreshToken = refresh;
    if (refresh) {
      localStorage.setItem("locus_refresh_token", refresh);
    } else {
      localStorage.removeItem("locus_refresh_token");
    }
  } else if (!token) {
    refreshToken = null;
    localStorage.removeItem("locus_refresh_token");
  }
}

export function getAuthToken(): string | null {
  return authToken;
}

async function tryRefreshAccessToken(): Promise<string | null> {
  if (!refreshToken) return null;
  if (inflightRefresh) return inflightRefresh;

  inflightRefresh = (async () => {
    try {
      const res = await fetch(`${API_BASE}/auth/refresh/`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh: refreshToken }),
      });
      if (!res.ok) {
        setAuthToken(null, null);
        return null;
      }
      const data = await res.json();
      if (!data.access) {
        setAuthToken(null, null);
        return null;
      }
      setAuthToken(data.access, data.refresh ?? refreshToken);
      return data.access as string;
    } catch {
      return null;
    } finally {
      inflightRefresh = null;
    }
  })();

  return inflightRefresh;
}

async function apiRequest<T>(
  path: string,
  options: RequestInit = {},
  allowRetry = true
): Promise<T> {
  const headers: Record<string, string> = {
    ...(options.headers as Record<string, string>),
  };

  if (!(options.body instanceof FormData) && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }

  if (authToken) {
    headers["Authorization"] = `Bearer ${authToken}`;
  }

  const res = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers,
  });

  if (
    res.status === 401 &&
    allowRetry &&
    refreshToken &&
    !path.startsWith("/auth/login/") &&
    !path.startsWith("/auth/refresh/")
  ) {
    const newAccess = await tryRefreshAccessToken();
    if (newAccess) {
      return apiRequest<T>(path, options, false);
    }
  }

  if (res.status === 204) {
    return {} as T;
  }

  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || data.detail || `API Error (${res.status})`);
  }
  return data as T;
}

export const api = {
  login: (username: string, password: string) =>
    apiRequest<{ user: CurrentUser; access: string; refresh: string }>("/auth/login/", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    }),

  getMe: () => apiRequest<CurrentUser>("/auth/me/"),

  getCircles: () => apiRequest<Circle[]>("/circles/"),

  createCircle: (name: string, description: string) =>
    apiRequest<Circle>("/circles/", {
      method: "POST",
      body: JSON.stringify({ name, description }),
    }),

  joinCircle: (invite_code: string) =>
    apiRequest<Circle>("/circles/join/", {
      method: "POST",
      body: JSON.stringify({ invite_code }),
    }),

  getCircleMessages: (circleId: string) =>
    apiRequest<CircleMessage[]>(`/circles/${circleId}/messages/`),

  postCircleMessage: (circleId: string, text: string, tagId?: string | null) =>
    apiRequest<CircleMessage>(`/circles/${circleId}/messages/`, {
      method: "POST",
      body: JSON.stringify({ text, tag_id: tagId || null }),
    }),

  getTags: (params?: { circleId?: string; lat?: number; lng?: number }) => {
    const query = new URLSearchParams();
    if (params?.circleId) query.set("circle_id", params.circleId);
    if (params?.lat !== undefined) query.set("lat", String(params.lat));
    if (params?.lng !== undefined) query.set("lng", String(params.lng));
    const qs = query.toString() ? `?${query.toString()}` : "";
    return apiRequest<Tag[]>(`/tags/${qs}`);
  },

  getTag: (tagId: string) => apiRequest<Tag>(`/tags/${tagId}/`),

  createTag: (payload: Partial<Tag>) =>
    apiRequest<Tag>("/tags/", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  updateTag: (tagId: string, payload: Partial<Tag>) =>
    apiRequest<Tag>(`/tags/${tagId}/`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  deleteTag: (tagId: string) =>
    apiRequest<void>(`/tags/${tagId}/`, {
      method: "DELETE",
    }),

  uploadTagMedia: (
    tagId: string,
    file: File,
    caption: string,
    mediaType?: "IMAGE" | "AUDIO" | "VIDEO"
  ) => {
    const form = new FormData();
    form.append("file", file);
    form.append("caption", caption);
    if (mediaType) form.append("media_type", mediaType);
    return apiRequest<TagMediaItem>(`/tags/${tagId}/upload_media/`, {
      method: "POST",
      body: form,
    });
  },

  deleteTagMedia: (tagId: string, mediaId: string) =>
    apiRequest<void>(`/tags/${tagId}/media/${mediaId}/`, {
      method: "DELETE",
    }),

  unlockTagWithGps: (tagId: string, latitude: number, longitude: number) =>
    apiRequest<{
      unlocked: boolean;
      newly_unlocked: boolean;
      distance_meters: number;
      tag: Tag;
    }>(`/tags/${tagId}/unlock/`, {
      method: "POST",
      body: JSON.stringify({ latitude, longitude }),
    }),
};
