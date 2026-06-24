import os
import sys
import json
import base64
import logging
import httpx
from datetime import datetime, timezone

# Ensure project root is in path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import settings
from app.database import get_firestore_client

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

def get_backups_list(repo, token):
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
        return []
    
    files = resp.json()
    # Filter JSON backup files and sort them descending by name/timestamp
    backup_files = [f for f in files if f.get("name", "").endswith(".json") and f.get("type") == "file"]
    backup_files.sort(key=lambda x: x.get("name", ""), reverse=True)
    return backup_files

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

def search_article_in_backup(backup_data, search_term):
    articles = backup_data.get("news_articles", [])
    matches = []
    search_term_lower = search_term.lower()
    
    for art in articles:
        # Match by ID, original url, slug, or title
        art_id = str(art.get("id") or art.get("article_id") or "").lower()
        title = str(art.get("title_en") or art.get("raw_title") or "").lower()
        url = str(art.get("original_url") or "").lower()
        slug = str(art.get("slug") or "").lower()
        
        if (search_term_lower == art_id or
            search_term_lower in title or
            search_term_lower in url or
            search_term_lower in slug):
            matches.append(art)
            
    return matches

def main():
    if len(sys.argv) < 2:
        print("Usage: python scripts/restore_article.py <search_term>")
        print("Example: python scripts/restore_article.py 'some title snippet'")
        print("Example: python scripts/restore_article.py 'article-id-xyz'")
        sys.exit(1)
        
    search_term = sys.argv[1]
    
    repo = settings.github_backup_repo
    token = settings.github_backup_token
    
    if not repo or not token:
        logger.error("GitHub backup repository or token not set in environment settings.")
        sys.exit(1)
        
    backup_files = get_backups_list(repo, token)
    if not backup_files:
        logger.error("No backups found in the GitHub repository.")
        sys.exit(1)
        
    logger.info(f"Found {len(backup_files)} backup files. Searching for matches for: '{search_term}'...")
    
    found_matches = []
    seen_ids = set()
    
    for bf in backup_files:
        logger.info(f"Scanning backup file: {bf['name']}...")
        backup_data = download_backup(bf["download_url"], token)
        if not backup_data:
            continue
            
        matches = search_article_in_backup(backup_data, search_term)
        for m in matches:
            art_id = m.get("id") or m.get("article_id")
            if art_id and art_id not in seen_ids:
                seen_ids.add(art_id)
                # Keep track of which backup file it came from
                m["_backup_source"] = bf["name"]
                found_matches.append(m)
                
        # Limit to first few unique matches to avoid downloading the entire history if not needed
        if len(found_matches) >= 5:
            break
            
    if not found_matches:
        print(f"\nNo articles matching '{search_term}' found in the latest backups.")
        sys.exit(0)
        
    print(f"\nFound {len(found_matches)} unique matching article(s) in backups:")
    for idx, art in enumerate(found_matches):
        title = art.get("title_en") or art.get("raw_title") or "Untitled"
        art_id = art.get("id") or art.get("article_id") or "NoID"
        category = art.get("category") or "General"
        pub_at = art.get("published_at") or "Not Published"
        source_file = art.get("_backup_source")
        print(f"\n[{idx + 1}] ID: {art_id}")
        print(f"    Title: {title}")
        print(f"    Category: {category}")
        print(f"    Published At: {pub_at}")
        print(f"    Backup Source File: {source_file}")
        
    # If single match, restore automatically or ask
    selection = 0
    if len(found_matches) == 1:
        choice = input("\nDo you want to restore this article? (y/n): ").strip().lower()
        if choice == 'y':
            selection = 1
    else:
        choice = input("\nEnter the number of the article you want to restore (or 'c' to cancel): ").strip()
        if choice.isdigit() and 1 <= int(choice) <= len(found_matches):
            selection = int(choice)
            
    if selection > 0:
        selected_art = found_matches[selection - 1]
        # Clean internal metadata we added for display
        selected_art.pop("_backup_source", None)
        
        art_id = selected_art.get("id") or selected_art.get("article_id")
        if art_id is None:
            logger.error("Selected article does not have a valid ID.")
            sys.exit(1)
        art_id = str(art_id)
            
        # Parse datetimes back to proper formats if stringified in backup
        datetime_fields = ["created_at", "updated_at", "published_at", "original_published_at"]
        for field in datetime_fields:
            val = selected_art.get(field)
            if isinstance(val, str):
                try:
                    # Remove trailing Z if present and parse
                    clean_val = val.replace("Z", "+00:00")
                    # Try isoformat parsing
                    selected_art[field] = datetime.fromisoformat(clean_val)
                except ValueError:
                    pass
                    
        # Ensure status is PUBLISHED so it shows up on the website
        selected_art["status"] = "published"
        
        db = get_firestore_client()
        logger.info(f"Restoring article ID: {art_id} to Firestore...")
        
        # Write back to Firestore news_articles
        db.collection("news_articles").document(art_id).set(selected_art)
        logger.info("Article restored successfully! It is now active and visible on the website again.")
    else:
        print("Restoration cancelled.")

if __name__ == '__main__':
    main()
