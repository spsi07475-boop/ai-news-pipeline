# Automated News Pipeline

A Python FastAPI service that automates collecting, translating, summarizing,
categorizing, reviewing, and publishing news from multiple RSS sources. The
pipeline stores data in Firebase Firestore and exposes both an Admin API and a
frontend-ready public news API.

## Features

- **Multi-source collection**: Fetches RSS feeds from Udayavani, Suvarna News, The Hindu, and Times of India.
- **Deduplication**: Prevents duplicate URLs and near-duplicate content with SHA-256 fingerprints.
- **AI processing**: Translates non-English articles, summarizes content, categorizes articles, extracts tags, and scores quality.
- **Admin review queue**: Ingested articles wait in `ReviewQueue` until approved or rejected.
- **Publishing and SEO**: Approval generates slugs, OpenGraph fields, canonical URLs, and breaking-news flags.
- **Public API**: Provides pagination, filtering, search, homepage layout, category feeds, and article detail endpoints.

## Architecture

1. `NewsSource`: RSS feed configuration, health tracking, retry backoff, and failure counters.
2. `NewsArticle`: Main article record from draft to pending review to published.
3. `ReviewQueue`: Human-review inbox for approve/reject workflows.
4. `PipelineRun`: Audit log for collection and processing statistics.
5. APScheduler: Runs pipeline, cleanup, and optional Google Drive backup jobs.
6. Firebase Firestore: Primary production database.

## Setup and Running Locally

1. Create a virtual environment and install dependencies:

   ```bash
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   ```

2. Copy `.env.example` to `.env` and fill in the values needed for your mode.

3. Run the development server:

   ```bash
   uvicorn app.main:app --reload
   ```

4. Open:
   - API: `http://localhost:8000`
   - Swagger UI: `http://localhost:8000/docs`

Set `ENABLE_SCHEDULER=false` for one-off local debugging.

## Production Configuration

When `APP_ENV=production`, startup validation fails unless:

- `DEBUG=false`
- if `ADMIN_AUTH_REQUIRED=true`, `API_KEY`, `ADMIN_USERNAME`, `ADMIN_PASSWORD`, and `ADMIN_SESSION_SECRET` are set
- `CORS_ORIGINS` contains explicit frontend origins, not `*`
- Firebase credentials are valid and Firestore is reachable
- selected AI providers have their required keys
- `COLLECTION_INTERVAL_MINUTES` is positive
- `LOG_PATH` is writable

The Admin APK uses a login page. Its initial credentials are `demo` / `demo123`;
change the password immediately from Admin Security. The app signs in through
`POST /api/v1/admin/auth/login` and sends the returned short-lived token as
`Authorization: Bearer <token>`.

The server-side `API_KEY` remains available only for private scripts, Swagger
testing, and emergency admin access. Do not put it in the APK or frontend code.

Keep all service-account JSON and provider keys outside the repository. Use
environment variables or your deployment platform's secret manager.

## Render Deployment

The included `render.yaml` is ready for a Render web service. It keeps normal
deployment settings in source control and marks private values as
Render-managed secrets.

For APK-only usage, `CORS_ORIGINS` should include Capacitor WebView origins:

```text
http://localhost,https://localhost,capacitor://localhost
```

When you publish a separate browser/PWA frontend, replace or extend that list
with the exact frontend domain.

Before the first deploy, verify and fill these Render environment variables:

- `FIREBASE_PROJECT_ID`
- `FIREBASE_CLIENT_EMAIL`
- `FIREBASE_PRIVATE_KEY`
- `TRANSLATION_PROVIDER` — default `google_free` (no API key required); set to `deepl` only with an active DeepL key
- `DEEPL_API_KEY` — required when `TRANSLATION_PROVIDER=deepl` (if Render logs show DeepL `403 Forbidden`, verify key/plan quota or switch `TRANSLATION_PROVIDER=google_free`)
- `GROQ_API_KEY` — required when `SUMMARIZER_PROVIDER=gemma` (if Render logs show Groq `401 Unauthorized`, rotate/update `GROQ_API_KEY` in the Render dashboard; local extractive fallback keeps the pipeline running in the meantime)
- `GITHUB_BACKUP_TOKEN`

Render should expose the API over HTTPS. After deployment, verify:

```text
HEAD /live -> 200 OK
GET  /health -> 200 OK
GET  /api/v1/news/ -> 200 OK
```

```text
https://<your-render-service>.onrender.com/live
https://<your-render-service>.onrender.com/health
https://<your-render-service>.onrender.com/api/v1/news/
```

Public news endpoints do not require credentials. Admin endpoints require a
valid short-lived admin session or the server-side emergency API key.

## APK App Integration

Use your Render HTTPS URL as the APK base URL:

```text
https://<your-render-service>.onrender.com
```

Recommended app calls:

```text
GET /api/v1/news/homepage
GET /api/v1/news/?page=1&page_size=20
GET /api/v1/news/breaking?page=1&page_size=20
GET /api/v1/news/category/technology?page=1&page_size=20
GET /api/v1/news/search?q=keyword&page=1&page_size=20
GET /api/v1/news/article/{slug}
```

Every successful public response is JSON. The list responses include `total`,
`page`, `page_size`, and `items`. Each article item includes `id`, `slug`,
`title`, `summary`, `category`, `tags`, `image_url`, `is_breaking`,
`source_name`, `source_domain`, `original_url`, and `published_at`.

For Android, set the app to call HTTPS URLs. The admin APK must use the login
flow; never send or bundle the server-side `API_KEY` from the APK.

## API Endpoints

### Public News API (`/api/v1/news`)

- `GET /` - Paginated list of published articles.
- `GET /homepage` - Top breaking news plus latest articles.

The live reader feed keeps a three-calendar-day window in `Asia/Kolkata`: today,
yesterday, and the day before yesterday. The daily maintenance job writes older
published stories to `archives/` in the configured GitHub backup repository and
only deletes them from Firestore after GitHub confirms the upload. Admins can
inspect or run this process from the News Archive tab.
- `GET /breaking` - Paginated breaking news.
- `GET /category/{category}` - Published articles by category.
- `GET /search?q=keyword` - Search titles, content, and summaries.
- `GET /article/{slug}` - Full article by SEO slug.

### Admin Dashboard API (`/api/v1/admin`)

- `GET /queue` - Items awaiting approval.
- `POST /queue/{id}/approve` - Approve and publish a review item.
- `POST /queue/{id}/reject` - Reject a review item.
- `POST /queue/bulk-approve` - Bulk approve by article IDs.
- `POST /trigger` - Trigger the pipeline synchronously.
- `GET /runs` - Recent pipeline runs.
- `GET /stats` - Latest per-source run stats.
- `GET /dashboard` - Aggregate run and source-health metrics.
- `GET /sources` - Source health details.
- `GET /scheduler/status` - Scheduler state and warnings.
- `GET /database/health` - Firestore health summary.

## Maintenance

### Backup

Create a Firestore JSON backup and upload it to GitHub:

```bash
python scripts/backup_database.py
```

By default, backups are configured for:

```text
spsi07475-boop/news-pipeline-backups
```

Set `GITHUB_BACKUP_TOKEN` in Render and local `.env`. The token must be able to
write repository contents. Backup files are written under `backups/` in that
repo. The scheduled backup job is registered when `GITHUB_BACKUP_REPO` and
`GITHUB_BACKUP_TOKEN` are present.

Google Drive backup remains supported as a fallback by setting both
`GOOGLE_DRIVE_FOLDER_ID` and `GOOGLE_DRIVE_CREDENTIALS_JSON`.

### Restore

Restore by importing the generated Firestore JSON backup into the target
Firebase project with an external script or Firebase tooling. Do not commit
backup files or service-account credentials.

### Cleanup

The daily `database_cleanup` job deletes old pipeline runs, old review queue
entries, and stale unpublished articles. Cleanup statistics are logged and
written to `scheduler_logs`.

### Firestore Enterprise Edition indexes

This service targets **Cloud Firestore Enterprise Edition** (`database_id="default"` in `app/database.py`), which creates **zero automatic single-field indexes** by default. Unindexed `where`, `in`, and `order_by` queries silently execute full-collection scans and bill Read units for every scanned document.

Index definitions for all 6 composite and 17 single-field queries are tracked in `firebase.json` and `firestore.indexes.json`:

1. **Verify the Firestore database ID** before deploying indexes:

   ```bash
   firebase firestore:databases:list
   ```

   Confirm whether your Enterprise database ID is `"default"` (matching `app/database.py`) or `"(default)"`, and update `"firestore.database"` in `firebase.json` if needed.

2. **Deploy indexes with Firebase CLI** and wait until all 23 indexes show `Enabled`:

   ```bash
   firebase deploy --only firestore:indexes
   firebase firestore:indexes --database=default
   ```

   Alternatively, you can create the composite and single-field indexes defined in `firestore.indexes.json` via `gcloud`:

   ```bash
   gcloud firestore indexes composite create --database=default --collection-group=<collection> --field-config=field-path=<field>,order=<ascending|descending>
   ```

### Dedup backfill (one-time)

Before enabling scheduled pipeline traffic after deploying indexes, run the one-time cursor-paginated backfill script so existing `news_articles` are indexed in `seen_articles` (by `dedup_key` and `url_hash`) and `content_fingerprints`:

```bash
python scripts/backfill_seen_articles.py
```

The script uses `order_by("__name__")` + `start_after` pagination, is idempotent, and writes `system_state/seen_articles_backfill` (`completed: true`) so `batch_check_seen_articles` and `content_already_seen` use O(1) document-ID lookups instead of scanning `news_articles`.
