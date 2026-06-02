# Automated News Pipeline 🚀

A full-stack Python API that automates collecting, translating, summarizing, categorizing, and publishing news from multiple sources. It features an automated multi-stage ingestion pipeline and exposes both an Admin API and a Frontend-Ready Public API.

## Features

- **Multi-Source Collection**: Periodically fetches RSS feeds from Udayavani, Daijiworld, The Hindu, and Times of India.
- **Two-Layer Deduplication**: Discards duplicate URLs and near-duplicate content across sources using SHA-256 fingerprinting.
- **AI Processing**: 
  - Automatically translates non-English news (e.g., Kannada) to English.
  - Summarizes content into an original short note using **Gemma** (or OpenAI/Local algorithms).
  - Categorizes articles and extracts tags.
  - Evaluates article quality with an automated scoring heuristic.
- **Admin Review Queue**: All ingested articles go to a `ReviewQueue` awaiting admin approval.
- **Publishing & SEO**: Upon approval, the system generates an SEO-friendly URL slug, sets OpenGraph tags, and marks breaking news.
- **Frontend API**: Pagination, filtering, searching, and specific endpoints for homepage layout and categories.

## Architecture

1. **`NewsSource`**: Tracks active RSS/Atom feeds, their last fetched timestamps, and handles exponential backoff for failing sources.
2. **`NewsArticle`**: The main entity tracking content, from `draft` -> `pending_review` -> `published`. Stores images and SEO tags.
3. **`ReviewQueue`**: An inbox for human reviewers to approve or reject content.
4. **`PipelineRun`**: Audit logs containing statistics for each collection run.

## Setup & Running Locally

1. Create a virtual environment and install dependencies:
   ```bash
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   ```

2. Copy the `.env.example` to `.env` and fill in your keys (e.g. Gemma/Groq or OpenAI keys).

3. Run the development server:
   ```bash
   uvicorn app.main:app --reload
   ```

4. The API will be available at `http://localhost:8000`.
   - **Swagger UI**: [http://localhost:8000/docs](http://localhost:8000/docs)

The APScheduler will run the ingestion pipeline automatically every 15 minutes.

## API Endpoints

### Public News API (`/api/v1/news`)
- `GET /` - Paginated list of published articles.
- `GET /homepage` - Custom layout: Top 5 breaking news + 10 latest articles.
- `GET /breaking` - Paginated breaking news only.
- `GET /category/{category}` - Filter by category.
- `GET /search?q=keyword` - Search through titles and content.
- `GET /article/{slug}` - Fetch full article by SEO slug.

### Admin Dashboard API (`/api/v1/admin`)
- `GET /queue` - Get items awaiting approval.
- `POST /queue/{id}/approve` - Approve and publish an article (accepts `is_breaking` boolean).
- `POST /queue/{id}/reject` - Reject an article.
- `POST /queue/bulk-approve` - Bulk approve an array of article IDs.
- `POST /trigger` - Synchronously trigger the data collection pipeline.
- `GET /stats` - View fetched/failed/approved counts per news source.

## Production Maintenance

### Backup procedure

Create a SQL dump from the configured `DATABASE_URL`:

```bash
python scripts/backup_database.py --output backups/news_backup.sql
```

On Render PostgreSQL, ensure `pg_dump` is available in the runtime or run the same command from a machine with PostgreSQL client tools installed and the production `DATABASE_URL` exported.

### Restore procedure

For PostgreSQL, restore into an empty database with:

```bash
psql "$DATABASE_URL" < backups/news_backup.sql
```

For local SQLite backups created by the script, restore with:

```bash
sqlite3 news.db < backups/news_backup.sql
```

### Database cleanup

APScheduler runs a daily `database_cleanup` job. It deletes pipeline runs older than 90 days, review queue entries older than 180 days, and unpublished articles older than 180 days. Cleanup statistics are written to logs and `scheduler_logs`.

### Monitoring

Use `GET /api/v1/admin/database/health` to check database status, article count, queue count, last pipeline run, and database size estimate. RSS failures are tracked per source; sources with consecutive failures are reported as degraded, and a warning is logged when a source reaches five consecutive failures.

### Performance protection

Public and admin list endpoints use paginated defaults and cap page sizes to avoid accidental large table scans. Production indexes are created on article status/category/published timestamps, created timestamps, review queue article IDs, source names, and pipeline run timestamps.
