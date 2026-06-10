"""
app/services/wordpress.py
─────────────────────────────────────────────────────────────────────
Service to handle WordPress integration: publishing articles and uploading images.
"""

import base64
import logging
from typing import Optional
import httpx

from app.config import settings
from app.models import NewsArticle

logger = logging.getLogger(__name__)


def _get_wp_auth_headers() -> dict:
    if not settings.wp_url or not settings.wp_username or not settings.wp_app_password:
        raise ValueError("WordPress environment variables are not fully configured.")

    credentials = f"{settings.wp_username}:{settings.wp_app_password}"
    token = base64.b64encode(credentials.encode("utf-8")).decode("utf-8")
    return {
        "Authorization": f"Basic {token}",
        "Content-Type": "application/json"
    }


def upload_image_to_wordpress(image_url: str) -> Optional[int]:
    """Downloads an image from a URL and uploads it to WordPress Media Library."""
    if not image_url:
        return None

    try:
        # Download image
        resp = httpx.get(image_url, timeout=10.0)
        resp.raise_for_status()
        image_data = resp.content
        content_type = resp.headers.get("Content-Type", "image/jpeg")
        filename = image_url.split("/")[-1]
        if not filename or "." not in filename:
            filename = "featured_image.jpg"

        # Upload to WordPress
        wp_media_url = f"{settings.wp_url.rstrip('/')}/wp-json/wp/v2/media"
        headers = _get_wp_auth_headers()
        headers["Content-Type"] = content_type
        headers["Content-Disposition"] = f'attachment; filename="{filename}"'

        upload_resp = httpx.post(wp_media_url, headers=headers, content=image_data, timeout=15.0)
        upload_resp.raise_for_status()

        media_id = upload_resp.json().get("id")
        logger.info(f"Successfully uploaded image to WordPress: media_id={media_id}")
        return media_id

    except httpx.HTTPStatusError as e:
        logger.error(f"Failed to upload image to WordPress. Status: {e.response.status_code}, Response: {e.response.text}")
        if e.response.status_code in (401, 403):
            logger.error("Authentication failed. Please check WP_USERNAME and WP_APP_PASSWORD.")
        return None
    except Exception as e:
        logger.error(f"Error uploading image to WordPress: {e}")
        return None


def get_or_create_category(category_name: str) -> Optional[int]:
    """Gets a category ID by name, creates it if it doesn't exist."""
    if not category_name:
        return None

    try:
        wp_categories_url = f"{settings.wp_url.rstrip('/')}/wp-json/wp/v2/categories"
        headers = _get_wp_auth_headers()

        # Search category
        resp = httpx.get(f"{wp_categories_url}?search={category_name}", headers=headers, timeout=10.0)
        resp.raise_for_status()
        categories = resp.json()

        for cat in categories:
            if cat.get("name", "").lower() == category_name.lower():
                return cat.get("id")

        # Create category
        create_resp = httpx.post(wp_categories_url, headers=headers, json={"name": category_name}, timeout=10.0)
        create_resp.raise_for_status()
        cat_id = create_resp.json().get("id")
        logger.info(f"Created new WordPress category: '{category_name}' with ID={cat_id}")
        return cat_id

    except Exception as e:
        logger.error(f"Error handling WordPress category '{category_name}': {e}")
        return None


def get_or_create_tags(tag_names: list[str]) -> list[int]:
    """Gets tag IDs by names, creates them if they don't exist."""
    tag_ids = []
    if not tag_names:
        return tag_ids

    wp_tags_url = f"{settings.wp_url.rstrip('/')}/wp-json/wp/v2/tags"
    headers = _get_wp_auth_headers()

    for tag in tag_names:
        try:
            resp = httpx.get(f"{wp_tags_url}?search={tag}", headers=headers, timeout=10.0)
            resp.raise_for_status()
            tags = resp.json()

            found_id = None
            for t in tags:
                if t.get("name", "").lower() == tag.lower():
                    found_id = t.get("id")
                    break

            if found_id:
                tag_ids.append(found_id)
            else:
                create_resp = httpx.post(wp_tags_url, headers=headers, json={"name": tag}, timeout=10.0)
                create_resp.raise_for_status()
                new_tag_id = create_resp.json().get("id")
                tag_ids.append(new_tag_id)
                logger.info(f"Created new WordPress tag: '{tag}' with ID={new_tag_id}")

        except Exception as e:
            logger.error(f"Error handling WordPress tag '{tag}': {e}")

    return tag_ids


def publish_article_to_wordpress(article: NewsArticle) -> Optional[str]:
    """
    Publishes an article to WordPress.
    Returns the URL of the published post, or None if failed.
    """
    if not settings.wp_url:
        logger.warning("WordPress URL not configured. Skipping WP publish.")
        return None

    try:
        wp_posts_url = f"{settings.wp_url.rstrip('/')}/wp-json/wp/v2/posts"
        headers = _get_wp_auth_headers()

        # Handle Image
        media_id = None
        if article.image_url:
            media_id = upload_image_to_wordpress(article.image_url)

        # Handle Categories and Tags
        categories = []
        if article.category:
            cat_id = get_or_create_category(article.category)
            if cat_id:
                categories.append(cat_id)

        tags = get_or_create_tags(article.tags)

        # Prepare Post Data
        title = article.title_en or article.raw_title
        content = article.content_en or article.raw_content or article.summary or ""

        # Format content minimally
        formatted_content = f"{content}"
        if article.original_url:
             formatted_content += f"\n\n<p>Source: <a href='{article.original_url}'>Read Original</a></p>"

        post_data = {
            "title": title,
            "content": formatted_content,
            "status": "publish",  # Always publish automatically as requested
            "format": "standard",
        }

        if media_id:
            post_data["featured_media"] = media_id
        if categories:
            post_data["categories"] = categories
        if tags:
            post_data["tags"] = tags

        # Create Post
        resp = httpx.post(wp_posts_url, headers=headers, json=post_data, timeout=20.0)
        
        if resp.status_code in (401, 403):
            logger.error(f"WordPress Authentication Error ({resp.status_code}). Check WP_USERNAME and WP_APP_PASSWORD.")
            resp.raise_for_status()
        
        resp.raise_for_status()
        
        post_url = resp.json().get("link")
        logger.info(f"Successfully published article to WordPress: {post_url}")
        return post_url

    except ValueError as ve:
        logger.error(f"Configuration error publishing to WordPress: {ve}")
        return None
    except httpx.HTTPStatusError as e:
        logger.error(f"Failed to publish to WordPress. Status: {e.response.status_code}, Response: {e.response.text}")
        return None
    except Exception as e:
        logger.error(f"Unexpected error publishing to WordPress: {e}", exc_info=True)
        return None
