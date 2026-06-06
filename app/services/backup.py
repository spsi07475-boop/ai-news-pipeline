"""
app/services/backup.py
─────────────────────────────────────────────────────────────────────
Google Drive Backup service.
"""

import json
import logging
from datetime import datetime, timezone
import io

from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload

from app.config import settings
from app.database import get_firestore_client

logger = logging.getLogger(__name__)

SCOPES = ['https://www.googleapis.com/auth/drive.file', 'https://www.googleapis.com/auth/drive.metadata.readonly']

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
        db = get_firestore_client()
        
        # Collections to backup
        collections = ["news_articles", "news_sources", "review_queue", "pipeline_runs"]
        backup_data = {}
        
        for col_name in collections:
            docs = list(db.collection(col_name).stream())
            backup_data[col_name] = [doc.to_dict() for doc in docs]
            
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
