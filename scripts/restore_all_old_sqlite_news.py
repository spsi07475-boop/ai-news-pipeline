import os
import sys
import json
import logging
import httpx
from datetime import datetime, timezone

# Ensure project root is in path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import settings
from app.database import get_firestore_client

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

def get_latest_backup_file(repo, token):
    url = f"https://api.github.com/repos/{repo}/contents/backups"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }
    
    logger.info("Fetching backup list from GitHub...")
    resp = httpx.get(url, headers=headers, timeout=20.0)
    if resp.status_code != 200:
        logger.error(f"Failed to fetch backup list. Status: {resp.status_code}, Response: {resp.text}")
        return None
        
    files = resp.json()
    # Find JSON backup files matching 'old_sqlite_backup_'
    sqlite_backups = [f for f in files if f.get("name", "").startswith("old_sqlite_backup_") and f.get("name", "").endswith(".json")]
    sqlite_backups.sort(key=lambda x: x.get("name", ""), reverse=True)
    
    if sqlite_backups:
        return sqlite_backups[0]
    return None

def download_backup(download_url, token):
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github.v3.raw"
    }
    resp = httpx.get(download_url, headers=headers, timeout=60.0)
    if resp.status_code != 200:
        logger.error(f"Failed to download backup. Status: {resp.status_code}")
        return None
    return resp.json()

def main():
    repo = settings.github_backup_repo
    token = settings.github_backup_token
    
    if not repo or not token:
        logger.error("GitHub backup credentials not configured.")
        sys.exit(1)
        
    bf = get_latest_backup_file(repo, token)
    if not bf:
        logger.error("No old SQLite backup file found in GitHub backups directory.")
        sys.exit(1)
        
    logger.info(f"Downloading latest SQLite backup: {bf['name']}...")
    backup_data = download_backup(bf["download_url"], token)
    if not backup_data:
        logger.error("Failed to load backup data.")
        sys.exit(1)
        
    articles = backup_data.get("news_articles", [])
    logger.info(f"Loaded {len(articles)} articles from backup. Restoring to Firestore...")
    
    db = get_firestore_client()
    restored_count = 0
    
    # Batch writes if possible, or write individually. For 474 articles, writing in chunks of 100 is good,
    # but individual writes are fine for a simple one-off script.
    for art in articles:
        art_id = art.get("id") or art.get("article_id")
        if not art_id:
            continue
            
        art_id = str(art_id)
        
        # Parse datetimes
        datetime_fields = ["created_at", "updated_at", "published_at", "original_published_at"]
        for field in datetime_fields:
            val = art.get(field)
            if isinstance(val, str):
                try:
                    clean_val = val.replace("Z", "+00:00")
                    art[field] = datetime.fromisoformat(clean_val)
                except ValueError:
                    pass
        
        # Write to Firestore
        db.collection("news_articles").document(art_id).set(art)
        restored_count += 1
        if restored_count % 50 == 0:
            logger.info(f"Restored {restored_count}/{len(articles)} articles...")
            
    logger.info(f"Successfully restored {restored_count} articles to Firestore.")

if __name__ == '__main__':
    main()
