"""
app/services/backup.py
─────────────────────────────────────────────────────────────────────
Google Drive Backup service.
"""

import json
import logging
from datetime import datetime, timezone
import io
import base64
import httpx
from typing import Optional

from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload

from app.config import settings
from app.database import get_firestore_client

logger = logging.getLogger(__name__)

SCOPES = ['https://www.googleapis.com/auth/drive.file', 'https://www.googleapis.com/auth/drive.metadata.readonly']
BACKUP_COLLECTIONS = ["news_articles", "news_sources", "review_queue", "pipeline_runs"]


def build_firestore_backup_payload() -> dict:
    """Create a JSON-serializable Firestore backup payload."""
    db = get_firestore_client()
    backup_data = {
        "_metadata": {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source": settings.app_name,
            "collections": BACKUP_COLLECTIONS,
        }
    }

    for col_name in BACKUP_COLLECTIONS:
        docs = list(db.collection(col_name).stream())
        backup_data[col_name] = [
            {
                "id": doc.id,
                **(doc.to_dict() or {}),
            }
            for doc in docs
        ]

    return backup_data

def get_drive_service():
    if not settings.google_drive_credentials_json:
        raise ValueError("Google Drive credentials not set in environment.")
    
    cred_info = json.loads(settings.google_drive_credentials_json)
    creds = Credentials.from_service_account_info(cred_info, scopes=SCOPES)
    service = build('drive', 'v3', credentials=creds)
    return service

def backup_firestore_to_drive():
    logger.info("Starting Firestore backup to Google Drive...")
    
    if not settings.google_drive_folder_id:
        logger.error("Google Drive folder ID not set.")
        return
        
    try:
        drive_service = get_drive_service()
        backup_data = build_firestore_backup_payload()
        json_data = json.dumps(backup_data, default=str).encode('utf-8')
        
        now_str = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        filename = f"firestore_backup_{now_str}.json"
        
        file_metadata = {
            'name': filename,
            'parents': [settings.google_drive_folder_id]
        }
        
        media = MediaIoBaseUpload(io.BytesIO(json_data), mimetype='application/json', resumable=True)
        
        file = drive_service.files().create(body=file_metadata, media_body=media, fields='id').execute()
        logger.info(f"Backup uploaded to Google Drive. File ID: {file.get('id')}")
        
        # Cleanup old backups (keep last 30)
        query = f"'{settings.google_drive_folder_id}' in parents and name contains 'firestore_backup_' and trashed = false"
        results = drive_service.files().list(q=query, orderBy="createdTime desc", fields="files(id, name, createdTime)").execute()
        files = results.get('files', [])
        
        if len(files) > 30:
            files_to_delete = files[30:]
            for f in files_to_delete:
                drive_service.files().delete(fileId=f.get('id')).execute()
                logger.info(f"Deleted old backup: {f.get('name')}")
                
    except Exception as e:
        logger.error(f"Backup failed: {e}", exc_info=True)
        raise


def backup_firestore_to_github() -> Optional[str]:
    """Uploads a Firestore database backup JSON to a private GitHub repository."""
    logger.info("Starting Firestore backup to GitHub...")
    
    if not settings.github_backup_repo or not settings.github_backup_token:
        logger.error("GitHub backup repository or token not set.")
        return None
        
    try:
        backup_data = build_firestore_backup_payload()
        json_data = json.dumps(backup_data, default=str).encode('utf-8')
        encoded_content = base64.b64encode(json_data).decode('utf-8')
        
        now_str = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        filename = f"firestore_backup_{now_str}.json"
        
        # GitHub API Put content
        repo = settings.github_backup_repo
        branch = settings.github_backup_branch or "main"
        url = f"https://api.github.com/repos/{repo}/contents/backups/{filename}"
        
        headers = {
            "Authorization": f"Bearer {settings.github_backup_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28"
        }
        
        payload = {
            "message": f"database backup: {filename}",
            "content": encoded_content,
            "branch": branch
        }
        
        resp = httpx.put(url, headers=headers, json=payload, timeout=30.0)
        
        if resp.status_code in (200, 201):
            file_url = resp.json().get("content", {}).get("html_url")
            logger.info(f"Backup uploaded to GitHub successfully: {file_url}")
            return file_url
        else:
            logger.error(f"Failed to upload backup to GitHub. Status: {resp.status_code}, Response: {resp.text}")
            resp.raise_for_status()
            
    except Exception as e:
        logger.error(f"GitHub backup failed: {e}", exc_info=True)
        raise
