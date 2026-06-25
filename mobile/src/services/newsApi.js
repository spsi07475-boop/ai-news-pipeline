/**
 * mobile/src/services/newsApi.js
 * ─────────────────────────────────────────────────────────────────────
 * News service client.
 * Adapts snake_case response fields to camelCase frontend shape.
 */

const BASE = (import.meta.env.VITE_NEWS_API_BASE_URL || "").replace(/\/$/, "");
const KEY = import.meta.env.VITE_NEWS_API_KEY || "";

// ── Field adapter ──────────────────────────────────────────────────────────
function adapt(a) {
  const originalPublishedAt = a.original_published_at || null;
  const uploadedAt = a.uploaded_at || a.published_at || a.created_at || a.updated_at || null;
  const displayPublishedAt = originalPublishedAt || uploadedAt;

  return {
    id:          String(a.id || a.slug || Math.random()),
    slug:        a.slug        || null,
    title:       a.title       || a.title_en || a.raw_title || "Untitled",
    summary:     a.summary     || "",
    content:     a.content     || a.content_en || a.raw_content || "",
    imageUrl:    a.image_url   || "",
    sourceName:  "Samaya Patrika",
    sourceUrl:   "",
    originalUrl: "",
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
    console.warn("[news] Stories are temporarily unavailable.");
    return options.method === "POST" || options.method === "PUT" || options.method === "DELETE" ? null : [];
  }
  
  const headers = {
    Accept: "application/json",
    ...options.headers,
  };
  
  if (options.body && !(options.body instanceof FormData)) {
    headers["Content-Type"] = "application/json";
  }
  
  if (KEY) {
    headers["X-API-Key"] = KEY;
  }
  
  const res = await fetch(`${BASE}${path}`, {
    ...options,
    headers,
  });
  
  if (!res.ok) {
    const errText = await res.text().catch(() => "");
    throw new Error(errText || `Unable to load stories (${res.status}).`);
  }
  
  if (res.status === 204) return null;
  return res.json();
}

// ── Public News Endpoints ──────────────────────────────────────────────────

export async function getHomepage() {
  const data = await apiFetch("/api/v1/news/homepage");
  return {
    breaking: (data.breaking || []).map(adapt),
    latest:   (data.latest   || []).map(adapt),
  };
}

export async function getLatestNews() {
  const { breaking, latest } = await getHomepage();
  const seen = new Set();
  return [...breaking, ...latest].filter((a) => {
    if (seen.has(a.id)) return false;
    seen.add(a.id);
    return true;
  });
}

export async function getNewsByCategory(category) {
  if (!category || category === "top") {
    return getLatestNews();
  }
  if (category === "breaking") {
    const data = await apiFetch("/api/v1/news/breaking?page=1&page_size=30");
    return (data.items || []).map(adapt);
  }
  const data = await apiFetch(
    `/api/v1/news/category/${encodeURIComponent(category)}?page=1&page_size=30`
  );
  return (data.items || []).map(adapt);
}

export async function searchNews(query) {
  const q = query.trim();
  if (q.length < 2) return [];
  const data = await apiFetch(
    `/api/v1/news/search?q=${encodeURIComponent(q)}&page=1&page_size=30`
  );
  return (data.items || []).map(adapt);
}

export async function getArticleBySlug(slug) {
  const data = await apiFetch(`/api/v1/news/article/${encodeURIComponent(slug)}`);
  return adapt(data);
}

// ── Admin CRUD & Management Endpoints ─────────────────────────────────────

export async function getAdminDashboard() {
  return apiFetch("/api/v1/admin/dashboard");
}

export async function getNewsArticles(status = "all", page = 1, page_size = 50) {
  // Direct story listing.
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
      article: adapt(item.article || item),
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

// ── Notification Token Registration ──────────────────────────────────────

export async function registerDeviceToken(token) {
  return apiFetch("/api/v1/notifications/register", {
    method: "POST",
    body: JSON.stringify({ token }),
  });
}
