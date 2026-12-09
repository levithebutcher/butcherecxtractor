# ============================================================
# Stream Bot — URL Utilities
# Normalization, validation, domain extraction, link scoring.
# ============================================================

from __future__ import annotations

import hashlib
import re
from typing import Optional
from urllib.parse import (
    parse_qs,
    parse_qsl,
    unquote,
    urlencode,
    urljoin,
    urlparse,
    urlunparse,
)

from app.core.exceptions import InvalidInputError, UnsupportedURLError


# ------------------------------------------------------------
# Constants
# ------------------------------------------------------------
STREAM_EXTENSIONS = (
    ".m3u8",
    ".mpd",
    ".mp4",
    ".mkv",
    ".ts",
    ".webm",
    ".mov",
    ".flv",
)

# Known third-party streaming / file-hosting domains.
# These often appear as embed links on forums.
KNOWN_STREAM_HOSTS = (
    "streamtape",
    "dood",
    "doodstream",
    "mixdrop",
    "upstream",
    "streamlare",
    "voe",
    "vidoza",
    "filemoon",
    "vidhide",
    "streamwish",
    "mp4upload",
    "sendvid",
    "ok.ru",
    "vk.com",
    "dailymotion",
    "youtube",
    "youtu.be",
    "vimeo",
    "twitch",
    "bilibili",
    "rumble",
    "odysee",
)

# Tracking params that should be stripped during normalization
TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "fbclid",
    "gclid",
    "ref",
    "ref_src",
    "igshid",
}


# ------------------------------------------------------------
# Validation
# ------------------------------------------------------------
def is_valid_url(url: str) -> bool:
    """Basic sanity check: scheme is http/https and netloc exists."""
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urlparse(url.strip())
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    except Exception:
        return False


def validate_url(url: str) -> str:
    """
    Validate and return a cleaned URL.
    Raises InvalidInputError / UnsupportedURLError on failure.
    """
    if not url or not isinstance(url, str):
        raise InvalidInputError("URL is empty or not a string.")

    cleaned = url.strip()

    # Reject obvious junk
    if len(cleaned) < 10 or len(cleaned) > 2048:
        raise InvalidInputError("URL length is not acceptable.")

    if not is_valid_url(cleaned):
        raise InvalidInputError(
            "Please send a valid http(s) URL.",
            user_message="That doesn't look like a valid link. Please send a full http(s) URL.",
        )

    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https"):
        raise UnsupportedURLError(
            f"Unsupported scheme: {parsed.scheme}",
            user_message="Only http and https links are supported.",
        )

    return cleaned


# ------------------------------------------------------------
# Normalization
# ------------------------------------------------------------
def normalize_url(url: str, *, strip_tracking: bool = True) -> str:
    """
    Normalize a URL for deduplication:
    - lowercase scheme and host
    - remove default ports
    - strip fragment
    - optionally strip tracking query params
    - sort remaining query params
    """
    parsed = urlparse(url.strip())

    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()

    # Remove default ports
    if scheme == "http" and netloc.endswith(":80"):
        netloc = netloc[:-3]
    elif scheme == "https" and netloc.endswith(":443"):
        netloc = netloc[:-4]

    # Path: keep as-is but ensure leading slash
    path = parsed.path or "/"

    # Query handling
    if strip_tracking and parsed.query:
        qsl = [
            (k, v)
            for k, v in parse_qsl(parsed.query, keep_blank_values=True)
            if k.lower() not in TRACKING_PARAMS
        ]
        qsl.sort()
        query = urlencode(qsl)
    else:
        query = parsed.query

    return urlunparse((scheme, netloc, path, "", query, ""))


def url_hash(url: str) -> str:
    """
    Stable hash of a normalized URL.
    Used as primary key in `seen_urls` table.
    """
    normalized = normalize_url(url)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


# ------------------------------------------------------------
# Domain helpers
# ------------------------------------------------------------
def get_domain(url: str) -> str:
    """Return lowercase host without port. Example: 'example.com'."""
    try:
        host = urlparse(url).netloc.lower()
        return host.split(":")[0]
    except Exception:
        return ""


def get_registered_domain(url: str) -> str:
    """
    Best-effort registered domain extraction without external deps.
    Falls back to the full host if parsing fails.
    Example: 'www.example.co.uk' -> 'example.co.uk'
    """
    host = get_domain(url)
    if not host:
        return ""
    parts = host.split(".")
    if len(parts) <= 2:
        return host
    # Handle common two-part TLDs
    two_part_tlds = {"co.uk", "co.in", "com.au", "co.jp", "com.br"}
    last_two = ".".join(parts[-2:])
    if last_two in two_part_tlds and len(parts) >= 3:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


# ------------------------------------------------------------
# Absolute URL resolution
# ------------------------------------------------------------
def absolutize(base_url: str, link: str) -> Optional[str]:
    """
    Convert a possibly-relative link to an absolute URL.
    Returns None if the link is empty or clearly not usable.
    """
    if not link:
        return None
    link = link.strip()
    if not link or link.startswith(("#", "javascript:", "mailto:", "tel:")):
        return None
    try:
        absolute = urljoin(base_url, link)
        if is_valid_url(absolute):
            return absolute
    except Exception:
        pass
    return None


# ------------------------------------------------------------
# Stream / media detection
# ------------------------------------------------------------
def looks_like_stream_url(url: str) -> bool:
    """
    Heuristic: does this URL look like a media stream/file?
    Checks path extension (ignoring query) and known hosts.
    """
    try:
        parsed = urlparse(url)
    except Exception:
        return False

    path_lower = unquote(parsed.path).lower()
    if any(path_lower.endswith(ext) for ext in STREAM_EXTENSIONS):
        return True

    # Some CDNs put extension in query string
    query_lower = parsed.query.lower()
    if any(ext in query_lower for ext in STREAM_EXTENSIONS):
        return True

    host_lower = parsed.netloc.lower()
    return any(host in host_lower for host in KNOWN_STREAM_HOSTS)


def get_stream_extension(url: str) -> Optional[str]:
    """Return the matched stream extension (e.g. '.m3u8') or None."""
    try:
        path_lower = unquote(urlparse(url).path).lower()
        for ext in STREAM_EXTENSIONS:
            if path_lower.endswith(ext):
                return ext
    except Exception:
        pass
    return None


# ------------------------------------------------------------
# Priority scoring (for forum multi-link filtering)
# ------------------------------------------------------------
def link_priority_score(url: str) -> int:
    """
    Higher score = more likely to be a directly usable stream link.
    Used when a forum page has multiple links and we need to rank them.

    Scoring:
      +100  direct .mp4
      +90   direct .m3u8 / .mpd
      +70   direct .mkv / .webm / .ts
      +40   known stream host (embed player)
      +10   generic http link
      -20   looks like an attachment / download page
    """
    try:
        parsed = urlparse(url)
    except Exception:
        return 0

    path_lower = unquote(parsed.path).lower()
    host_lower = parsed.netloc.lower()
    score = 0

    if path_lower.endswith(".mp4"):
        score += 100
    elif path_lower.endswith((".m3u8", ".mpd")):
        score += 90
    elif path_lower.endswith((".mkv", ".webm", ".ts", ".mov", ".flv")):
        score += 70

    if any(h in host_lower for h in KNOWN_STREAM_HOSTS):
        score += 40

    if any(ext in path_lower for ext in (".zip", ".rar", ".7z", ".pdf", ".apk")):
        score -= 20

    if not score:
        score = 10  # generic link, low but positive

    return score


# ------------------------------------------------------------
# Query param helpers
# ------------------------------------------------------------
def extract_query_param(url: str, name: str) -> Optional[str]:
    """Get a single query parameter value, or None."""
    try:
        params = parse_qs(urlparse(url).query)
        values = params.get(name)
        return values[0] if values else None
    except Exception:
        return None


def strip_query(url: str) -> str:
    """Remove all query parameters (useful for dedup on some sites)."""
    parsed = urlparse(url)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", "", ""))