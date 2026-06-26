"""
Add local/regional Kannada news RSS sources to the Firestore database.

Usage:
    python scripts/add_local_kannada_sources.py
"""

from __future__ import annotations

import logging
import os
import sys

# Ensure the root of the project is in PYTHONPATH
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.database import get_firestore_client
from app.models import NewsSource

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

LOCAL_SOURCES = [
    {
        "name": "Oneindia Bengaluru",
        "domain": "kannada.oneindia.com",
        "feed_url": "https://kannada.oneindia.com/rss/feeds/kannada-bengaluru-fb.xml",
    },
    {
        "name": "Oneindia Mangaluru",
        "domain": "kannada.oneindia.com",
        "feed_url": "https://kannada.oneindia.com/rss/feeds/kannada-mangaluru-fb.xml",
    },
    {
        "name": "Oneindia Mysuru",
        "domain": "kannada.oneindia.com",
        "feed_url": "https://kannada.oneindia.com/rss/feeds/kannada-mysuru-fb.xml",
    },
    {
        "name": "Oneindia Hubli-Dharwad",
        "domain": "kannada.oneindia.com",
        "feed_url": "https://kannada.oneindia.com/rss/feeds/kannada-dharwad-fb.xml",
    },
    {
        "name": "Oneindia Shivamogga",
        "domain": "kannada.oneindia.com",
        "feed_url": "https://kannada.oneindia.com/rss/feeds/kannada-shivamogga-fb.xml",
    },
    {
        "name": "Oneindia Tumakuru",
        "domain": "kannada.oneindia.com",
        "feed_url": "https://kannada.oneindia.com/rss/feeds/kannada-tumakuru-fb.xml",
    },
    {
        "name": "Oneindia Belagavi",
        "domain": "kannada.oneindia.com",
        "feed_url": "https://kannada.oneindia.com/rss/feeds/kannada-belagavi-fb.xml",
    },
    {
        "name": "Oneindia Madikeri",
        "domain": "kannada.oneindia.com",
        "feed_url": "https://kannada.oneindia.com/rss/feeds/kannada-madikeri-fb.xml",
    },
    {
        "name": "Oneindia Bidar",
        "domain": "kannada.oneindia.com",
        "feed_url": "https://kannada.oneindia.com/rss/feeds/kannada-bidar-fb.xml",
    },
]

def main() -> None:
    logger.info("Initializing Firestore client...")
    try:
        db = get_firestore_client()
        sources_ref = db.collection("news_sources")
        
        # Get existing sources to check for duplicates
        existing_docs = sources_ref.stream()
        existing_feed_urls = set()
        for doc in existing_docs:
            data = doc.to_dict()
            if data and "feed_url" in data:
                existing_feed_urls.add(data["feed_url"].strip())

        logger.info(f"Found {len(existing_feed_urls)} existing sources in Firestore.")

        added_count = 0
        for src_data in LOCAL_SOURCES:
            feed_url = src_data["feed_url"].strip()
            if feed_url in existing_feed_urls:
                logger.info(f"Source '{src_data['name']}' already exists. Skipping.")
                continue

            doc_ref = sources_ref.document()
            source = NewsSource(
                id=doc_ref.id,
                name=src_data["name"],
                domain=src_data["domain"],
                feed_url=feed_url,
                is_active=True
            )
            doc_ref.set(source.model_dump(exclude={"id"}))
            logger.info(f"Added source: {src_data['name']} ({feed_url})")
            added_count += 1

        logger.info(f"Successfully added {added_count} new local Kannada news sources to your database!")
    except Exception as e:
        logger.error(f"Error seeding local sources: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()
