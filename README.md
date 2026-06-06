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
- `API_KEY` is set to a real non-placeholder value
- `CORS_ORIGINS` contains explicit frontend origins, not `*`
- Firebase credentials are valid and Firestore is reachable
- selected AI providers have their required keys
- `COLLECTION_INTERVAL_MINUTES` is positive
- `LOG_PATH` is writable

Admin endpoints accept the admin key through either:

- `X-API-Key: <key>`
- `Authorization: Bearer <key>`

Keep all service-account JSON and provider keys outside the repository. Use
environment variables or your deployment platform's secret manager.

## API Endpoints

### Public News API (`/api/v1/news`)

- `GET /` - Paginated list of published articles.
- `GET /homepage` - Top breaking news plus latest articles.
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

Create a Firestore JSON backup and upload it to Google Drive:

```bash
python scripts/backup_database.py
```

Set both `GOOGLE_DRIVE_FOLDER_ID` and `GOOGLE_DRIVE_CREDENTIALS_JSON` before
running backups. The scheduled backup job is registered only when both values
are present.

### Restore

Restore by importing the generated Firestore JSON backup into the target
Firebase project with an external script or Firebase tooling. Do not commit
backup files or service-account credentials.

### Cleanup

The daily `database_cleanup` job deletes old pipeline runs, old review queue
entries, and stale unpublished articles. Cleanup statistics are logged and
written to `scheduler_logs`.

### Firestore indexes

Firestore may request composite indexes for combined `where` plus `order_by`
queries. In production, follow the Firebase console index-creation links if a
query returns an index error.
