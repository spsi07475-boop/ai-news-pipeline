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

from app.services.backup import backup_firestore_to_drive

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

def main() -> None:
    logger.info("Starting manual Firestore backup...")
    try:
        backup_firestore_to_drive()
        logger.info("Backup script completed successfully.")
    except Exception as e:
        logger.error(f"Backup script failed: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()
