import React, { useState, useEffect, useCallback } from "react";
import { 
  Plus, Edit, Trash2, Check, X, BarChart3, Layers, Activity, 
  Play, Bell, RefreshCw, Save, Trash, AlertTriangle, Sparkles, CheckCircle2, XCircle, Archive,
} from "lucide-react";
import { CATEGORIES } from "../constants";
import { 
  getAdminDashboard, getLatestNews, createAdminArticle, 
  updateAdminArticle, deleteAdminArticle, getReviewQueue, 
  approveQueueArticle, rejectQueueArticle, triggerEditorialRefresh,
  toggleBreakingNews, getAdminArticles, updateArticleCategory, getNewsArchives, runNewsArchive
} from "../services/newsApi";

export default function AdminDashboard() {
  const [activeTab, setActiveTab] = useState("news"); // news, queue, analytics, status
  const [articles, setArticles] = useState([]);
  const [queueItems, setQueueItems] = useState([]);
  const [metrics, setMetrics] = useState(null);
  const [sourceHealth, setSourceHealth] = useState(null);
  const [archiveInfo, setArchiveInfo] = useState(null);
  const [archiveLoading, setArchiveLoading] = useState(false);
  const [archiveRunning, setArchiveRunning] = useState(false);
  
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [refreshRunning, setRefreshRunning] = useState(false);
  const [error, setError] = useState("");
  const [successMsg, setSuccessMsg] = useState("");

  // Pagination & Search state
  const [totalArticles, setTotalArticles] = useState(0);
  const [currentPage, setCurrentPage] = useState(1);
  const [searchQuery, setSearchQuery] = useState("");

  // Editor Modal state
  const [isEditModalOpen, setIsEditModalOpen] = useState(false);
  const [currentArticle, setCurrentArticle] = useState(null); // null means creating
  const [formTitle, setFormTitle] = useState("");
  const [formSummary, setFormSummary] = useState("");
  const [formContent, setFormContent] = useState("");
  const [formCategory, setFormCategory] = useState("General");
  const [formImageUrl, setFormImageUrl] = useState("");
  const [formSourceName, setFormSourceName] = useState("Self");
  const [formSourceUrl, setFormSourceUrl] = useState("");
  const [formIsBreaking, setFormIsBreaking] = useState(false);
  const [formTags, setFormTags] = useState("");

  // Loaders
  const loadArticles = useCallback(async () => {
    try {
      const data = await getAdminArticles(currentPage, 40);
      setArticles(data.items || []);
      setTotalArticles(data.total || 0);
    } catch (err) {
      console.error("Failed to load articles:", err);
      setError("Failed to load articles list.");
    }
  }, [currentPage]);

  const loadQueue = useCallback(async () => {
    try {
      const data = await getReviewQueue();
      setQueueItems(data.items || []);
    } catch (err) {
      console.error("Failed to load review queue:", err);
    }
  }, []);

  const loadMetrics = useCallback(async () => {
    try {
      const data = await getAdminDashboard();
      if (data) {
        setMetrics(data.metrics);
        setSourceHealth(data.source_health);
      }
    } catch (err) {
      console.error("Failed to load dashboard metrics:", err);
    }
  }, []);

  const initData = useCallback(async () => {
    setLoading(true);
    setError("");
    await Promise.all([loadArticles(), loadQueue(), loadMetrics()]);
    setLoading(false);
  }, [loadArticles, loadQueue, loadMetrics]);

  useEffect(() => {
    initData();
  }, [initData]);

  const loadArchives = useCallback(async () => {
    setArchiveLoading(true);
    try {
      setArchiveInfo(await getNewsArchives());
    } catch (err) {
      setError(err.message || "Could not load the GitHub news archive.");
    } finally {
      setArchiveLoading(false);
    }
  }, []);

  useEffect(() => {
    if (activeTab === "archive" && !archiveInfo) loadArchives();
  }, [activeTab, archiveInfo, loadArchives]);

  const handleArchiveNow = async () => {
    setArchiveRunning(true);
    setError("");
    setSuccessMsg("");
    try {
      const result = await runNewsArchive();
      setSuccessMsg(result.deleted
        ? `${result.deleted} older stories were safely archived to GitHub and removed from the live feed.`
        : "The live feed is already within the three-day window.");
      setArchiveInfo(null);
      await Promise.all([loadArticles(), loadMetrics()]);
    } catch (err) {
      setError(err.message || "Archive could not be completed. No stories were removed.");
    } finally {
      setArchiveRunning(false);
    }
  };

  const handleRefresh = async () => {
    setRefreshing(true);
    setError("");
    setSuccessMsg("");
    await Promise.all([loadArticles(), loadQueue(), loadMetrics()]);
    setRefreshing(false);
  };

  // CRUD Handlers
  const openCreateModal = () => {
    setCurrentArticle(null);
    setFormTitle("");
    setFormSummary("");
    setFormContent("");
    setFormCategory("General");
    setFormImageUrl("");
    setFormSourceName("Self");
    setFormSourceUrl("");
    setFormIsBreaking(false);
    setFormTags("");
    setIsEditModalOpen(true);
  };

  const openEditModal = (article) => {
    setCurrentArticle(article);
    setFormTitle(article.title || "");
    setFormSummary(article.summary || "");
    setFormContent(article.content || "");
    setFormCategory(article.category || "General");
    setFormImageUrl(article.imageUrl || "");
    setFormSourceName(article.sourceName || "Self");
    setFormSourceUrl(article.sourceUrl || "");
    setFormIsBreaking(article.isBreaking || false);
    setFormTags(article.tags ? article.tags.join(", ") : "");
    setIsEditModalOpen(true);
  };

  const handleSaveArticle = async (e) => {
    e.preventDefault();
    setError("");
    setSuccessMsg("");
    
    const payload = {
      title: formTitle,
      summary: formSummary,
      content: formContent,
      category: formCategory,
      image_url: formImageUrl,
      source_name: formSourceName,
      source_url: formSourceUrl,
      is_breaking: formIsBreaking,
      tags: formTags.split(",").map(t => t.trim()).filter(Boolean),
    };

    try {
      if (currentArticle) {
        // Edit mode
        await updateAdminArticle(currentArticle.id, payload);
        setSuccessMsg("Article updated successfully!");
      } else {
        // Create mode
        await createAdminArticle(payload);
        setSuccessMsg("Article created and published successfully!");
      }
      setIsEditModalOpen(false);
      loadArticles();
      loadMetrics();
    } catch (err) {
      setError(err.message || "Failed to save article.");
    }
  };

  const handleDeleteArticle = async (id) => {
    if (!window.confirm("Are you sure you want to delete this article?")) return;
    setError("");
    setSuccessMsg("");
    try {
      await deleteAdminArticle(id);
      setSuccessMsg("Article deleted successfully!");
      loadArticles();
      loadMetrics();
    } catch (err) {
      setError("Failed to delete article.");
    }
  };

  const handleToggleBreaking = async (id) => {
    setError("");
    setSuccessMsg("");
    try {
      const res = await toggleBreakingNews(id);
      setSuccessMsg(res.is_breaking ? "Article marked as BREAKING NEWS!" : "Removed breaking news status.");
      loadArticles();
    } catch (err) {
      setError("Failed to toggle breaking news status.");
    }
  };

  const handleCategoryChange = async (id, newCategory) => {
    setError("");
    setSuccessMsg("");
    try {
      await updateArticleCategory(id, newCategory);
      setSuccessMsg("Category updated successfully!");
      loadArticles();
    } catch (err) {
      setError(err.message || "Failed to update category.");
    }
  };

  // Queue Approval / Rejection Handlers
  const handleApproveQueue = async (queueId, isBreaking = false) => {
    setError("");
    setSuccessMsg("");
    try {
      await approveQueueArticle(queueId, { is_breaking: isBreaking });
      setSuccessMsg("Article approved and published!");
      loadQueue();
      loadArticles();
      loadMetrics();
    } catch (err) {
      setError("Failed to approve queue item.");
    }
  };

  const handleRejectQueue = async (queueId) => {
    setError("");
    setSuccessMsg("");
    try {
      await rejectQueueArticle(queueId);
      setSuccessMsg("Article rejected.");
      loadQueue();
    } catch (err) {
      setError("Failed to reject queue item.");
    }
  };

  // Editorial refresh trigger
  const handleEditorialRefresh = async () => {
    setRefreshRunning(true);
    setError("");
    setSuccessMsg("");
    try {
      const result = await triggerEditorialRefresh();
      if (result?.mock_mode) {
        setError(
          result.warning ||
            "Real Firestore is unavailable, so this refresh only touched local mock data."
        );
        setRefreshRunning(false);
        await handleRefresh();
        return;
      }
      setSuccessMsg(result?.message || "Editorial refresh started. Syncing stories...");
      setTimeout(() => {
        handleRefresh();
        setRefreshRunning(false);
      }, 5000); // Wait briefly for story changes to propagate.
    } catch (err) {
      setError(err.message || "Editorial refresh could not be started.");
      setRefreshRunning(false);
    }
  };

  const filteredArticles = articles.filter(art => {
    const title = (art.title || art.raw_title || "").toLowerCase();
    const summary = (art.summary || "").toLowerCase();
    const q = searchQuery.toLowerCase();
    return title.includes(q) || summary.includes(q);
  });

  return (
    <div className="mx-auto max-w-6xl px-4 py-8 sm:px-6 lg:px-8">
      {/* Admin Title Block */}
      <div className="mb-8 flex flex-col gap-4 border-b border-patrika-line pb-6 dark:border-ink-800 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <span className="rounded-full bg-blue-100 px-3 py-1 text-xs font-bold text-blue-800 dark:bg-blue-900/30 dark:text-blue-200">
            Admin Mode
          </span>
          <h1 className="font-editorial text-3xl font-black mt-2 text-patrika-ink dark:text-ink-50">
            Central News Control
          </h1>
          <p className="text-sm text-ink-600 dark:text-ink-300">
            Create publications, review incoming stories, and view editorial analytics.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <button
            onClick={handleRefresh}
            disabled={refreshing}
            className="flex items-center gap-2 rounded-lg border border-patrika-line bg-white px-4 py-2.5 text-sm font-bold text-ink-700 hover:border-patrika-blue hover:text-patrika-blue disabled:opacity-60 dark:border-ink-700 dark:bg-ink-900 dark:text-ink-100"
          >
            <RefreshCw className={`h-4 w-4 ${refreshing ? "animate-spin" : ""}`} />
            Refresh
          </button>
          <button
            onClick={handleEditorialRefresh}
            disabled={refreshRunning}
            className="flex items-center gap-2 rounded-lg bg-patrika-navy hover:bg-patrika-blue text-white px-4 py-2.5 text-sm font-bold shadow transition disabled:opacity-60"
          >
            <Sparkles className={`h-4 w-4 ${refreshRunning ? "animate-spin" : ""}`} />
            Refresh Stories
          </button>
        </div>
      </div>

      {/* Message banners */}
      {error && (
        <div className="mb-6 flex items-center gap-2 rounded-lg border border-red-300 bg-red-50 p-4 text-sm font-semibold text-red-900 dark:border-red-900/30 dark:bg-red-950/20 dark:text-red-300">
          <AlertTriangle className="h-5 w-5 text-red-600" />
          {error}
        </div>
      )}

      {successMsg && (
        <div className="mb-6 flex items-center gap-2 rounded-lg border border-emerald-300 bg-emerald-50 p-4 text-sm font-semibold text-emerald-950 dark:border-emerald-900/30 dark:bg-emerald-950/20 dark:text-emerald-300 animate-pulse">
          <CheckCircle2 className="h-5 w-5 text-emerald-600" />
          {successMsg}
        </div>
      )}

      {/* Tabs list */}
      <div className="mb-8 border-b border-patrika-line dark:border-ink-800">
        <nav className="flex gap-6 overflow-x-auto" aria-label="Tabs">
          {[
            { id: "news", label: "News Hub", icon: Layers },
            { id: "queue", label: `Review Queue (${queueItems.length})`, icon: Sparkles },
            { id: "archive", label: "News Archive", icon: Archive },
            { id: "analytics", label: "Editorial Analytics", icon: BarChart3 },
            { id: "sources", label: "Source Health", icon: Activity },
          ].map((tab) => {
            const Icon = tab.icon;
            const active = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                onClick={() => setActiveTab(tab.id)}
                className={`flex items-center gap-2 border-b-2 py-4 px-1 text-sm font-bold transition-all ${
                  active
                    ? "border-patrika-blue text-patrika-blue"
                    : "border-transparent text-ink-500 hover:border-patrika-line hover:text-ink-700 dark:hover:text-ink-200"
                }`}
              >
                <Icon className="h-4 w-4" />
                {tab.label}
              </button>
            );
          })}
        </nav>
      </div>

      {/* Tab Panels */}
      {loading ? (
        <div className="flex h-64 items-center justify-center">
          <RefreshCw className="h-8 w-8 animate-spin text-patrika-blue" />
        </div>
      ) : (
        <div>
          {activeTab === "news" && (
            <div className="space-y-6">
              <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
                <div className="flex-1">
                  <h2 className="text-lg font-bold text-patrika-ink dark:text-ink-50">Published Articles</h2>
                  <p className="text-xs text-ink-500 mt-1">Showing {filteredArticles.length} of {totalArticles} total articles</p>
                </div>
                <div className="flex flex-wrap items-center gap-3">
                  <input
                    type="text"
                    placeholder="Search articles..."
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    className="rounded-lg border border-patrika-line bg-transparent p-2 text-sm font-semibold text-patrika-ink focus:border-patrika-blue dark:border-ink-800 dark:text-ink-50 w-64"
                  />
                  <button
                    onClick={openCreateModal}
                    className="flex items-center gap-2 rounded-lg bg-patrika-blue hover:bg-indigo-700 text-white px-4 py-2 text-sm font-bold shadow"
                  >
                    <Plus className="h-4 w-4" />
                    Manual Post
                  </button>
                </div>
              </div>

              {filteredArticles.length === 0 ? (
                <div className="rounded-xl border border-dashed border-patrika-line p-8 text-center dark:border-ink-800">
                  <p className="text-ink-500">No articles found.</p>
                </div>
              ) : (
                <div className="space-y-4">
                  <div className="overflow-hidden rounded-xl border border-patrika-line bg-white shadow-sm dark:border-ink-800 dark:bg-ink-900">
                    <table className="min-w-full divide-y divide-patrika-line dark:divide-ink-800 text-left">
                      <thead className="bg-patrika-paper dark:bg-ink-950">
                        <tr>
                          <th className="px-6 py-3 text-xs font-bold uppercase tracking-wider text-ink-500">Title</th>
                          <th className="px-6 py-3 text-xs font-bold uppercase tracking-wider text-ink-500">Category</th>
                          <th className="px-6 py-3 text-xs font-bold uppercase tracking-wider text-ink-500">Published</th>
                          <th className="px-6 py-3 text-xs font-bold uppercase tracking-wider text-ink-500 text-right">Actions</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-patrika-line bg-white dark:divide-ink-800 dark:bg-ink-900">
                        {filteredArticles.map((art) => (
                          <tr key={art.id} className="hover:bg-slate-50 dark:hover:bg-ink-900/50">
                            <td className="px-6 py-4">
                              <div className="flex items-center gap-2">
                                {art.isBreaking && (
                                  <span className="rounded bg-red-600 px-1.5 py-0.5 text-[10px] font-extrabold uppercase text-white animate-pulse">
                                    Breaking
                                  </span>
                                )}
                                <span className="font-bold text-ink-800 dark:text-ink-100 line-clamp-1">{art.title}</span>
                              </div>
                              <span className="text-xs text-ink-500 line-clamp-1 mt-0.5">{art.summary}</span>
                            </td>
                            <td className="px-6 py-4 text-sm font-semibold text-ink-600 dark:text-ink-300">
                              <select
                                value={art.category || "General"}
                                onChange={(e) => handleCategoryChange(art.id, e.target.value)}
                                className="rounded border border-patrika-line bg-white p-1 text-xs font-semibold text-ink-600 dark:border-ink-800 dark:bg-ink-900 dark:text-ink-300 focus:outline-none focus:border-patrika-blue"
                              >
                                {CATEGORIES.filter(c => c.value !== "top" && c.value !== "breaking").map((cat) => (
                                  <option key={cat.value} value={cat.value}>{cat.label}</option>
                                ))}
                              </select>
                            </td>
                            <td className="px-6 py-4 text-xs text-ink-500">
                              {new Date(art.publishedAt).toLocaleDateString()}
                            </td>
                            <td className="px-6 py-4 text-right">
                              <div className="flex justify-end items-center gap-2">
                                <button
                                  onClick={() => handleToggleBreaking(art.id)}
                                  title={art.isBreaking ? "Remove Breaking" : "Make Breaking"}
                                  className={`rounded p-1.5 transition ${
                                    art.isBreaking 
                                      ? "bg-red-50 text-red-600 dark:bg-red-950/30 dark:text-red-400" 
                                      : "bg-ink-50 text-ink-500 hover:bg-red-50 hover:text-red-600 dark:bg-ink-800 dark:text-ink-300"
                                  }`}
                                >
                                  <Bell className="h-4 w-4" />
                                </button>
                                <button
                                  onClick={() => openEditModal(art)}
                                  className="rounded p-1.5 bg-ink-50 text-ink-600 hover:bg-blue-50 hover:text-blue-600 dark:bg-ink-800 dark:text-ink-300"
                                >
                                  <Edit className="h-4 w-4" />
                                </button>
                                <button
                                  onClick={() => handleDeleteArticle(art.id)}
                                  className="rounded p-1.5 bg-ink-50 text-ink-600 hover:bg-red-50 hover:text-red-600 dark:bg-ink-800 dark:text-ink-300"
                                >
                                  <Trash2 className="h-4 w-4" />
                                </button>
                              </div>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>

                  {/* Pagination Controls */}
                  <div className="flex items-center justify-between border-t border-patrika-line pt-4 dark:border-ink-800">
                    <button
                      disabled={currentPage === 1}
                      onClick={() => setCurrentPage(p => Math.max(1, p - 1))}
                      className="rounded border border-patrika-line bg-white px-3 py-1.5 text-xs font-bold text-ink-700 hover:bg-slate-50 disabled:opacity-50 dark:border-ink-800 dark:bg-ink-900 dark:text-ink-300"
                    >
                      Previous
                    </button>
                    <span className="text-xs font-semibold text-ink-500 dark:text-ink-400">
                      Page {currentPage} of {Math.ceil(totalArticles / 100)} ({totalArticles} total articles)
                    </span>
                    <button
                      disabled={currentPage * 100 >= totalArticles}
                      onClick={() => setCurrentPage(p => p + 1)}
                      className="rounded border border-patrika-line bg-white px-3 py-1.5 text-xs font-bold text-ink-700 hover:bg-slate-50 disabled:opacity-50 dark:border-ink-800 dark:bg-ink-900 dark:text-ink-300"
                    >
                      Next
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}

          {/* TAB: Review Queue */}
          {activeTab === "queue" && (
            <div className="space-y-6">
              <h2 className="text-lg font-bold text-patrika-ink dark:text-ink-50">Pending Story Reviews</h2>
              
              {queueItems.length === 0 ? (
                <div className="rounded-xl border border-dashed border-patrika-line p-12 text-center dark:border-ink-800">
                  <CheckCircle2 className="mx-auto h-12 w-12 text-emerald-500 mb-3" />
                  <h3 className="font-bold text-patrika-ink dark:text-ink-50">Review Queue Empty</h3>
                  <p className="text-sm text-ink-500 mt-1">All stories have been reviewed. Good work!</p>
                </div>
              ) : (
                <div className="grid gap-6">
                  {queueItems.map((item) => (
                    <div 
                      key={item.queueId} 
                      className="rounded-xl border border-patrika-line bg-white p-6 shadow-sm dark:border-ink-800 dark:bg-ink-900 space-y-4"
                    >
                      <div className="flex items-start justify-between gap-4">
                        <div>
                          <div className="flex flex-wrap gap-2 items-center">
                            <span className="rounded bg-indigo-50 px-2 py-0.5 text-xs font-bold text-indigo-700 dark:bg-indigo-900/30 dark:text-indigo-300">
                              Score: {item.article.qualityScore != null ? item.article.qualityScore.toFixed(1) : "Not scored"}
                            </span>
                            <span className="rounded bg-slate-100 px-2 py-0.5 text-xs font-bold text-slate-700 dark:bg-ink-800 dark:text-ink-300">
                              Source: {item.article.sourceName}
                            </span>
                            <span className="rounded bg-sky-50 px-2 py-0.5 text-xs font-bold text-sky-700 dark:bg-sky-900/30 dark:text-sky-300">
                              Category: {item.article.category}
                            </span>
                          </div>
                          <h3 className="font-editorial text-xl font-bold mt-2 text-patrika-ink dark:text-ink-50">
                            {item.article.title}
                          </h3>
                        </div>
                        {item.article.publishedAt && <span className="shrink-0 text-xs text-ink-400">
                          {new Date(item.article.publishedAt).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}
                        </span>}
                      </div>

                      {item.article.summary && <p className="text-sm text-ink-600 dark:text-ink-300 leading-relaxed border-l-2 border-slate-300 pl-3 dark:border-ink-700">
                        {item.article.summary}
                      </p>}

                      {item.article.content && (
                        <details className="text-xs text-ink-500 cursor-pointer">
                          <summary className="font-semibold text-patrika-blue hover:underline mb-2">View Full Translated Content</summary>
                          <div className="mt-2 p-3 bg-slate-50 dark:bg-ink-950 rounded border border-patrika-line dark:border-ink-800 leading-relaxed max-h-60 overflow-y-auto">
                            {item.article.content}
                          </div>
                        </details>
                      )}

                      <div className="flex flex-wrap justify-between items-center gap-4 pt-2 border-t border-patrika-line dark:border-ink-800">
                        {item.article.originalUrl ? <a
                          href={item.article.originalUrl} 
                          target="_blank" 
                          rel="noreferrer" 
                          className="text-xs text-patrika-blue hover:underline"
                        >
                          View Original Article &rarr;
                        </a> : <span className="text-xs text-ink-400">No source link available</span>}

                        <div className="grid w-full grid-cols-1 gap-2 min-[390px]:grid-cols-3 sm:flex sm:w-auto">
                          <button
                            onClick={() => handleRejectQueue(item.queueId)}
                            className="flex items-center gap-1.5 rounded-lg border border-red-200 bg-red-50/50 px-4 py-2 text-xs font-bold text-red-700 hover:bg-red-50 dark:border-red-950/20 dark:bg-red-950/10 dark:text-red-400"
                          >
                            <X className="h-3.5 w-3.5" />
                            Reject
                          </button>
                          <button
                            onClick={() => handleApproveQueue(item.queueId, true)}
                            className="flex items-center gap-1.5 rounded-lg border border-amber-300 bg-amber-50 px-4 py-2 text-xs font-bold text-amber-800 hover:bg-amber-100 dark:border-amber-900/30 dark:bg-amber-950/20 dark:text-amber-300"
                          >
                            <Bell className="h-3.5 w-3.5" />
                            Approve as Breaking
                          </button>
                          <button
                            onClick={() => handleApproveQueue(item.queueId, false)}
                            className="flex items-center gap-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 text-white px-4 py-2 text-xs font-bold shadow"
                          >
                            <Check className="h-3.5 w-3.5" />
                            Approve & Publish
                          </button>
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* TAB: Archive */}
          {activeTab === "archive" && (
            <div className="space-y-5">
              <div className="rounded-xl border border-patrika-line bg-white p-5 shadow-sm dark:border-ink-800 dark:bg-ink-900">
                <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
                  <div>
                    <h2 className="flex items-center gap-2 text-lg font-bold text-patrika-ink dark:text-ink-50">
                      <Archive className="h-5 w-5 text-patrika-blue" /> Older News Backup
                    </h2>
                    <p className="mt-1 text-sm text-ink-500">
                      Readers see today, yesterday, and the day before yesterday. Older stories are saved to GitHub before removal.
                    </p>
                    {archiveInfo?.cutoff && <p className="mt-2 text-xs font-bold text-ink-600 dark:text-ink-300">
                      Live-window start: {new Date(archiveInfo.cutoff).toLocaleString()}
                    </p>}
                  </div>
                  <button onClick={handleArchiveNow} disabled={archiveRunning || archiveInfo?.configured === false}
                    className="flex shrink-0 items-center justify-center gap-2 rounded-lg bg-patrika-navy px-4 py-2.5 text-sm font-bold text-white disabled:opacity-50">
                    <Archive className={`h-4 w-4 ${archiveRunning ? "animate-pulse" : ""}`} />
                    {archiveRunning ? "Archiving safely..." : "Archive older news now"}
                  </button>
                </div>
              </div>

              {archiveLoading ? (
                <div className="flex justify-center py-12"><RefreshCw className="h-7 w-7 animate-spin text-patrika-blue" /></div>
              ) : archiveInfo?.configured === false ? (
                <div className="rounded-xl border border-amber-300 bg-amber-50 p-5 text-sm font-semibold text-amber-900">
                  GitHub backup is not configured. Older news will remain in Firestore and will not be deleted.
                </div>
              ) : (
                <div className="overflow-hidden rounded-xl border border-patrika-line bg-white dark:border-ink-800 dark:bg-ink-900">
                  <div className="border-b border-patrika-line px-5 py-4 dark:border-ink-800">
                    <h3 className="font-bold text-patrika-ink dark:text-ink-50">Recent GitHub archives</h3>
                  </div>
                  {(archiveInfo?.archives || []).length ? (
                    <ul className="divide-y divide-patrika-line dark:divide-ink-800">
                      {archiveInfo.archives.slice(0, 20).map((item) => (
                        <li key={item.name} className="flex items-center justify-between gap-3 px-5 py-3 text-sm">
                          <span className="min-w-0 truncate font-semibold text-ink-700 dark:text-ink-200">{item.name}</span>
                          <a href={item.html_url} target="_blank" rel="noreferrer" className="shrink-0 font-bold text-patrika-blue hover:underline">Open in GitHub</a>
                        </li>
                      ))}
                    </ul>
                  ) : <p className="p-6 text-center text-sm text-ink-500">No older-news archive has been created yet.</p>}
                </div>
              )}
            </div>
          )}

          {/* TAB: Analytics */}
          {activeTab === "analytics" && (
            <div className="space-y-6">
              <h2 className="text-lg font-bold text-patrika-ink dark:text-ink-50">Editorial Operations Analytics</h2>
              
              {metrics ? (
                <div className="grid gap-6 sm:grid-cols-2 lg:grid-cols-3">
                  <div className="rounded-xl border border-patrika-line bg-white p-6 shadow-sm dark:border-ink-800 dark:bg-ink-900">
                    <span className="text-xs font-bold text-ink-500 uppercase tracking-widest">Total Refreshes</span>
                    <p className="text-4xl font-extrabold mt-2 text-patrika-ink dark:text-ink-50">{metrics.total_runs}</p>
                    <span className="text-xs text-indigo-600 dark:text-indigo-400 font-semibold block mt-1">
                      Scheduled refreshes
                    </span>
                  </div>

                  <div className="rounded-xl border border-patrika-line bg-white p-6 shadow-sm dark:border-ink-800 dark:bg-ink-900">
                    <span className="text-xs font-bold text-ink-500 uppercase tracking-widest">Success Rate</span>
                    <p className="text-4xl font-extrabold mt-2 text-emerald-600 dark:text-emerald-400">
                      {metrics.success_rate_percentage}%
                    </p>
                    <span className="text-xs text-ink-500 block mt-1">
                      {metrics.successful_runs} success, {metrics.failed_runs} failure
                    </span>
                  </div>

                  <td className="hidden"></td> {/* Alignment placeholder */}
                  <div className="rounded-xl border border-patrika-line bg-white p-6 shadow-sm dark:border-ink-800 dark:bg-ink-900">
                    <span className="text-xs font-bold text-ink-500 uppercase tracking-widest">Avg execution time</span>
                    <p className="text-4xl font-extrabold mt-2 text-patrika-ink dark:text-ink-50">
                      {(metrics.avg_execution_time_ms / 1000).toFixed(2)}s
                    </p>
                    <span className="text-xs text-ink-500 block mt-1">
                      Average refresh duration
                    </span>
                  </div>
                </div>
              ) : (
                <div className="rounded-xl border border-patrika-line p-8 text-center dark:border-ink-800">
                  <p className="text-ink-500">Analytics data is currently unavailable.</p>
                </div>
              )}
            </div>
          )}

          {/* TAB: Source Health */}
          {activeTab === "sources" && (
            <div className="space-y-6">
              <h2 className="text-lg font-bold text-patrika-ink dark:text-ink-50">Publication Sources</h2>
              
              {sourceHealth ? (
                <div className="space-y-4">
                  <div className="flex gap-4 items-center mb-2">
                    <span className="text-sm font-semibold text-ink-600 dark:text-ink-300">
                      Total: {sourceHealth.total}
                    </span>
                    <span className="rounded bg-emerald-100 text-emerald-800 dark:bg-emerald-950/20 dark:text-emerald-400 px-2 py-0.5 text-xs font-bold">
                      Active: {sourceHealth.active}
                    </span>
                    <span className="rounded bg-amber-100 text-amber-800 dark:bg-amber-950/20 dark:text-amber-400 px-2 py-0.5 text-xs font-bold">
                      Degraded: {sourceHealth.degraded}
                    </span>
                    <span className="rounded bg-red-100 text-red-800 dark:bg-red-950/20 dark:text-red-400 px-2 py-0.5 text-xs font-bold">
                      Disabled: {sourceHealth.disabled}
                    </span>
                  </div>

                  <div className="overflow-hidden rounded-xl border border-patrika-line bg-white shadow-sm dark:border-ink-800 dark:bg-ink-900">
                    <table className="min-w-full divide-y divide-patrika-line dark:divide-ink-800 text-left">
                      <thead className="bg-patrika-paper dark:bg-ink-950">
                        <tr>
                          <th className="px-6 py-3 text-xs font-bold uppercase tracking-wider text-ink-500">Source Name</th>
                          <th className="px-6 py-3 text-xs font-bold uppercase tracking-wider text-ink-500">Domain</th>
                          <th className="px-6 py-3 text-xs font-bold uppercase tracking-wider text-ink-500">Health</th>
                          <th className="px-6 py-3 text-xs font-bold uppercase tracking-wider text-ink-500">Consec. Failures</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-patrika-line bg-white dark:divide-ink-800 dark:bg-ink-900">
                        {sourceHealth.sources.map((src) => (
                          <tr key={src.id} className="hover:bg-slate-50 dark:hover:bg-ink-900/50">
                            <td className="px-6 py-4 font-bold text-ink-800 dark:text-ink-100">
                              {src.name}
                            </td>
                            <td className="px-6 py-4 text-sm text-ink-600 dark:text-ink-300">
                              {src.domain}
                            </td>
                            <td className="px-6 py-4 text-xs font-bold">
                              <span className={`rounded px-2.5 py-1 uppercase text-[10px] tracking-wide ${
                                src.health_status === "active" 
                                  ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-950/30 dark:text-emerald-400"
                                  : src.health_status === "degraded"
                                  ? "bg-amber-100 text-amber-800 dark:bg-amber-950/30 dark:text-amber-400"
                                  : "bg-red-100 text-red-800 dark:bg-red-950/30 dark:text-red-400"
                              }`}>
                                {src.health_status}
                              </span>
                            </td>
                            <td className="px-6 py-4 text-sm text-ink-500">
                              {src.consecutive_failures}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              ) : (
                <div className="rounded-xl border border-patrika-line p-8 text-center dark:border-ink-800">
                  <p className="text-ink-500">Source health metrics unavailable.</p>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* Editor Modal */}
      {isEditModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm p-4 overflow-y-auto">
          <div className="w-full max-w-2xl rounded-2xl bg-white dark:bg-ink-900 p-6 shadow-xl border border-patrika-line dark:border-ink-800 space-y-4 my-8 max-h-[90vh] overflow-y-auto">
            <div className="flex items-center justify-between border-b border-patrika-line pb-4 dark:border-ink-800">
              <h3 className="font-editorial text-2xl font-bold text-patrika-ink dark:text-ink-50">
                {currentArticle ? "Modify Article" : "Create Manual Post"}
              </h3>
              <button 
                onClick={() => setIsEditModalOpen(false)}
                className="rounded-full p-1 text-ink-400 hover:bg-slate-100 dark:hover:bg-ink-800"
              >
                <X className="h-6 w-6" />
              </button>
            </div>

            <form onSubmit={handleSaveArticle} className="space-y-4 text-left">
              <div className="space-y-1">
                <label className="text-xs font-bold uppercase text-ink-500">Title</label>
                <input
                  type="text"
                  required
                  minLength={3}
                  maxLength={300}
                  placeholder="Insert headlines..."
                  value={formTitle}
                  onChange={(e) => setFormTitle(e.target.value)}
                  className="w-full rounded-lg border border-patrika-line bg-transparent p-2.5 text-sm font-semibold text-patrika-ink focus:border-patrika-blue dark:border-ink-800 dark:text-ink-50"
                />
              </div>

              <div className="space-y-1">
                <label className="text-xs font-bold uppercase text-ink-500">Summary</label>
                <textarea
                  placeholder="Short brief of article..."
                  rows={2}
                  maxLength={1000}
                  value={formSummary}
                  onChange={(e) => setFormSummary(e.target.value)}
                  className="w-full rounded-lg border border-patrika-line bg-transparent p-2.5 text-sm text-patrika-ink focus:border-patrika-blue dark:border-ink-800 dark:text-ink-50"
                />
              </div>

              <div className="space-y-1">
                <label className="text-xs font-bold uppercase text-ink-500">Full Content</label>
                <textarea
                  placeholder="Full article content body..."
                  rows={5}
                  maxLength={50000}
                  value={formContent}
                  onChange={(e) => setFormContent(e.target.value)}
                  className="w-full rounded-lg border border-patrika-line bg-transparent p-2.5 text-sm text-patrika-ink focus:border-patrika-blue dark:border-ink-800 dark:text-ink-50"
                />
              </div>

              <div className="grid gap-4 sm:grid-cols-2">
                <div className="space-y-1">
                  <label className="text-xs font-bold uppercase text-ink-500">Category</label>
                  <select
                    value={formCategory}
                    onChange={(e) => setFormCategory(e.target.value)}
                    className="w-full rounded-lg border border-patrika-line bg-white p-2.5 text-sm font-semibold text-patrika-ink focus:border-patrika-blue dark:border-ink-800 dark:bg-ink-900 dark:text-ink-50"
                  >
                    {CATEGORIES.filter(c => c.value !== "top" && c.value !== "breaking").map((cat) => (
                      <option key={cat.value} value={cat.value}>{cat.label}</option>
                    ))}
                  </select>
                </div>

                <div className="space-y-1">
                  <label className="text-xs font-bold uppercase text-ink-500">Image URL</label>
                  <input
                    type="url"
                    placeholder="https://..."
                    value={formImageUrl}
                    onChange={(e) => setFormImageUrl(e.target.value)}
                    className="w-full rounded-lg border border-patrika-line bg-transparent p-2.5 text-sm text-patrika-ink focus:border-patrika-blue dark:border-ink-800 dark:text-ink-50"
                  />
                </div>
              </div>

              <div className="grid gap-4 sm:grid-cols-2">
                <div className="space-y-1">
                  <label className="text-xs font-bold uppercase text-ink-500">Source Agency</label>
                  <input
                    type="text"
                    required
                    maxLength={200}
                    value={formSourceName}
                    onChange={(e) => setFormSourceName(e.target.value)}
                    className="w-full rounded-lg border border-patrika-line bg-transparent p-2.5 text-sm text-patrika-ink focus:border-patrika-blue dark:border-ink-800 dark:text-ink-50"
                  />
                </div>

                <div className="space-y-1">
                  <label className="text-xs font-bold uppercase text-ink-500">Source Link</label>
                  <input
                    type="url"
                    placeholder="https://..."
                    value={formSourceUrl}
                    onChange={(e) => setFormSourceUrl(e.target.value)}
                    className="w-full rounded-lg border border-patrika-line bg-transparent p-2.5 text-sm text-patrika-ink focus:border-patrika-blue dark:border-ink-800 dark:text-ink-50"
                  />
                </div>
              </div>

              <div className="grid gap-4 sm:grid-cols-2">
                <div className="space-y-1">
                  <label className="text-xs font-bold uppercase text-ink-500">Tags (comma-separated)</label>
                  <input
                    type="text"
                    placeholder="karnataka, sports, local"
                    value={formTags}
                    onChange={(e) => setFormTags(e.target.value)}
                    className="w-full rounded-lg border border-patrika-line bg-transparent p-2.5 text-sm text-patrika-ink focus:border-patrika-blue dark:border-ink-800 dark:text-ink-50"
                  />
                </div>

                <div className="flex items-center gap-2 pt-6">
                  <input
                    type="checkbox"
                    id="isBreaking"
                    checked={formIsBreaking}
                    onChange={(e) => setFormIsBreaking(e.target.checked)}
                    className="h-4 w-4 rounded border-patrika-line text-patrika-blue focus:ring-patrika-blue dark:border-ink-800"
                  />
                  <label htmlFor="isBreaking" className="text-sm font-bold text-patrika-ink dark:text-ink-100">
                    Publish as Breaking News
                  </label>
                </div>
              </div>

              <div className="flex justify-end gap-3 border-t border-patrika-line pt-4 dark:border-ink-800">
                <button
                  type="button"
                  onClick={() => setIsEditModalOpen(false)}
                  className="rounded-lg border border-patrika-line bg-white px-5 py-2.5 text-sm font-bold text-ink-700 hover:border-patrika-blue hover:text-patrika-blue dark:border-ink-800 dark:bg-ink-950 dark:text-ink-200"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  className="flex items-center gap-2 rounded-lg bg-patrika-blue hover:bg-indigo-700 text-white px-5 py-2.5 text-sm font-bold shadow"
                >
                  <Save className="h-4 w-4" />
                  {currentArticle ? "Save Changes" : "Publish Now"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
