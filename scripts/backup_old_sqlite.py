import os
import sys
import json
import base64
import sqlite3
import logging
from datetime import datetime, timezone
import httpx

# Ensure project root is in path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import settings

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

def dict_factory(cursor, row):
    d = {}
    for idx, col in enumerate(cursor.description):
        d[col[0]] = row[idx]
    return d

def backup_sqlite_to_github():
    db_path = "news.db"
    if not os.path.exists(db_path):
        logger.error(f"SQLite database file {db_path} not found.")
        return False

    logger.info("Extracting SQLite database tables...")
    conn = sqlite3.connect(db_path)
    conn.row_factory = dict_factory
    cur = conn.cursor()

    tables = ["news_sources", "pipeline_runs", "news_articles", "review_queue", "scheduler_logs"]
    backup_data = {}

    for table in tables:
        try:
            cur.execute(f"SELECT * FROM {table}")
            backup_data[table] = cur.fetchall()
            logger.info(f"Extracted {len(backup_data[table])} rows from '{table}'.")
        except Exception as e:
            logger.error(f"Failed to read table '{table}': {e}")
            backup_data[table] = []

    conn.close()

    # Create timestamp
    now_str = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")

    # 1. Upload JSON data to GitHub
    json_filename = f"old_sqlite_backup_{now_str}.json"
    json_data = json.dumps(backup_data, default=str).encode('utf-8')
    json_encoded = base64.b64encode(json_data).decode('utf-8')
    
    # 2. Upload raw SQLite news.db binary to GitHub
    db_filename = f"old_news_{now_str}.db"
    with open(db_path, "rb") as f:
        db_data = f.read()
    db_encoded = base64.b64encode(db_data).decode('utf-8')

    repo = settings.github_backup_repo
    branch = settings.github_backup_branch or "main"
    
    headers = {
        "Authorization": f"Bearer {settings.github_backup_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }

    # Helper function to perform GitHub PUT request
    def upload_to_github(filename, encoded_content, file_desc):
        url = f"https://api.github.com/repos/{repo}/contents/backups/{filename}"
        payload = {
            "message": f"archive {file_desc}: {filename}",
            "content": encoded_content,
            "branch": branch
        }
        logger.info(f"Uploading {file_desc} to GitHub: {filename}...")
        resp = httpx.put(url, headers=headers, json=payload, timeout=60.0)
        if resp.status_code in (200, 201):
            file_url = resp.json().get("content", {}).get("html_url")
            logger.info(f"Uploaded {file_desc} successfully: {file_url}")
            return file_url
        else:
            logger.error(f"Failed to upload {file_desc}. Status: {resp.status_code}, Response: {resp.text}")
            resp.raise_for_status()

    # Perform uploads
    try:
        json_url = upload_to_github(json_filename, json_encoded, "SQLite JSON dump")
        db_url = upload_to_github(db_filename, db_encoded, "Raw news.db file")
        return json_url and db_url
    except Exception as e:
        logger.error(f"Upload to GitHub failed: {e}", exc_info=True)
        return False

def main():
    logger.info("Starting SQLite news.db archival process...")
    if not settings.github_backup_repo or not settings.github_backup_token:
        logger.error("GitHub backup repository or token not set in environment settings.")
        sys.exit(1)

    success = backup_sqlite_to_github()
    if success:
        logger.info("Backup completed successfully. Deleting local news.db...")
        try:
            os.remove("news.db")
            logger.info("Successfully deleted local news.db database.")
        except Exception as e:
            logger.error(f"Failed to delete news.db: {e}")
            sys.exit(1)
    else:
        logger.error("Backup failed. Leaving local news.db intact.")
        sys.exit(1)

if __name__ == '__main__':
    main()
