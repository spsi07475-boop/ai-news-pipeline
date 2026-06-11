import os
import sys
import logging
import json
from google.cloud import firestore
from dotenv import load_dotenv

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

load_dotenv()

from app.database import get_firestore_client
from app.main import app
from app.models import NewsSource, NewsArticle, ReviewQueue, PipelineRun
from app.services.firestore_utils import model_from_doc
from fastapi.testclient import TestClient

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Use test client
client = TestClient(app)
API_HEADERS = {"X-API-Key": os.getenv("API_KEY", "")} if os.getenv("API_KEY") else {}

def run_validation():
    print("\n--- 1. Database & End-to-End Pipeline Execution ---")
    
    # Trigger pipeline
    print("Triggering pipeline...")
    response = client.post("/api/v1/admin/trigger", headers=API_HEADERS)
    if response.status_code not in (200, 202):
        print(f"Failed to trigger pipeline: {response.text}")
    else:
        print("Pipeline triggered successfully.")

    # Check Admin Queue
    print("Checking admin queue...")
    queue_resp = client.get("/api/v1/admin/queue", headers=API_HEADERS)
    queue_data = queue_resp.json()
    total_queue = queue_data.get("total", 0)
    print(f"Items in ReviewQueue: {total_queue}")
    
    if total_queue > 0:
        # Approve first item as breaking news
        item_1 = queue_data["items"][0]
        print(f"Approving item {item_1['id']} as breaking news...")
        client.post(
            f"/api/v1/admin/queue/{item_1['id']}/approve",
            json={"is_breaking": True, "notes": "E2E testing"},
            headers=API_HEADERS,
        )
        
        # Approve second item if exists as normal news
        if total_queue > 1:
            item_2 = queue_data["items"][1]
            print(f"Approving item {item_2['id']} as normal news...")
            client.post(
                f"/api/v1/admin/queue/{item_2['id']}/approve",
                json={"is_breaking": False},
                headers=API_HEADERS,
            )
    
    print("\n--- 2. Database Counts ---")
    from app.database import get_firestore_client
    db = get_firestore_client()
    
    sources_count = len(list(db.collection("news_sources").stream()))
    articles_count = len(list(db.collection("news_articles").stream()))
    queue_count = len(list(db.collection("review_queue").stream()))
    runs_count = len(list(db.collection("pipeline_runs").stream()))
    print(f"NewsSources: {sources_count}")
    print(f"NewsArticles: {articles_count}")
    print(f"ReviewQueue (total entries): {queue_count}")
    print(f"PipelineRuns: {runs_count}")
    
    pub_docs = list(db.collection("news_articles")\
        .where(filter=firestore.FieldFilter("status", "==", "published"))\
        .limit(1).stream())
    published_article = model_from_doc(NewsArticle, pub_docs[0]) if pub_docs else None
    test_slug = published_article.slug if published_article else None
    test_category = published_article.category if published_article else "Technology"

    print("\n--- 3. Testing Public Endpoints ---")
    
    endpoints_to_test = [
        ("Homepage", "/api/v1/news/homepage"),
        ("All News (Paginated)", "/api/v1/news/"),
        ("Breaking News", "/api/v1/news/breaking"),
        ("Category News", f"/api/v1/news/category/{test_category}"),
        ("Search News", "/api/v1/news/search?q=the"),
    ]
    
    if test_slug:
        endpoints_to_test.append(("Article by Slug", f"/api/v1/news/article/{test_slug}"))
    else:
        print("WARNING: No published articles found. Slug endpoint cannot be tested properly.")
        
    for name, url in endpoints_to_test:
        resp = client.get(url)
        status_code = resp.status_code
        try:
            data = resp.json()
            if isinstance(data, dict) and "items" in data:
                count = len(data["items"])
                print(f"[ {status_code} ] {name:<25} | Returned {count} items.")
            elif isinstance(data, dict) and "latest" in data:
                count = len(data.get("latest", [])) + len(data.get("breaking", []))
                print(f"[ {status_code} ] {name:<25} | Returned {count} items (homepage layout).")
            else:
                print(f"[ {status_code} ] {name:<25} | Success (Single item)")
        except Exception as e:
            print(f"[ {status_code} ] {name:<25} | Failed to parse JSON: {e}")

if __name__ == "__main__":
    run_validation()
