"""
Export the configured database to Google Drive (Firestore backup).

Usage:
    python scripts/backup_database.py
"""

from __future__ import annotations

import logging
import os
import sys

# Ensure the root of the project is in PYTHONPATH
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services.backup import backup_firestore_to_drive, backup_firestore_to_github
from app.config import settings

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

def main() -> None:
    logger.info("Starting manual Firestore backup...")
    try:
        if settings.github_backup_repo and settings.github_backup_token:
            url = backup_firestore_to_github()
            logger.info(f"Backup pushed to GitHub successfully: {url}")
        elif settings.google_drive_folder_id and settings.google_drive_credentials_json:
            backup_firestore_to_drive()
            logger.info("Backup uploaded to Google Drive successfully.")
        else:
            logger.error("No backup provider configured in .env settings.")
            sys.exit(1)
        logger.info("Backup script completed successfully.")
    except Exception as e:
        logger.error(f"Backup script failed: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()
