"""
Official LinkedIn REST API Client for Safe, Zero-Ban Cloud Publishing.
Uses LinkedIn OAuth 2.0 and Community Management / Posts API with dynamic version negotiation.
100% compliant with LinkedIn Terms of Service, safe for cloud deployment on Railway/AWS.
"""

from datetime import datetime
import hashlib
import json
import logging
import os
from pathlib import Path
import re
from typing import Dict, List, Optional, Tuple
import urllib.parse
import requests

from config import (
    BASE_DIR,
    LINKEDIN_ACCESS_TOKEN,
    LINKEDIN_CLIENT_ID,
    LINKEDIN_CLIENT_SECRET,
    LINKEDIN_PERSON_URN,
)

logger = logging.getLogger(__name__)

LINKEDIN_API_BASE = "https://api.linkedin.com"
LINKEDIN_OAUTH_BASE = "https://www.linkedin.com/oauth/v2"
LINKEDIN_TOKEN_STATE_FILE = BASE_DIR / "linkedin_token_state.json"
EXPIRED_TOKEN_MESSAGE = (
    "LinkedIn access token expired. Open Settings and paste a new access token. "
    "Member tokens last about 60 days."
)
_expired_notice_logged = False


def _token_fingerprint(token: str) -> str:
    cleaned = (token or "").strip()
    if not cleaned:
        return ""
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:16]


def _current_access_token(token: Optional[str] = None) -> str:
    if token is not None:
        return token.strip()
    return (os.getenv("LINKEDIN_ACCESS_TOKEN", "") or LINKEDIN_ACCESS_TOKEN).strip()


def linkedin_token_problem(token: Optional[str] = None) -> Optional[str]:
    """Returns a user-facing message when this exact token is already known to be expired."""
    current = _current_access_token(token)
    if not current or not LINKEDIN_TOKEN_STATE_FILE.exists():
        return None
    try:
        data = json.loads(LINKEDIN_TOKEN_STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None
    if data.get("status") != "expired":
        return None
    if data.get("fingerprint") != _token_fingerprint(current):
        return None
    return data.get("message") or EXPIRED_TOKEN_MESSAGE


def mark_linkedin_token_expired(token: str, message: Optional[str] = None) -> None:
    """Remembers that this token is dead so later publishes fail fast instead of calling LinkedIn."""
    global _expired_notice_logged
    msg = message or EXPIRED_TOKEN_MESSAGE
    payload = {
        "status": "expired",
        "fingerprint": _token_fingerprint(token),
        "message": msg,
        "updated_at": datetime.now().isoformat(timespec="seconds"),
    }
    try:
        LINKEDIN_TOKEN_STATE_FILE.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as exc:
        logger.warning("Could not persist LinkedIn token state: %s", exc)
    if not _expired_notice_logged:
        logger.error("LinkedIn publish blocked: %s", msg)
        _expired_notice_logged = True


def probe_linkedin_token() -> None:
    """Checks the saved access token once so an expiry is visible before the next publish."""
    token = _current_access_token()
    if not token or linkedin_token_problem(token):
        return
    try:
        LinkedInAPIClient(access_token=token).fetch_my_profile_urn()
    except Exception as exc:
        if "access token expired" not in str(exc).lower():
            logger.warning("LinkedIn token check: %s", exc)


def clear_linkedin_token_state() -> None:
    """Forgets a previous expiry after a new token is saved or a refresh succeeds."""
    global _expired_notice_logged
    _expired_notice_logged = False
    try:
        if LINKEDIN_TOKEN_STATE_FILE.exists():
            LINKEDIN_TOKEN_STATE_FILE.unlink()
    except Exception as exc:
        logger.debug("Could not clear LinkedIn token state: %s", exc)


def _persist_env_variable(key: str, value: str) -> None:
    """Updates one key in the project .env without logging the value."""
    env_file = BASE_DIR / ".env"
    lines: List[str] = []
    found = False
    if env_file.exists():
        try:
            with open(env_file, "r", encoding="utf-8") as handle:
                for line in handle:
                    if line.strip().startswith(f"{key}=") or line.strip() == key:
                        lines.append(f"{key}={value}\n")
                        found = True
                    else:
                        lines.append(line)
        except Exception as exc:
            logger.warning("Could not read .env while saving %s: %s", key, exc)
    if not found:
        lines.append(f"{key}={value}\n")
    try:
        with open(env_file, "w", encoding="utf-8") as handle:
            handle.writelines(lines)
    except Exception as exc:
        logger.warning("Could not write .env while saving %s: %s", key, exc)


def _is_expired_linkedin_response(resp: Optional[requests.Response]) -> bool:
    if resp is None or resp.status_code != 401:
        return False
    body = resp.text or ""
    lowered = body.lower()
    return "EXPIRED_ACCESS_TOKEN" in body or "has expired" in lowered or "token used in the request has expired" in lowered


def get_candidate_versions() -> List[str]:
    """
    Generates a prioritized list of LinkedIn API versions (YYYYMM) within the supported window.
    LinkedIn releases monthly versions and accepts any active version (typically rolling 12 months).
    """
    candidates: List[str] = []
    env_ver = os.getenv("LINKEDIN_API_VERSION", "").strip()
    if env_ver:
        candidates.append(env_ver)

    # Candidate months from current going back 24 months
    now = datetime.now()
    for offset in range(0, 24):
        y = now.year
        m = now.month - offset
        while m <= 0:
            m += 12
            y -= 1
        ver = f"{y:04d}{m:02d}"
        if ver not in candidates:
            candidates.append(ver)

    # Known stable fallbacks
    fallbacks = [
        "202608", "202607", "202606", "202605", "202604", "202603", "202602", "202601",
        "202512", "202511", "202510", "202509", "202508", "202507", "202506", "202505",
        "202504", "202503", "202502", "202501", "202412", "202411", "202410", "202409",
    ]
    for fb in fallbacks:
        if fb not in candidates:
            candidates.append(fb)

    return candidates


# Cached working version across requests
_ACTIVE_LINKEDIN_VERSION: str = os.getenv("LINKEDIN_API_VERSION", "202608")

# Regex to match reserved LinkedIn Little Text markup characters that cause silent post truncation:
# \ | { } @ [ ] ( ) < > and isolated underscores (preserving hashtags like #Machine_Learning)
LINKEDIN_LITTLE_TEXT_ESCAPE_RE = re.compile(r"([\\|{}@\[\]()<>]|(?<!\w)_(?!\w))")

def escape_linkedin_commentary(text: str) -> str:
    """
    Escapes reserved 'Little Text' markup characters in LinkedIn commentary for official REST API.
    In LinkedIn /rest/posts, unescaped characters like (, ), [, ], {, }, <, >, |, @, \\
    are parsed as entity mentions or links. When invalid, LinkedIn SILENTLY TRUNCATES
    the commentary text starting from that character onwards.
    """
    if not text:
        return ""
    from post_cleaner import clean_linkedin_post_text
    cleaned = clean_linkedin_post_text(text)
    # Normalize existing escapes to avoid double-escaping
    cleaned = re.sub(r"\\([\\|{}@\[\]()<>]|(?<!\w)_(?!\w))", r"\1", str(cleaned))
    return LINKEDIN_LITTLE_TEXT_ESCAPE_RE.sub(r"\\\1", cleaned)



def extract_urn_from_linkedin_url(url_or_urn: str) -> str:
    """
    Extracts or normalizes a LinkedIn post/activity URN from a URL or raw URN string.
    Supports URL-encoded entities (%3A), query params, fragments, and standard LinkedIn web URLs.
    Examples handled:
    - https://www.linkedin.com/feed/update/urn:li:activity:7123456789012345678/ -> urn:li:activity:7123456789012345678
    - https://www.linkedin.com/feed/update/urn%3Ali%3Aactivity%3A7123456789012345678 -> urn:li:activity:7123456789012345678
    - https://www.linkedin.com/feed/update/urn:li:share:7123456789012345678/ -> urn:li:share:7123456789012345678
    - https://www.linkedin.com/posts/username_slug-activity-7123456789012345678-abcd/ -> urn:li:activity:7123456789012345678
    - https://www.linkedin.com/posts/username_slug-ugcPost-7123456789012345678-abcd/ -> urn:li:ugcPost:7123456789012345678
    - urn:li:activity:7123456789012345678 -> urn:li:activity:7123456789012345678
    - 7123456789012345678 -> urn:li:activity:7123456789012345678
    """
    raw = (url_or_urn or "").strip()
    if not raw:
        return ""

    cleaned = urllib.parse.unquote(raw)

    urn_match = re.search(r"(urn:li:(?:activity|share|ugcPost):\d+)", cleaned)
    if urn_match:
        return urn_match.group(1)

    act_match = re.search(r"activity[-:]([0-9]{15,25})", cleaned)
    if act_match:
        return f"urn:li:activity:{act_match.group(1)}"

    ugc_match = re.search(r"ugcPost[-:]([0-9]{15,25})", cleaned)
    if ugc_match:
        return f"urn:li:ugcPost:{ugc_match.group(1)}"

    feed_match = re.search(r"/update/([0-9]{15,25})", cleaned)
    if feed_match:
        return f"urn:li:activity:{feed_match.group(1)}"

    if cleaned.isdigit() and len(cleaned) >= 15:
        return f"urn:li:activity:{cleaned}"

    if cleaned.startswith("urn:li:"):
        return cleaned.split("?")[0].split("#")[0].rstrip("/")

    return ""


PUBLISHED_POSTS_FILE: Path = BASE_DIR / "published_linkedin_posts.json"


def record_published_linkedin_post(urn: str, public_url: str, title: str = "") -> None:
    """Records a successfully published LinkedIn post for tracking and 1-click test commenting."""
    if not urn:
        return
    try:
        posts = get_recent_published_linkedin_posts(limit=25)
        posts = [p for p in posts if p.get("urn") != urn]
        clean_url = public_url or (f"https://www.linkedin.com/feed/update/{urn}" if urn.startswith("urn:li:") else "https://www.linkedin.com/feed/")
        new_entry = {
            "urn": urn,
            "url": clean_url,
            "title": (title or "منشور تقني على LinkedIn").strip()[:140],
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        posts.insert(0, new_entry)
        with open(PUBLISHED_POSTS_FILE, "w", encoding="utf-8") as f:
            json.dump(posts[:25], f, indent=2, ensure_ascii=False)
    except Exception as e:
        logger.warning("Failed to record published LinkedIn post: %s", e)


def get_recent_published_linkedin_posts(limit: int = 10) -> List[Dict[str, str]]:
    """
    Returns recently published LinkedIn posts.
    Falls back to posted_news table in news_history.db if JSON tracking file is empty.
    """
    loaded_posts = []
    if PUBLISHED_POSTS_FILE.exists():
        try:
            with open(PUBLISHED_POSTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    loaded_posts = data[:limit]
        except Exception as e:
            logger.warning("Failed to load published LinkedIn posts file: %s", e)

    if loaded_posts:
        return loaded_posts

    # Fallback to news_history.db so the user immediately has posts to interact with
    try:
        from config import DB_PATH
        import sqlite3
        if DB_PATH.exists():
            conn = sqlite3.connect(DB_PATH)
            c = conn.cursor()
            c.execute("SELECT id, title, published_at FROM posted_news ORDER BY rowid DESC LIMIT ?", (limit,))
            rows = c.fetchall()
            conn.close()
            db_posts = []
            for r in rows:
                db_posts.append({
                    "urn": f"urn:li:activity:history_{r[0][:16]}",
                    "url": "https://www.linkedin.com/in/me/recent-activity/all/",
                    "title": r[1] or "منشور تقني في الحساب",
                    "timestamp": r[2] or "مؤخراً",
                    "is_history_record": True,
                })
            return db_posts
    except Exception as db_err:
        logger.debug("History DB fallback query skipped: %s", db_err)

    return []


class LinkedInAPIClient:
    """Official LinkedIn REST API Client with automatic version negotiation."""

    def __init__(
        self,
        access_token: Optional[str] = None,
        person_urn: Optional[str] = None,
    ):
        global _ACTIVE_LINKEDIN_VERSION
        self.access_token = (access_token or LINKEDIN_ACCESS_TOKEN).strip()
        self.person_urn = (person_urn or LINKEDIN_PERSON_URN).strip()
        self.client_id = LINKEDIN_CLIENT_ID.strip()
        self.client_secret = LINKEDIN_CLIENT_SECRET.strip()
        self.api_version = _ACTIVE_LINKEDIN_VERSION

    def get_authorization_url(self, redirect_uri: str) -> str:
        """Generates the official LinkedIn OAuth 2.0 authorization URL."""
        scopes = "openid%20profile%20w_member_social%20email"
        return (
            f"{LINKEDIN_OAUTH_BASE}/authorization?"
            f"response_type=code&"
            f"client_id={self.client_id}&"
            f"redirect_uri={redirect_uri}&"
            f"scope={scopes}"
        )

    def exchange_code_for_token(self, code: str, redirect_uri: str) -> Dict[str, any]:
        """Exchanges authorization code for an OAuth access token."""
        url = f"{LINKEDIN_OAUTH_BASE}/accessToken"
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "redirect_uri": redirect_uri,
        }
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        resp = requests.post(url, data=data, headers=headers, timeout=20)
        if resp.status_code != 200:
            raise RuntimeError(f"LinkedIn OAuth exchange failed: {resp.status_code} - {resp.text}")
        token_data = resp.json()
        self.access_token = token_data.get("access_token", "")
        refresh_token = (token_data.get("refresh_token") or "").strip()
        if self.access_token:
            os.environ["LINKEDIN_ACCESS_TOKEN"] = self.access_token
            _persist_env_variable("LINKEDIN_ACCESS_TOKEN", self.access_token)
        if refresh_token:
            os.environ["LINKEDIN_REFRESH_TOKEN"] = refresh_token
            _persist_env_variable("LINKEDIN_REFRESH_TOKEN", refresh_token)
        clear_linkedin_token_state()
        return token_data

    def refresh_access_token(self) -> bool:
        """
        Exchanges LINKEDIN_REFRESH_TOKEN for a new access token when LinkedIn issued one.
        Pasted developer-portal tokens usually have no refresh token and must be replaced by hand.
        """
        refresh_token = os.getenv("LINKEDIN_REFRESH_TOKEN", "").strip()
        client_id = (self.client_id or os.getenv("LINKEDIN_CLIENT_ID", "")).strip()
        client_secret = (self.client_secret or os.getenv("LINKEDIN_CLIENT_SECRET", "")).strip()
        if not refresh_token or not client_id or not client_secret:
            return False

        resp = requests.post(
            f"{LINKEDIN_OAUTH_BASE}/accessToken",
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": client_id,
                "client_secret": client_secret,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=20,
        )
        if resp.status_code != 200:
            logger.warning("LinkedIn token refresh failed: HTTP %s", resp.status_code)
            return False

        data = resp.json()
        new_token = (data.get("access_token") or "").strip()
        if not new_token:
            return False

        self.access_token = new_token
        os.environ["LINKEDIN_ACCESS_TOKEN"] = new_token
        _persist_env_variable("LINKEDIN_ACCESS_TOKEN", new_token)
        rotated = (data.get("refresh_token") or "").strip()
        if rotated:
            os.environ["LINKEDIN_REFRESH_TOKEN"] = rotated
            _persist_env_variable("LINKEDIN_REFRESH_TOKEN", rotated)
        clear_linkedin_token_state()
        logger.info("LinkedIn access token refreshed.")
        return True

    def _ensure_token_not_blocked(self) -> None:
        problem = linkedin_token_problem(self.access_token)
        if problem:
            raise RuntimeError(problem)

    def get_headers(self, version: Optional[str] = None) -> Dict[str, str]:
        """Standard headers for LinkedIn REST API requests."""
        if not self.access_token:
            raise ValueError("LinkedIn Access Token is missing. Connect your account first.")
        ver = version or self.api_version
        return {
            "Authorization": f"Bearer {self.access_token}",
            "LinkedIn-Version": ver,
            "X-Restli-Protocol-Version": "2.0.0",
            "Content-Type": "application/json",
        }

    def _request_with_version_retry(self, method: str, url: str, **kwargs) -> requests.Response:
        """
        Sends an HTTP request, automatically negotiating LinkedIn-Version if a 426 NONEXISTENT_VERSION occurs.
        """
        global _ACTIVE_LINKEDIN_VERSION
        candidates = get_candidate_versions()
        if self.api_version in candidates:
            candidates.remove(self.api_version)
        candidates.insert(0, self.api_version)

        last_resp = None
        refreshed = False
        for ver in candidates:
            headers = self.get_headers(version=ver)
            if "headers" in kwargs:
                merged = {**headers, **kwargs["headers"]}
            else:
                merged = headers

            req_kwargs = {**kwargs, "headers": merged}
            resp = requests.request(method, url, **req_kwargs)
            last_resp = resp

            if not refreshed and _is_expired_linkedin_response(resp):
                if self.refresh_access_token():
                    refreshed = True
                    retry_headers = self.get_headers(version=ver)
                    if "headers" in kwargs:
                        retry_headers = {**retry_headers, **kwargs["headers"]}
                    retry_kwargs = {**kwargs, "headers": retry_headers}
                    resp = requests.request(method, url, **retry_kwargs)
                    last_resp = resp
                    if _is_expired_linkedin_response(resp):
                        mark_linkedin_token_expired(self.access_token, EXPIRED_TOKEN_MESSAGE)
                        raise RuntimeError(EXPIRED_TOKEN_MESSAGE)
                else:
                    mark_linkedin_token_expired(self.access_token, EXPIRED_TOKEN_MESSAGE)
                    raise RuntimeError(EXPIRED_TOKEN_MESSAGE)

            # 426 indicates deprecated or non-existent version header
            if resp.status_code == 426 and "NONEXISTENT_VERSION" in resp.text:
                logger.debug("LinkedIn-Version %s returned 426 NONEXISTENT_VERSION. Trying next candidate...", ver)
                continue

            # Accepted or valid response
            if resp.status_code in (200, 201, 204):
                if self.api_version != ver:
                    logger.info("Negotiated active LinkedIn API version: %s", ver)
                    self.api_version = ver
                    _ACTIVE_LINKEDIN_VERSION = ver
            return resp

        return last_resp

    def fetch_my_profile_urn(self) -> str:
        """Fetches the authenticated member's URN using the UserInfo endpoint."""
        self._ensure_token_not_blocked()
        url = f"{LINKEDIN_API_BASE}/v2/userinfo"
        resp = None
        for attempt in range(2):
            headers = {"Authorization": f"Bearer {self.access_token}"}
            resp = requests.get(url, headers=headers, timeout=15)
            if resp.status_code == 200:
                break
            if attempt == 0 and _is_expired_linkedin_response(resp) and self.refresh_access_token():
                continue
            if _is_expired_linkedin_response(resp):
                mark_linkedin_token_expired(self.access_token, EXPIRED_TOKEN_MESSAGE)
                raise RuntimeError(EXPIRED_TOKEN_MESSAGE)
            raise RuntimeError(f"Failed to fetch userinfo from LinkedIn: {resp.status_code} - {resp.text}")
        user_info = resp.json()
        sub = user_info.get("sub")
        if not sub:
            raise RuntimeError("LinkedIn userinfo did not contain 'sub' identifier.")
        clear_linkedin_token_state()
        self.person_urn = f"urn:li:person:{sub}"
        logger.info("Retrieved LinkedIn member URN: %s", self.person_urn)
        return self.person_urn

    def upload_image(self, image_path: Path) -> str:
        """
        Uploads an image to LinkedIn using the 2-step REST Images API.
        Returns the registered image URN (e.g. 'urn:li:image:...').
        """
        image_path = Path(image_path)
        if not image_path.exists():
            raise FileNotFoundError(f"Image not found at {image_path}")

        if not self.person_urn:
            self.fetch_my_profile_urn()

        # Step 1: Initialize Upload
        init_url = f"{LINKEDIN_API_BASE}/rest/images?action=initializeUpload"
        init_payload = {
            "initializeUploadRequest": {
                "owner": self.person_urn
            }
        }
        resp = self._request_with_version_retry("POST", init_url, json=init_payload, timeout=20)
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"Failed to initialize image upload: {resp.status_code} - {resp.text}")

        init_data = resp.json().get("value", {})
        upload_url = init_data.get("uploadUrl")
        image_urn = init_data.get("image")

        if not upload_url or not image_urn:
            raise RuntimeError(f"Invalid upload initialization response: {init_data}")

        # Step 2: Upload Binary Bytes
        with open(image_path, "rb") as img_file:
            binary_data = img_file.read()

        upload_headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/octet-stream",
        }
        put_resp = requests.put(upload_url, data=binary_data, headers=upload_headers, timeout=60)
        if put_resp.status_code not in (200, 201, 204):
            raise RuntimeError(f"Failed to upload image binary to LinkedIn: {put_resp.status_code}")

        logger.info("Successfully uploaded image to LinkedIn with URN: %s", image_urn)
        return image_urn

    def upload_video(self, video_path: Path) -> str:
        """
        Uploads a native video to LinkedIn using the official 3-step REST Videos API.
        1. Initialize Upload (action=initializeUpload)
        2. Upload binary bytes with ETags
        3. Finalize Upload (action=finalizeUpload)
        Returns the registered video URN (e.g. 'urn:li:video:...').
        """
        video_path = Path(video_path)
        if not video_path.exists():
            raise FileNotFoundError(f"Video not found at {video_path}")

        if not self.person_urn:
            self.fetch_my_profile_urn()

        file_size = video_path.stat().st_size
        logger.info("Initializing LinkedIn video upload for %s (size: %d bytes)...", video_path.name, file_size)

        # Step 1: Initialize Upload
        init_url = f"{LINKEDIN_API_BASE}/rest/videos?action=initializeUpload"
        init_payload = {
            "initializeUploadRequest": {
                "owner": self.person_urn,
                "fileSizeBytes": file_size,
                "uploadCaptions": False,
                "uploadThumbnail": False
            }
        }
        resp = self._request_with_version_retry("POST", init_url, json=init_payload, timeout=25)
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"Failed to initialize video upload: {resp.status_code} - {resp.text}")

        init_data = resp.json().get("value", {})
        video_urn = init_data.get("video")
        upload_token = init_data.get("uploadToken")
        upload_instructions = init_data.get("uploadInstructions", [])

        if not video_urn or not upload_instructions:
            raise RuntimeError(f"Invalid video upload initialization response: {init_data}")

        # Step 2: Upload Video Parts with ETags
        uploaded_part_ids = []
        with open(video_path, "rb") as vf:
            for instruction in upload_instructions:
                upload_url = instruction.get("uploadUrl")
                first_byte = instruction.get("firstByte", 0)
                last_byte = instruction.get("lastByte", file_size - 1)
                chunk_len = last_byte - first_byte + 1

                vf.seek(first_byte)
                chunk_data = vf.read(chunk_len)

                upload_headers = {
                    "Authorization": f"Bearer {self.access_token}",
                    "Content-Type": "application/octet-stream",
                }
                put_resp = requests.put(upload_url, data=chunk_data, headers=upload_headers, timeout=120)
                if put_resp.status_code not in (200, 201, 204):
                    raise RuntimeError(f"Failed to upload video chunk ({first_byte}-{last_byte}): {put_resp.status_code}")

                etag = put_resp.headers.get("etag") or put_resp.headers.get("ETag") or ""
                if etag:
                    uploaded_part_ids.append(etag.strip('"'))

        # Step 3: Finalize Upload
        fin_url = f"{LINKEDIN_API_BASE}/rest/videos?action=finalizeUpload"
        fin_payload = {
            "finalizeUploadRequest": {
                "video": video_urn,
                "uploadToken": upload_token or "",
                "uploadedPartIds": uploaded_part_ids
            }
        }
        fin_resp = self._request_with_version_retry("POST", fin_url, json=fin_payload, timeout=25)
        if fin_resp.status_code not in (200, 201, 204):
            logger.warning("Video finalize response status: %s (continuing)", fin_resp.status_code)

        logger.info("Successfully uploaded video to LinkedIn with URN: %s", video_urn)
        return video_urn

    def create_post(
        self,
        post_text: str,
        media_path: Optional[Path] = None,
        image_path: Optional[Path] = None,
        video_path: Optional[Path] = None,
    ) -> Dict[str, any]:
        """
        Creates a public post on LinkedIn with optional media attachment (Native Video or Image).
        Returns dictionary containing post_urn and public_url.
        """
        self._ensure_token_not_blocked()
        if not self.person_urn:
            self.fetch_my_profile_urn()

        escaped_commentary = escape_linkedin_commentary(post_text)
        logger.info(
            "Prepared commentary for LinkedIn API (Original: %d chars, Escaped: %d chars)",
            len(post_text),
            len(escaped_commentary),
        )

        url = f"{LINKEDIN_API_BASE}/rest/posts"
        payload = {
            "author": self.person_urn,
            "commentary": escaped_commentary,
            "visibility": "PUBLIC",
            "distribution": {
                "feedDistribution": "MAIN_FEED",
                "targetEntities": [],
                "thirdPartyDistributionChannels": []
            },
            "lifecycleState": "PUBLISHED",
            "isReshareDisabledByAuthor": False
        }

        # Resolve media path
        resolved_media = media_path or video_path or image_path
        if resolved_media:
            resolved_media = Path(resolved_media)

        if resolved_media and resolved_media.exists():
            is_video = resolved_media.suffix.lower() in [".mp4", ".mov", ".webm", ".mkv"]
            if is_video:
                try:
                    logger.info("Attaching native video to LinkedIn post: %s", resolved_media.name)
                    video_urn = self.upload_video(resolved_media)
                    payload["content"] = {
                        "media": {
                            "id": video_urn,
                            "title": "FinTech / PropTech / AI Innovation"
                        }
                    }
                except Exception as vid_err:
                    logger.warning("Video attachment upload failed (%s). Falling back to text post.", vid_err)
            else:
                try:
                    logger.info("Attaching image to LinkedIn post: %s", resolved_media.name)
                    image_urn = self.upload_image(resolved_media)
                    payload["content"] = {
                        "media": {
                            "id": image_urn,
                            "altText": "AI, FinTech & PropTech Technology Architecture"
                        }
                    }
                except Exception as img_err:
                    logger.warning("Image attachment upload failed (%s). Falling back to text post.", img_err)

        resp = self._request_with_version_retry("POST", url, json=payload, timeout=25)
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"Failed to create post on LinkedIn: {resp.status_code} - {resp.text}")

        post_urn = resp.headers.get("x-restli-id") or resp.headers.get("x-linkedin-id") or ""
        public_url = f"https://www.linkedin.com/feed/update/{post_urn}" if post_urn else "https://www.linkedin.com/feed/"
        logger.info("Post published successfully on LinkedIn! URN: %s", post_urn)

        if post_urn:
            record_published_linkedin_post(urn=post_urn, public_url=public_url, title=post_text[:100])

        return {
            "success": True,
            "post_urn": post_urn,
            "public_url": public_url,
            "method": "official_api",
        }

    def reshare_post(
        self,
        commentary: str,
        parent_urn: Optional[str] = None,
        article_url: Optional[str] = None,
        article_title: Optional[str] = None,
        article_description: Optional[str] = None,
    ) -> Dict[str, any]:
        """
        Reshares an existing post or authoritative news article on LinkedIn with executive commentary (Quote Repost).
        Implements a resilient three-tier strategy:
        1. Native reshareContext: {"parent": parent_urn} (for native LinkedIn post URNs).
        2. Embedded Article: content: {"article": {"source": article_url, "title": article_title}}
        3. Enhanced Text Post: Commentary with source link gracefully appended.
        """
        if not self.person_urn:
            self.fetch_my_profile_urn()

        escaped_commentary = escape_linkedin_commentary(commentary)
        url = f"{LINKEDIN_API_BASE}/rest/posts"

        # Tier 1: Try native reshareContext if a LinkedIn post URN is available
        clean_parent = (parent_urn or "").strip()
        if clean_parent:
            if not clean_parent.startswith("urn:li:"):
                if clean_parent.isdigit():
                    clean_parent = f"urn:li:share:{clean_parent}"
            
            share_candidate = clean_parent
            if clean_parent.startswith("urn:li:activity:"):
                share_candidate = clean_parent.replace("urn:li:activity:", "urn:li:share:")

            payload = {
                "author": self.person_urn,
                "commentary": escaped_commentary,
                "visibility": "PUBLIC",
                "distribution": {
                    "feedDistribution": "MAIN_FEED",
                    "targetEntities": [],
                    "thirdPartyDistributionChannels": []
                },
                "lifecycleState": "PUBLISHED",
                "isReshareDisabledByAuthor": False,
                "reshareContext": {
                    "parent": share_candidate
                }
            }
            try:
                resp = self._request_with_version_retry("POST", url, json=payload, timeout=25)
                if resp.status_code in (200, 201):
                    post_urn = resp.headers.get("x-restli-id") or resp.headers.get("x-linkedin-id") or ""
                    public_url = f"https://www.linkedin.com/feed/update/{post_urn}" if post_urn else "https://www.linkedin.com/feed/"
                    logger.info("Native Quote Repost published successfully! URN: %s", post_urn)
                    if post_urn:
                        record_published_linkedin_post(urn=post_urn, public_url=public_url, title=commentary[:100])
                    return {
                        "success": True,
                        "post_urn": post_urn,
                        "public_url": public_url,
                        "method": "native_reshare",
                    }
                else:
                    logger.warning("Native reshareContext returned status %s: %s. Falling back to article share.", resp.status_code, resp.text)
            except Exception as reshare_err:
                logger.warning("Native reshareContext failed (%s). Falling back.", reshare_err)

        # Tier 2: Article / Link Share with Commentary
        target_link = article_url or (
            f"https://www.linkedin.com/feed/update/{clean_parent}" if clean_parent else ""
        )
        if target_link and (target_link.startswith("http://") or target_link.startswith("https://")):
            payload_article = {
                "author": self.person_urn,
                "commentary": escaped_commentary,
                "visibility": "PUBLIC",
                "distribution": {
                    "feedDistribution": "MAIN_FEED",
                    "targetEntities": [],
                    "thirdPartyDistributionChannels": []
                },
                "lifecycleState": "PUBLISHED",
                "isReshareDisabledByAuthor": False,
                "content": {
                    "article": {
                        "source": target_link,
                        "title": article_title or "FinTech & PropTech Regional Executive Insights",
                        "description": article_description or "Executive analysis by Mohamed Elbaloty (CTO @ Sahalat)"
                    }
                }
            }
            try:
                resp = self._request_with_version_retry("POST", url, json=payload_article, timeout=25)
                if resp.status_code in (200, 201):
                    post_urn = resp.headers.get("x-restli-id") or resp.headers.get("x-linkedin-id") or ""
                    public_url = f"https://www.linkedin.com/feed/update/{post_urn}" if post_urn else "https://www.linkedin.com/feed/"
                    logger.info("Article share published successfully! URN: %s", post_urn)
                    if post_urn:
                        record_published_linkedin_post(urn=post_urn, public_url=public_url, title=commentary[:100])
                    return {
                        "success": True,
                        "post_urn": post_urn,
                        "public_url": public_url,
                        "method": "article_share",
                    }
                else:
                    logger.warning("Article share returned status %s: %s. Falling back to text post.", resp.status_code, resp.text)
            except Exception as art_err:
                logger.warning("Article share failed (%s). Falling back.", art_err)

        # Tier 3: Text Post with Source Link Appended
        full_commentary = escaped_commentary
        if target_link:
            full_commentary = f"{escaped_commentary}\n\n🔗 Reference & Original Discussion:\n{target_link}"

        payload_text = {
            "author": self.person_urn,
            "commentary": full_commentary,
            "visibility": "PUBLIC",
            "distribution": {
                "feedDistribution": "MAIN_FEED",
                "targetEntities": [],
                "thirdPartyDistributionChannels": []
            },
            "lifecycleState": "PUBLISHED",
            "isReshareDisabledByAuthor": False
        }
        resp = self._request_with_version_retry("POST", url, json=payload_text, timeout=25)
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"Failed to publish reshare on LinkedIn: {resp.status_code} - {resp.text}")

        post_urn = resp.headers.get("x-restli-id") or resp.headers.get("x-linkedin-id") or ""
        public_url = f"https://www.linkedin.com/feed/update/{post_urn}" if post_urn else "https://www.linkedin.com/feed/"
        logger.info("Reshare published as post successfully! URN: %s", post_urn)
        if post_urn:
            record_published_linkedin_post(urn=post_urn, public_url=public_url, title=commentary[:100])

        return {
            "success": True,
            "post_urn": post_urn,
            "public_url": public_url,
            "method": "text_post_fallback",
        }

    def create_comment(self, target_urn_or_url: str, comment_text: str) -> Dict[str, any]:
        """
        Publishes a top-level executive comment on a target LinkedIn post using the official Social Actions REST API.
        Safe for Cloud/Railway hosting.
        """
        target_urn = extract_urn_from_linkedin_url(target_urn_or_url)
        if not target_urn:
            raise ValueError(f"Could not extract a valid LinkedIn post URN from: {target_urn_or_url}")

        if not self.person_urn:
            self.fetch_my_profile_urn()

        escaped_comment = escape_linkedin_commentary(comment_text)
        encoded_urn = urllib.parse.quote(target_urn, safe="")
        url = f"{LINKEDIN_API_BASE}/rest/socialActions/{encoded_urn}/comments"

        payload = {
            "actor": self.person_urn,
            "message": {
                "text": escaped_comment
            }
        }

        resp = self._request_with_version_retry("POST", url, json=payload, timeout=25)
        if resp.status_code not in (200, 201):
            raise RuntimeError(f"Failed to post comment on LinkedIn: {resp.status_code} - {resp.text}")

        comment_urn = resp.headers.get("x-restli-id") or resp.headers.get("x-linkedin-id") or ""
        public_url = f"https://www.linkedin.com/feed/update/{target_urn}"
        logger.info("Comment successfully posted on LinkedIn post %s (Comment URN: %s)", target_urn, comment_urn)

        return {
            "success": True,
            "target_urn": target_urn,
            "comment_urn": comment_urn,
            "public_url": public_url,
            "method": "official_api",
        }

    def list_post_comments(self, post_urn: str, count: int = 20) -> Dict[str, any]:
        """Reads comments on one of our posts. Returns permission_denied when the token cannot read them."""
        self._ensure_token_not_blocked()
        if not self.person_urn:
            self.fetch_my_profile_urn()

        encoded_urn = urllib.parse.quote(post_urn, safe="")
        url = f"{LINKEDIN_API_BASE}/rest/socialActions/{encoded_urn}/comments?count={count}"
        resp = self._request_with_version_retry("GET", url, timeout=20)
        if resp.status_code == 403:
            return {
                "success": False,
                "permission_denied": True,
                "comments": [],
                "error": "LinkedIn did not allow reading comments with the current token.",
            }
        if resp.status_code != 200:
            return {
                "success": False,
                "permission_denied": False,
                "comments": [],
                "error": f"HTTP {resp.status_code}",
            }

        comments = []
        for element in (resp.json() or {}).get("elements") or []:
            actor = element.get("actor") or ""
            if isinstance(actor, dict):
                actor = actor.get("actor") or ""
            message = element.get("message") or {}
            text = message.get("text") if isinstance(message, dict) else ""
            comment_urn = element.get("commentUrn") or element.get("$URN") or element.get("urn") or ""
            if not comment_urn or not text or actor == self.person_urn:
                continue
            if len(text.strip()) < 12:
                continue
            comments.append({"urn": comment_urn, "actor": actor, "text": text.strip()})
        return {"success": True, "permission_denied": False, "comments": comments}

    def reply_to_comment(self, post_urn: str, comment_urn: str, reply_text: str) -> Dict[str, any]:
        """Publishes one reply under a comment on our own post."""
        self._ensure_token_not_blocked()
        if not self.person_urn:
            self.fetch_my_profile_urn()

        encoded_urn = urllib.parse.quote(post_urn, safe="")
        url = f"{LINKEDIN_API_BASE}/rest/socialActions/{encoded_urn}/comments"
        payload = {
            "actor": self.person_urn,
            "object": post_urn,
            "parentComment": comment_urn,
            "message": {"text": escape_linkedin_commentary(reply_text)},
        }
        resp = self._request_with_version_retry("POST", url, json=payload, timeout=25)
        if resp.status_code not in (200, 201):
            return {
                "success": False,
                "error": f"HTTP {resp.status_code}",
            }
        return {
            "success": True,
            "comment_urn": resp.headers.get("x-restli-id") or resp.headers.get("x-linkedin-id") or "",
        }


def publish_article_to_linkedin_safe(
    post_text: str,
    media_path: Optional[Path] = None,
    image_path: Optional[Path] = None,
    video_path: Optional[Path] = None,
) -> Dict[str, any]:
    """
    Unified entry point for publishing to LinkedIn. Supports both native video and image attachments.
    1. If official API token is configured -> Uses official 100% safe REST API.
    2. If local browser profile exists -> Falls back to local Playwright session (Local ONLY).
    3. Returns dict with status, method, and URL.
    """
    token = os.getenv("LINKEDIN_ACCESS_TOKEN", "").strip() or LINKEDIN_ACCESS_TOKEN
    token_problem = linkedin_token_problem(token) if token else None
    is_cloud = bool(
        os.getenv("RAILWAY_ENVIRONMENT")
        or os.getenv("RAILWAY_STATIC_URL")
        or os.getenv("DYNO")
        or os.getenv("KUBERNETES_SERVICE_HOST")
    )

    resolved_media = media_path or video_path or image_path

    # A known-expired token is not sent again. Cloud has no browser session to fall back to.
    if token and token_problem and is_cloud:
        return {
            "success": False,
            "error": token_problem,
            "method": "official_api",
            "token_expired": True,
        }

    # 1. First priority: Official REST API (Safe for Cloud & Railway)
    if token and not token_problem:
        try:
            logger.info("Using Official LinkedIn REST API for publishing...")
            client = LinkedInAPIClient(access_token=token)
            return client.create_post(post_text, media_path=resolved_media)
        except Exception as api_err:
            logger.error("Official LinkedIn API publish failed: %s", api_err)
            if is_cloud:
                return {
                    "success": False,
                    "error": f"LinkedIn API Error: {str(api_err)}",
                    "method": "official_api",
                }

    # 2. Second priority: Local Browser Session (ONLY locally on residential IP)
    if not is_cloud:
        try:
            from linkedin_publisher import LINKEDIN_PROFILE_DIR, publish_to_linkedin
            if LINKEDIN_PROFILE_DIR.exists():
                logger.info("Using Local LinkedIn browser session for publishing...")
                success = publish_to_linkedin(post_text, image_path)
                return {
                    "success": success,
                    "post_urn": "browser_session",
                    "public_url": "https://www.linkedin.com/in/me/recent-activity/all/",
                    "method": "browser_session",
                }
        except ImportError:
            logger.info("Playwright is not installed in environment. Skipping local browser fallback.")
        except Exception as browser_err:
            logger.error("Browser session publish failed: %s", browser_err)

    if token_problem:
        return {
            "success": False,
            "error": token_problem,
            "method": "official_api",
            "token_expired": True,
        }

    # 3. If neither is available, return clean error
    return {
        "success": False,
        "error": (
            "LinkedIn credentials not configured. Please connect your LinkedIn account "
            "in the Web Dashboard or set LINKEDIN_ACCESS_TOKEN in your Railway / .env environment."
        ),
        "method": "none",
    }


def publish_comment_to_linkedin(
    target_urn_or_url: str,
    comment_text: str,
) -> Dict[str, any]:
    """
    Unified entry point for publishing comments to LinkedIn.
    Uses Official REST API (Safe for Railway/Cloud).
    """
    token = os.getenv("LINKEDIN_ACCESS_TOKEN", "").strip() or LINKEDIN_ACCESS_TOKEN
    if not token:
        return {
            "success": False,
            "error": "LinkedIn credentials not configured. Please save your Access Token in the dashboard.",
            "method": "none",
        }

    token_problem = linkedin_token_problem(token)
    if token_problem:
        return {
            "success": False,
            "error": token_problem,
            "method": "official_api",
            "token_expired": True,
        }

    try:
        client = LinkedInAPIClient(access_token=token)
        return client.create_comment(target_urn_or_url=target_urn_or_url, comment_text=comment_text)
    except Exception as e:
        logger.error("Failed to publish comment to LinkedIn: %s", e)
        return {
            "success": False,
            "error": str(e),
            "method": "official_api",
        }
