/**
 * mobile/src/services/newsApi.js
 * ─────────────────────────────────────────────────────────────────────
 * News service client.
 * Adapts snake_case response fields to camelCase frontend shape.
 */

import { getReaderLanguage } from "../constants";
import { sanitizeArticleText } from "../lib/sanitizeArticleText";

const BASE = (import.meta.env.VITE_NEWS_API_BASE_URL || "").replace(/\/$/, "");
const ADMIN_SESSION_KEY = "samaya_admin_session";
const HOMEPAGE_CACHE_KEY = "samaya_homepage_cache_v1";
const LATEST_CACHE_KEY = "samaya_latest_cache_v1";

function readNewsCache(key) {
  try {
    const value = JSON.parse(window.localStorage.getItem(key) || "null");
    return value?.savedAt && Date.now() - value.savedAt < 24 * 60 * 60 * 1000 ? value.data : null;
  } catch {
    return null;
  }
}

function writeNewsCache(key, data) {
  try {
    window.localStorage.setItem(key, JSON.stringify({ savedAt: Date.now(), data }));
  } catch { /* storage is optional */ }
}

export const getCachedHomepage = () => readNewsCache(HOMEPAGE_CACHE_KEY);
export const getCachedLatestNews = () => readNewsCache(LATEST_CACHE_KEY);

function getAdminSession() {
  try {
    const raw = window.localStorage.getItem(ADMIN_SESSION_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

function setAdminSession(session) {
  window.localStorage.setItem(ADMIN_SESSION_KEY, JSON.stringify(session));
}

export function clearAdminSession() {
  window.localStorage.removeItem(ADMIN_SESSION_KEY);
}

export function hasAdminSession() {
  const session = getAdminSession();
  return Boolean(session?.access_token && session?.expires_at && session.expires_at * 1000 > Date.now());
}

// ── Field adapter ──────────────────────────────────────────────────────────
function adapt(a) {
  const originalPublishedAt = a.original_published_at || null;
  const uploadedAt = a.uploaded_at || a.published_at || a.created_at || a.updated_at || null;
  const displayPublishedAt = originalPublishedAt || uploadedAt;

  return {
    id:          String(a.id || a.slug || Math.random()),
    slug:        a.slug        || null,
    title:       sanitizeArticleText(a.title || a.title_en || a.raw_title || "Untitled"),
    summary:     sanitizeArticleText(a.summary || "", { maxLength: 900 }),
    content:     sanitizeArticleText(a.content || a.content_en || a.raw_content || ""),
    imageUrl:    typeof a.image_url === "string" ? a.image_url.trim() : "",
    sourceName:  a.source_name || "Unknown source",
    sourceDomain: a.source_domain || "",
    sourceUrl:   a.source_url || "",
    originalUrl: a.original_url || a.source_url || "",
    language:    a.language === "kn" ? "kn" : "en",
    category:    a.category    || "General",
    originalPublishedAt,
    publishedAt: displayPublishedAt,
    uploadedAt,
    author:      a.author      || "",
    isBreaking:  a.is_breaking || false,
    tags:        Array.isArray(a.tags) ? a.tags : [],
    metaDescription: a.meta_description || "",
    canonicalUrl:    a.canonical_url    || "",
    status:      a.status      || "draft",
    errorMessage: a.error_message || null,
  };
}

// ── Core fetch helper ───────────────────────────────────────────────────────
async function apiFetch(path, options = {}) {
  if (!BASE) {
    throw new Error("The news server address is not configured.");
  }
  
  const headers = {
    Accept: "application/json",
    ...options.headers,
  };
  
  if (options.body && !(options.body instanceof FormData)) {
    headers["Content-Type"] = "application/json";
  }
  
  const session = getAdminSession();
  if (path.startsWith("/api/v1/admin") && session?.access_token) {
    headers.Authorization = `Bearer ${session.access_token}`;
  }
  
  const controller = new AbortController();
  const timeoutId = window.setTimeout(() => controller.abort(), 15000);
  let res;
  try {
    res = await fetch(`${BASE}${path}`, {
      ...options,
      headers,
      signal: options.signal || controller.signal,
    });
  } catch (error) {
    if (error?.name === "AbortError") {
      throw new Error("The news server took too long to respond. Please try again.");
    }
    throw new Error("Unable to connect to the news server. Check your connection and try again.");
  } finally {
    window.clearTimeout(timeoutId);
  }
  
  if (!res.ok) {
    if (res.status === 401) {
      clearAdminSession();
    }
    const errText = await res.text().catch(() => "");
    let message = errText;
    try { message = JSON.parse(errText)?.detail || errText; } catch { /* plain-text response */ }
    throw new Error(message || `Unable to load stories (${res.status}).`);
  }
  
  if (res.status === 204) return null;
  return res.json();
}

export async function loginAdmin(username, password) {
  const data = await apiFetch("/api/v1/admin/auth/login", {
    method: "POST",
    body: JSON.stringify({ username, password }),
  });
  setAdminSession(data);
  return data;
}

// ── Public News Endpoints ──────────────────────────────────────────────────

export async function getLiveStatus() {
  return apiFetch("/api/v1/news/live-status");
}

export async function getHomepage() {
  const language = getReaderLanguage();
  const data = await apiFetch(`/api/v1/news/homepage?language=${language}`);
  const adapted = {
    breaking: (data.breaking || []).map(adapt),
    latest:   (data.latest   || []).map(adapt),
  };
  writeNewsCache(HOMEPAGE_CACHE_KEY, adapted);
  return adapted;
}

export async function getLatestNews() {
  const language = getReaderLanguage();
  const data = await apiFetch(`/api/v1/news/?page=1&page_size=40&language=${language}`);
  const adapted = (data.items || []).map(adapt);
  writeNewsCache(LATEST_CACHE_KEY, adapted);
  return adapted;
}

export async function getNewsByCategory(category) {
  if (!category || category === "top") {
    return getLatestNews();
  }
  const language = getReaderLanguage();
  if (category === "breaking") {
    const data = await apiFetch(`/api/v1/news/breaking?page=1&page_size=40&language=${language}`);
    return (data.items || []).map(adapt);
  }
  const data = await apiFetch(`/api/v1/news/category/${encodeURIComponent(category)}?page=1&page_size=40&language=${language}`);
  return (data.items || []).map(adapt);
}

export async function searchNews(query) {
  const q = query.trim();
  if (q.length < 2) return [];
  const language = getReaderLanguage();
  const searchPath = `/api/v1/news/search?q=${encodeURIComponent(q)}&page=1&page_size=40`;
  let data = await apiFetch(
    `${searchPath}&language=${language}`
  );
  if (!(data.items || []).length) data = await apiFetch(searchPath);
  return (data.items || []).map(adapt);
}

export async function getArticleBySlug(slug) {
  const language = getReaderLanguage();
  const data = await apiFetch(`/api/v1/news/article/${encodeURIComponent(slug)}?language=${language}`);
  return adapt(data);
}

// ── Admin CRUD & Management Endpoints ─────────────────────────────────────

export async function getAdminDashboard() {
  return apiFetch("/api/v1/admin/dashboard");
}

export async function getAdminArticles(page = 1, pageSize = 100) {
  const data = await apiFetch(`/api/v1/admin/articles?page=${page}&page_size=${pageSize}`);
  return {
    total: data.total || 0,
    items: (data.items || []).map(adapt),
  };
}

export async function getNewsArchives() {
  return apiFetch("/api/v1/admin/archives");
}

export async function runNewsArchive() {
  return apiFetch("/api/v1/admin/archives/run", { method: "POST" });
}

export async function updateArticleCategory(id, category) {
  return apiFetch(`/api/v1/admin/articles/${id}/category`, {
    method: "PATCH",
    body: JSON.stringify({ category }),
  });
}

export async function getNewsArticles(status = "all", page = 1, page_size = 50) {
  const data = await apiFetch(`/api/v1/news/?page=${page}&page_size=${page_size}`);
  return (data.items || []).map(adapt);
}

export async function createAdminArticle(article) {
  const data = await apiFetch("/api/v1/admin/articles", {
    method: "POST",
    body: JSON.stringify(article),
  });
  return adapt(data);
}

export async function updateAdminArticle(id, article) {
  const data = await apiFetch(`/api/v1/admin/articles/${id}`, {
    method: "PUT",
    body: JSON.stringify(article),
  });
  return adapt(data);
}

export async function deleteAdminArticle(id) {
  return apiFetch(`/api/v1/admin/articles/${id}`, {
    method: "DELETE",
  });
}

// ── Editorial Review Queue ─────────────────────────────────────────────────

export async function triggerEditorialRefresh() {
  return apiFetch("/api/v1/admin/trigger", { method: "POST" });
}

export async function getReviewQueue() {
  const data = await apiFetch("/api/v1/admin/queue");
  return {
    total: data.total || 0,
    items: (data.items || []).map((item) => ({
      queueId: item.id,
      article: item.article
        ? { ...adapt(item.article), qualityScore: item.quality_score ?? item.article.quality_score ?? null }
        : {
            id: String(item.article_id || item.id),
            title: item.article_title || "Title unavailable",
            summary: item.article_summary || "",
            content: item.article_content || "",
            category: item.article_category || "General",
            sourceName: item.source_name || "Unknown source",
            originalUrl: item.original_url || "",
            publishedAt: item.published_at || item.created_at || null,
            qualityScore: item.quality_score ?? null,
            isBreaking: Boolean(item.is_breaking),
          },
      status: item.status,
    })),
  };
}

export async function approveQueueArticle(queueId, payload = {}) {
  return apiFetch(`/api/v1/admin/queue/${queueId}/approve`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function rejectQueueArticle(queueId, payload = {}) {
  return apiFetch(`/api/v1/admin/queue/${queueId}/reject`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function toggleBreakingNews(articleId) {
  return apiFetch(`/api/v1/admin/articles/${articleId}/breaking`, {
    method: "POST",
  });
}

export async function changeAdminPassword(currentPassword, newPassword) {
  return apiFetch("/api/v1/admin/auth/change-password", {
    method: "POST",
    body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
  });
}

export const getUsers = () => apiFetch("/api/v1/admin/users");
export const createUser = (user) => apiFetch("/api/v1/admin/users", { method: "POST", body: JSON.stringify(user) });
export const updateUser = (id, user) => apiFetch(`/api/v1/admin/users/${encodeURIComponent(id)}`, { method: "PUT", body: JSON.stringify(user) });
export const deleteUser = (id) => apiFetch(`/api/v1/admin/users/${encodeURIComponent(id)}`, { method: "DELETE" });

// ── Notification Token Registration ──────────────────────────────────────

export async function registerDeviceToken(token) {
  if (!token || typeof token !== "string") return null;
  return apiFetch("/api/v1/notifications/register", {
    method: "POST",
    body: JSON.stringify({ token }),
  });
}
