"""
app/services/backup.py
─────────────────────────────────────────────────────────────────────
Google Drive Backup service.
"""

import json
import gzip
import logging
from datetime import datetime, timezone
import io
import base64
import httpx
import time
from collections import defaultdict
from typing import Optional

from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload

from app.config import settings
from app.database import get_firestore_client

logger = logging.getLogger(__name__)

SCOPES = ['https://www.googleapis.com/auth/drive.file', 'https://www.googleapis.com/auth/drive.metadata.readonly']
BACKUP_COLLECTIONS = ["news_articles", "news_sources", "review_queue", "pipeline_runs"]


def _github_request(method: str, url: str, **kwargs) -> httpx.Response:
    """Retry temporary GitHub/network failures with short exponential backoff."""
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            request = httpx.put if method == "PUT" else httpx.get
            response = request(url, **kwargs)
            if response.status_code not in (408, 429, 500, 502, 503, 504):
                return response
            last_error = RuntimeError(f"GitHub returned {response.status_code}")
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            last_error = exc
        if attempt < 2:
            time.sleep(0.25 * (2 ** attempt))
    raise RuntimeError("GitHub backup failed after 3 attempts") from last_error


def _upload_json_to_github(
    payload_data: dict,
    *,
    path: str,
    message: str,
    sha: str | None = None,
    compress: bool = False,
) -> Optional[str]:
    if not settings.github_backup_repo or not settings.github_backup_token:
        raise ValueError("GitHub backup repository or token not set.")

    raw_bytes = json.dumps(payload_data, default=str, indent=2, ensure_ascii=False).encode("utf-8")
    if compress:
        raw_bytes = gzip.compress(raw_bytes, compresslevel=9)
    encoded_content = base64.b64encode(raw_bytes).decode("utf-8")
    repo = settings.github_backup_repo
    branch = settings.github_backup_branch or "main"
    url = f"https://api.github.com/repos/{repo}/contents/{path}"
    headers = {
        "Authorization": f"Bearer {settings.github_backup_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    body = {"message": message, "content": encoded_content, "branch": branch}
    if sha:
        body["sha"] = sha
    response = _github_request(
        "PUT",
        url,
        headers=headers,
        json=body,
        timeout=30.0,
    )
    if response.status_code not in (200, 201):
        response.raise_for_status()
    return response.json().get("content", {}).get("html_url")


def archive_articles_to_github(articles: list[dict], *, cutoff: datetime) -> Optional[str]:
    """Upsert deduplicated monthly archives so retries never repeat an article."""
    if not articles:
        return None
    now = datetime.now(timezone.utc)
    groups: dict[str, list[dict]] = defaultdict(list)
    for article in articles:
        value = article.get("original_published_at") or article.get("published_at") or article.get("created_at")
        try:
            parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            bucket = parsed.strftime("%Y-%m")
        except (TypeError, ValueError):
            bucket = "unknown-date"
        groups[bucket].append(article)

    repo = settings.github_backup_repo
    branch = settings.github_backup_branch or "main"
    headers = {
        "Authorization": f"Bearer {settings.github_backup_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    last_url = None
    for bucket, new_articles in sorted(groups.items()):
        path = f"archives/news_{bucket}.json"
        api_url = f"https://api.github.com/repos/{repo}/contents/{path}"
        existing: list[dict] = []
        sha = None
        current_url = None
        response = _github_request("GET", api_url, headers=headers, params={"ref": branch}, timeout=15.0)
        if response.status_code == 200:
            remote = response.json()
            sha = remote.get("sha")
            current_url = remote.get("html_url")
            try:
                raw_content = remote.get("content", "")
                if raw_content:
                    decoded_bytes = base64.b64decode(raw_content)
                elif remote.get("download_url"):
                    from urllib.parse import urlparse
                    parsed_dl = urlparse(str(remote["download_url"]))
                    if parsed_dl.scheme != "https" or (parsed_dl.hostname or "").lower() not in {
                        "raw.githubusercontent.com",
                        "api.github.com",
                    }:
                        raise ValueError("Untrusted GitHub archive download URL host.")
                    dl = _github_request("GET", remote["download_url"], headers=headers, timeout=30.0)
                    dl.raise_for_status()
                    if len(dl.content) > 20 * 1024 * 1024:
                        raise ValueError("Archive file exceeds maximum allowed size (20 MB).")
                    decoded_bytes = dl.content
                else:
                    raise ValueError("Missing content and download_url")
                decoded = json.loads(decoded_bytes.decode("utf-8"))
                existing = decoded.get("news_articles", [])
            except (ValueError, UnicodeDecodeError):
                raise RuntimeError(f"Existing archive {path} is invalid; refusing to overwrite it.")
        elif response.status_code != 404:
            response.raise_for_status()

        by_id = {str(item.get("id")): item for item in existing if item.get("id")}
        before = len(by_id)
        for item in new_articles:
            if item.get("id"):
                by_id[str(item["id"])] = item
        if len(by_id) == before and current_url:
            last_url = current_url
            continue

        merged = list(by_id.values())
        payload = {
            "_metadata": {
                "updated_at": now.isoformat(),
                "live_window_cutoff": cutoff.isoformat(),
                "article_count": len(merged),
                "source": settings.app_name,
                "deduplication_key": "article.id",
            },
            "news_articles": merged,
        }
        last_url = _upload_json_to_github(
            payload,
            path=path,
            message=f"archive {len(new_articles)} older news articles into {bucket}",
            sha=sha,
        )
    return last_url


BACKUP_MAX_DOCS_PER_COLLECTION = 250
BACKUP_ORDER_FIELDS = {
    "news_articles": "created_at",
    "review_queue": "created_at",
    "pipeline_runs": "started_at",
}


def _iter_exception_chain(exc: BaseException):
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        yield cur
        cur = cur.__cause__ or cur.__context__


def _is_index_precondition_error(exc: Exception) -> bool:
    """Return True ONLY for missing-index FailedPrecondition errors, never 429/quota/timeouts."""
    try:
        from google.api_core import exceptions as gcp_exceptions
        non_index_types = (gcp_exceptions.ResourceExhausted, gcp_exceptions.DeadlineExceeded)
        index_type = gcp_exceptions.FailedPrecondition
    except Exception:
        non_index_types = ()
        index_type = None

    for item in _iter_exception_chain(exc):
        if isinstance(item, TimeoutError) or (non_index_types and isinstance(item, non_index_types)):
            return False
        name = item.__class__.__name__.lower()
        msg = str(item).lower()
        if (
            "resourceexhausted" in name
            or "deadlineexceeded" in name
            or "timeouterror" in name
            or "429" in msg
            or "quota" in msg
            or "resource_exhausted" in msg
            or "timeout" in msg
            or "timed out" in msg
        ):
            return False

    for item in _iter_exception_chain(exc):
        if index_type is not None and isinstance(item, index_type):
            return True
        name = item.__class__.__name__.lower()
        msg = str(item).lower()
        if "failedprecondition" in name or "failed_precondition" in msg or "index" in msg:
            return True

    return False


def _validate_backup_payload(backup_data: object) -> dict:
    """Validate that backup_data is complete before attempting any remote upload."""
    if not isinstance(backup_data, dict):
        raise ValueError("Invalid backup payload: expected dict.")
    metadata = backup_data.get("_metadata")
    if not isinstance(metadata, dict) or not isinstance(metadata.get("collections"), list):
        raise ValueError("Invalid backup payload: missing _metadata.")
    for col_name in BACKUP_COLLECTIONS:
        if not isinstance(backup_data.get(col_name), list):
            raise ValueError(f"Invalid backup payload: missing collection '{col_name}'.")
    return backup_data


def build_firestore_backup_payload(max_docs_per_collection: int = BACKUP_MAX_DOCS_PER_COLLECTION) -> dict:
    """Create a bounded JSON-serializable Firestore backup payload (newest first)."""
    from google.cloud import firestore as gc_firestore

    db = get_firestore_client()
    backup_data = {
        "_metadata": {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source": settings.app_name,
            "collections": BACKUP_COLLECTIONS,
            "max_docs_per_collection": max_docs_per_collection,
        }
    }

    for col_name in BACKUP_COLLECTIONS:
        order_field = BACKUP_ORDER_FIELDS.get(col_name)
        if order_field:
            try:
                docs = list(
                    db.collection(col_name)
                    .order_by(order_field, direction=gc_firestore.Query.DESCENDING)
                    .limit(max_docs_per_collection)
                    .stream()
                )
            except Exception as exc:
                if not _is_index_precondition_error(exc):
                    raise
                logger.warning(
                    "Ordered backup query failed for %s (%s); falling back to bounded query.",
                    col_name,
                    exc,
                )
                docs = list(db.collection(col_name).limit(max_docs_per_collection).stream())
        else:
            docs = list(db.collection(col_name).limit(max_docs_per_collection).stream())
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
        backup_data = _validate_backup_payload(build_firestore_backup_payload())
        drive_service = get_drive_service()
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


GITHUB_BACKUP_KEEP_LATEST = 30


def _prune_old_github_backups(keep: int = GITHUB_BACKUP_KEEP_LATEST) -> int:
    """Keep only the newest `keep` firestore_backup_*.json files in GitHub backups/."""
    repo = settings.github_backup_repo
    branch = settings.github_backup_branch or "main"
    headers = {
        "Authorization": f"Bearer {settings.github_backup_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    list_url = f"https://api.github.com/repos/{repo}/contents/backups"
    resp = _github_request("GET", list_url, headers=headers, params={"ref": branch}, timeout=15.0)
    if resp.status_code != 200:
        return 0
    items = resp.json()
    if not isinstance(items, list):
        return 0
    backups = sorted(
        [
            item
            for item in items
            if item.get("type") == "file"
            and str(item.get("name", "")).startswith("firestore_backup_")
            and (
                str(item.get("name", "")).endswith(".json")
                or str(item.get("name", "")).endswith(".json.gz")
            )
        ],
        key=lambda item: item["name"],
        reverse=True,
    )
    deleted = 0
    for old in backups[keep:]:
        name = old.get("name")
        sha = old.get("sha")
        if not name or not sha:
            continue
        del_url = f"https://api.github.com/repos/{repo}/contents/backups/{name}"
        del_resp = httpx.delete(
            del_url,
            headers=headers,
            json={"message": f"prune old backup: {name}", "sha": sha, "branch": branch},
            timeout=15.0,
        )
        if del_resp.status_code in (200, 204):
            deleted += 1
            logger.info("Pruned old GitHub backup: %s", name)
    return deleted


def backup_firestore_to_github() -> Optional[str]:
    """Uploads a pretty-printed Firestore backup JSON to GitHub and prunes old snapshots."""
    logger.info("Starting Firestore backup to GitHub...")
    
    if not settings.github_backup_repo or not settings.github_backup_token:
        logger.error("GitHub backup repository or token not set.")
        return None
        
    try:
        backup_data = _validate_backup_payload(build_firestore_backup_payload())
        now_str = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        filename = f"firestore_backup_{now_str}.json.gz"
        file_url = _upload_json_to_github(
            backup_data,
            path=f"backups/{filename}",
            message=f"database backup: {filename}",
            compress=True,
        )
        logger.info(f"Backup uploaded to GitHub successfully: {file_url}")
        try:
            _prune_old_github_backups(GITHUB_BACKUP_KEEP_LATEST)
        except Exception as prune_exc:
            logger.warning("Could not prune old GitHub backups: %s", prune_exc)
        return file_url
            
    except Exception as e:
        logger.error(f"GitHub backup failed: {e}", exc_info=True)
        raise
