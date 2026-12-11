"""
Upload a video as an Instagram Reel via the Facebook Graph API.

Requires credentials from scripts/instagram_auth_setup.py.
"""

import json
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

log = logging.getLogger(__name__)

GRAPH_API_BASE = "https://graph.facebook.com/v21.0"
TEMP_HOSTS = [
    {"name": "uguu", "url": "https://uguu.se/upload", "field": "files[]"},
    {"name": "tmpfiles", "url": "https://tmpfiles.org/api/v1/upload", "field": "file"},
    {"name": "0x0.st", "url": "https://0x0.st", "field": "file"},
    {"name": "litterbox", "url": "https://litterbox.catbox.moe/resources/internals/api.php", "field": "fileToUpload"},
]

# Status polling config
_POLL_INTERVAL_S = 5
_POLL_MAX_ATTEMPTS = 60  # 5 minutes max

_MIME_BY_EXT = {".mp4": "video/mp4", ".mov": "video/quicktime",
                ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".png": "image/png", ".webp": "image/webp"}


def _mime_for(path) -> str:
    """Content type from the extension. The temp hosts reject a mismatched type."""
    return _MIME_BY_EXT.get(Path(path).suffix.lower(), "application/octet-stream")


def _upload_to_temp_host(video_path: Path, mime: str | None = None) -> str:
    """Upload a local file to a temporary public host.

    Tries multiple hosts in order until one succeeds. Returns a public URL.
    The Instagram Graph API needs the media at a public URL to create a
    container — this bridges local files to that requirement.
    """
    mime = mime or _mime_for(video_path)
    errors = []
    for host in TEMP_HOSTS:
        log.info("Trying temp host: %s ...", host["name"])
        try:
            with open(video_path, "rb") as f:
                if host["name"] == "litterbox":
                    resp = requests.post(
                        host["url"],
                        data={"reqtype": "fileupload", "time": "24h"},
                        files={host["field"]: (video_path.name, f, mime)},
                        timeout=300,
                    )
                else:
                    resp = requests.post(
                        host["url"],
                        files={host["field"]: (video_path.name, f, mime)},
                        timeout=300,
                    )
            resp.raise_for_status()

            # Parse URL from response (varies by host)
            if host["name"] == "uguu":
                data = resp.json()
                url = data["files"][0]["url"]
            elif host["name"] == "tmpfiles":
                data = resp.json()
                # tmpfiles.org needs /dl/ inserted for direct download
                raw_url = data["data"]["url"]
                url = raw_url.replace("tmpfiles.org/", "tmpfiles.org/dl/", 1)
            else:
                url = resp.text.strip()

            if url.startswith("http"):
                log.info("Temp upload done via %s: %s", host["name"], url)
                return url
            errors.append(f"{host['name']}: unexpected response: {url}")
        except Exception as exc:
            errors.append(f"{host['name']}: {exc}")
            log.warning("Temp host %s failed: %s", host["name"], exc)
    raise RuntimeError(f"All temp hosts failed: {'; '.join(errors)}")


def _load_credentials(creds_path: Path) -> dict:
    """Load Instagram credentials and refresh the token if close to expiry."""
    data = json.loads(creds_path.read_text())
    required = ("access_token", "ig_user_id", "app_id", "app_secret")
    missing = [k for k in required if not data.get(k)]
    if missing:
        raise ValueError(
            f"Credentials file {creds_path} missing keys: {', '.join(missing)}. "
            "Re-run scripts/instagram_auth_setup.py."
        )

    # Auto-refresh if token expires within 7 days
    expires_at = data.get("expires_at")
    if expires_at:
        try:
            exp_dt = datetime.fromisoformat(expires_at)
        except (ValueError, TypeError):
            log.warning("Malformed expires_at=%r — treating as expired", expires_at)
            data = _refresh_long_lived_token(data, creds_path)
            return data
        days_left = (exp_dt - datetime.now(timezone.utc)).days
        if days_left < 7:
            log.info("Instagram token expires in %d days — refreshing...", days_left)
            data = _refresh_long_lived_token(data, creds_path)
        elif days_left < 0:
            log.warning("Instagram token is expired. Attempting refresh...")
            data = _refresh_long_lived_token(data, creds_path)

    return data


def _refresh_long_lived_token(data: dict, creds_path: Path) -> dict:
    """Exchange a valid long-lived token for a new 60-day long-lived token."""
    resp = requests.get(
        f"{GRAPH_API_BASE}/oauth/access_token",
        params={
            "grant_type": "fb_exchange_token",
            "client_id": data["app_id"],
            "client_secret": data["app_secret"],
            "fb_exchange_token": data["access_token"],
        },
        timeout=30,
    )
    resp.raise_for_status()
    result = resp.json()

    if "access_token" not in result:
        raise RuntimeError(
            f"Token refresh failed: {result.get('error', result)}"
        )

    data["access_token"] = result["access_token"]
    expires_in = result.get("expires_in", 5184000)  # default 60 days
    data["expires_at"] = (
        datetime.now(timezone.utc) + timedelta(seconds=expires_in)
    ).isoformat()

    creds_path.write_text(json.dumps(data, indent=2))
    log.info("Refreshed Instagram token — valid for %d days", expires_in // 86400)
    return data


def _create_media_container(
    ig_user_id: str,
    access_token: str,
    video_url: str | None = None,
    caption: str = "",
    cover_url: str | None = None,
    share_to_feed: bool = True,
    image_url: str | None = None,
    media_type: str = "REELS",
) -> str:
    """Step 1: Create a media container (starts server-side processing).

    A feed photo carries `image_url` and NO `media_type` — the Graph API's
    image container is the default and rejects an explicit IMAGE value.
    """
    params = {"caption": caption, "access_token": access_token}
    if image_url:
        params["image_url"] = image_url
    else:
        params["media_type"] = media_type
        params["video_url"] = video_url
        params["share_to_feed"] = str(share_to_feed).lower()
    if cover_url:
        params["cover_url"] = cover_url

    resp = requests.post(
        f"{GRAPH_API_BASE}/{ig_user_id}/media",
        data=params,
        timeout=60,
    )
    resp.raise_for_status()
    result = resp.json()

    container_id = result.get("id")
    if not container_id:
        raise RuntimeError(f"Failed to create media container: {result}")

    log.info("Created media container: %s", container_id)
    return container_id


def _create_resumable_reel_container(
    ig_user_id: str, access_token: str, caption: str, share_to_feed: bool = True,
) -> tuple[str, str]:
    """Step 1 for a local Reel: a container that takes the bytes directly.

    Returns (container_id, upload_uri). No public URL is involved, so the Reel
    no longer depends on anonymous temp hosts (uguu died Dec 2026 and the
    tmpfiles fallback serves an HTML redirect Meta cannot process).
    """
    resp = requests.post(
        f"{GRAPH_API_BASE}/{ig_user_id}/media",
        data={"media_type": "REELS", "upload_type": "resumable", "caption": caption,
              "share_to_feed": str(share_to_feed).lower(), "access_token": access_token},
        timeout=60,
    )
    resp.raise_for_status()
    result = resp.json()
    if not result.get("id") or not result.get("uri"):
        raise RuntimeError(f"Failed to create resumable container: {result}")
    log.info("Created resumable media container: %s", result["id"])
    return result["id"], result["uri"]


def _send_video_bytes(upload_uri: str, video_path: Path, access_token: str) -> None:
    """Step 1b: send the whole file to the container's rupload URI in one request."""
    data = Path(video_path).read_bytes()
    resp = requests.post(
        upload_uri,
        headers={"Authorization": f"OAuth {access_token}", "offset": "0",
                 "file_size": str(len(data))},
        data=data,
        timeout=300,
    )
    resp.raise_for_status()
    result = resp.json()
    if not result.get("success"):
        raise RuntimeError(f"Video byte upload failed: {result}")
    log.info("Sent %d bytes to Instagram", len(data))


def _poll_container_status(container_id: str, access_token: str) -> str:
    """Step 2: Poll until the container is ready for publishing."""
    for attempt in range(1, _POLL_MAX_ATTEMPTS + 1):
        resp = requests.get(
            f"{GRAPH_API_BASE}/{container_id}",
            params={
                "fields": "status_code,status",
                "access_token": access_token,
            },
            timeout=30,
        )
        resp.raise_for_status()
        result = resp.json()
        status_code = result.get("status_code", "UNKNOWN")

        if status_code == "FINISHED":
            log.info("Container %s ready for publishing", container_id)
            return status_code
        elif status_code == "ERROR":
            error_msg = result.get("status", "Unknown error during processing")
            raise RuntimeError(
                f"Media processing failed for container {container_id}: {error_msg}"
            )
        elif status_code == "EXPIRED":
            raise RuntimeError(
                f"Media container {container_id} expired before publishing"
            )

        log.info(
            "Container status: %s (attempt %d/%d) — waiting %ds...",
            status_code, attempt, _POLL_MAX_ATTEMPTS, _POLL_INTERVAL_S,
        )
        time.sleep(_POLL_INTERVAL_S)

    raise TimeoutError(
        f"Media container {container_id} did not finish processing "
        f"after {_POLL_MAX_ATTEMPTS * _POLL_INTERVAL_S}s"
    )


def _publish_container(
    ig_user_id: str, container_id: str, access_token: str
) -> str:
    """Step 3: Publish the processed container as a Reel."""
    resp = requests.post(
        f"{GRAPH_API_BASE}/{ig_user_id}/media_publish",
        data={
            "creation_id": container_id,
            "access_token": access_token,
        },
        timeout=60,
    )
    resp.raise_for_status()
    result = resp.json()

    media_id = result.get("id")
    if not media_id:
        raise RuntimeError(f"Publish failed: {result}")

    log.info("Published Reel — media ID: %s", media_id)
    return media_id


def upload_reel(
    video_path: str | Path,
    caption: str,
    hashtags: list[str] | None = None,
    credentials_file: str | Path = "credentials/all_niches_ig.json",
    cover_timestamp_ms: int = 0,
    share_to_feed: bool = True,
    video_url: str | None = None,
) -> str:
    """
    Upload a video as an Instagram Reel.

    By default the local file's bytes are sent straight to Instagram
    (resumable upload). Pass *video_url* only to use an already-public URL.

    Args:
        video_path: Local path to mp4 file (used for validation / fallback)
        caption: Reel caption text
        hashtags: List of hashtags (with or without # prefix)
        credentials_file: Path to Instagram credentials JSON
        cover_timestamp_ms: Cover image timestamp in milliseconds
        share_to_feed: Also share to Instagram feed grid (default True)
        video_url: Public URL where the video is hosted. If not provided,
                   the file bytes are sent to Instagram directly (resumable upload).

    Returns:
        Instagram media ID of the published Reel

    Raises:
        FileNotFoundError: If video or credentials file doesn't exist
        RuntimeError: On API errors
        TimeoutError: If processing takes too long
    """
    video_path = Path(video_path)
    creds_path = Path(credentials_file)

    if not video_path.exists():
        raise FileNotFoundError(f"Video not found: {video_path}")
    if not creds_path.exists():
        raise FileNotFoundError(
            f"Credentials not found: {creds_path}. "
            "Run: python scripts/instagram_auth_setup.py"
        )
    creds = _load_credentials(creds_path)

    # Build caption with hashtags
    if hashtags:
        tag_str = " ".join(
            t if t.startswith("#") else f"#{t}" for t in hashtags
        )
        full_caption = f"{caption}\n\n{tag_str}"
    else:
        full_caption = caption

    # Instagram captions max 2200 chars
    if len(full_caption) > 2200:
        log.warning("Caption truncated from %d to 2200 chars", len(full_caption))
        full_caption = full_caption[:2197] + "..."

    ig_user_id = creds["ig_user_id"]
    access_token = creds["access_token"]

    log.info("Uploading Reel: %s (%d chars caption)", video_path.name, len(full_caption))

    # Step 1: Create container — from a given URL, or by sending the bytes directly.
    if video_url:
        container_id = _create_media_container(
            ig_user_id=ig_user_id,
            access_token=access_token,
            video_url=video_url,
            caption=full_caption,
            share_to_feed=share_to_feed,
        )
    else:
        container_id, upload_uri = _create_resumable_reel_container(
            ig_user_id, access_token, full_caption, share_to_feed=share_to_feed)
        _send_video_bytes(upload_uri, video_path, access_token)

    # Step 2: Wait for processing
    _poll_container_status(container_id, access_token)

    # Step 3: Publish
    media_id = _publish_container(ig_user_id, container_id, access_token)

    log.info("Reel published successfully — media ID: %s", media_id)
    return media_id


def upload_image_post(
    image_path: str | Path,
    caption: str,
    hashtags: list[str] | None = None,
    credentials_file: str | Path = "credentials/all_niches_ig.json",
    image_url: str | None = None,
) -> str:
    """
    Publish a local image to the Instagram feed and return its media ID.

    Same three steps as a Reel — public URL, container, publish — but the
    container is an image container, so there is no processing wait to speak of.
    JPEG only: the Graph API rejects PNG and WebP for feed photos.
    """
    image_path = Path(image_path)
    creds_path = Path(credentials_file)

    if not image_path.exists():
        raise FileNotFoundError(f"Image not found: {image_path}")
    if image_path.suffix.lower() not in (".jpg", ".jpeg"):
        raise ValueError(f"Instagram feed photos must be JPEG, got {image_path.suffix}")
    if not creds_path.exists():
        raise FileNotFoundError(
            f"Credentials not found: {creds_path}. "
            "Run: python scripts/instagram_auth_setup.py"
        )

    if not image_url:
        image_url = _upload_to_temp_host(image_path)

    creds = _load_credentials(creds_path)

    if hashtags:
        tag_str = " ".join(t if t.startswith("#") else f"#{t}" for t in hashtags)
        full_caption = f"{caption}\n\n{tag_str}"
    else:
        full_caption = caption
    if len(full_caption) > 2200:
        log.warning("Caption truncated from %d to 2200 chars", len(full_caption))
        full_caption = full_caption[:2197] + "..."

    log.info("Uploading feed image: %s (%d chars caption)", image_path.name, len(full_caption))
    container_id = _create_media_container(
        ig_user_id=creds["ig_user_id"], access_token=creds["access_token"],
        image_url=image_url, caption=full_caption,
    )
    _poll_container_status(container_id, creds["access_token"])
    media_id = _publish_container(creds["ig_user_id"], container_id, creds["access_token"])
    log.info("Image published — media ID: %s", media_id)
    return media_id
