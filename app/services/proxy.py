# ============================================================
# Stream Bot — Proxy Configuration & HTTP Client Factory
# All outbound HTTP requests should go through this module.
# ============================================================

from __future__ import annotations

import logging
from typing import Optional
from urllib.parse import urlparse

import httpx
import requests
from curl_cffi import requests as curl_requests

from config.settings import get_settings

logger = logging.getLogger(__name__)


# ------------------------------------------------------------
# Proxy config
# ------------------------------------------------------------
class ProxyConfig:
    """Parsed proxy settings from .env."""

    def __init__(self) -> None:
        settings = get_settings()
        self.url: Optional[str] = settings.proxy_url or None
        self._parsed = urlparse(self.url) if self.url else None

    @property
    def enabled(self) -> bool:
        return bool(self.url)

    @property
    def scheme(self) -> str:
        return self._parsed.scheme if self._parsed else "http"

    @property
    def host(self) -> Optional[str]:
        return self._parsed.hostname if self._parsed else None

    @property
    def port(self) -> Optional[int]:
        return self._parsed.port if self._parsed else None

    @property
    def username(self) -> Optional[str]:
        return self._parsed.username if self._parsed else None

    @property
    def password(self) -> Optional[str]:
        return self._parsed.password if self._parsed else None

    def as_dict(self) -> dict[str, str]:
        """Format for `requests` / `httpx` proxies argument."""
        if not self.enabled:
            return {}
        return {"http": self.url, "https": self.url}

    def as_curl_cffi(self) -> dict[str, str]:
        """Format for curl_cffi proxies argument."""
        if not self.enabled:
            return {}
        return {"http": self.url, "https": self.url}

    def masked(self) -> str:
        """Safe string for logging (password hidden)."""
        if not self.enabled:
            return "<no proxy>"
        if self.username:
            return f"{self.scheme}://{self.username}:***@{self.host}:{self.port}"
        return f"{self.scheme}://{self.host}:{self.port}"


_proxy_config: Optional[ProxyConfig] = None


def get_proxy_config() -> ProxyConfig:
    """Lazy singleton for proxy config."""
    global _proxy_config
    if _proxy_config is None:
        _proxy_config = ProxyConfig()
        logger.info("Proxy config loaded: %s", _proxy_config.masked())
    return _proxy_config


# ------------------------------------------------------------
# HTTP client factories
# ------------------------------------------------------------
def build_requests_session() -> requests.Session:
    """
    Build a requests.Session pre-configured with proxy + sane headers.
    Used for simple HTML fetches (Layer 1.5 BeautifulSoup).
    """
    session = requests.Session()

    proxy = get_proxy_config()
    if proxy.enabled:
        session.proxies.update(proxy.as_dict())

    session.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept": (
                "text/html,application/xhtml+xml,application/xml;q=0.9,"
                "image/avif,image/webp,*/*;q=0.8"
            ),
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip, deflate, br",
            "Connection": "keep-alive",
            "Upgrade-Insecure-Requests": "1",
        }
    )
    return session


def build_httpx_client(
    *,
    timeout: Optional[float] = None,
    follow_redirects: bool = True,
) -> httpx.AsyncClient:
    """
    Build an httpx.AsyncClient with proxy + timeout.
    Used where async HTTP is preferred (RSS fetch, API calls).
    """
    settings = get_settings()
    proxy = get_proxy_config()

    kwargs: dict = {
        "timeout": timeout or settings.request_timeout,
        "follow_redirects": follow_redirects,
        "headers": {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9",
        },
    }

    if proxy.enabled:
        kwargs["proxy"] = proxy.url

    return httpx.AsyncClient(**kwargs)


def build_curl_cffi_session(
    *,
    impersonate: str = "chrome",
    timeout: Optional[float] = None,
) -> curl_requests.Session:
    """
    Build a curl_cffi Session with TLS fingerprint impersonation.
    This is Layer 3's primary tool for bypassing TLS-based bot detection.
    """
    settings = get_settings()
    session = curl_requests.Session(
        impersonate=impersonate,
        timeout=timeout or settings.request_timeout,
    )

    proxy = get_proxy_config()
    if proxy.enabled:
        session.proxies.update(proxy.as_curl_cffi())

    session.headers.update(
        {
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip, deflate, br",
        }
    )
    return session


# ------------------------------------------------------------
# Convenience async wrappers
# ------------------------------------------------------------
async def fetch_text_httpx(
    url: str,
    *,
    timeout: Optional[float] = None,
    headers: Optional[dict[str, str]] = None,
) -> tuple[int, str]:
    """
    Fetch a URL and return (status_code, text).
    Raises httpx exceptions on network failure.
    """
    async with build_httpx_client(timeout=timeout) as client:
        resp = await client.get(url, headers=headers)
        return resp.status_code, resp.text


def fetch_text_requests(
    url: str,
    *,
    timeout: Optional[float] = None,
    headers: Optional[dict[str, str]] = None,
) -> tuple[int, str]:
    """
    Blocking fetch with requests. Wrap in asyncio.to_thread when used
    from async code.
    """
    settings = get_settings()
    session = build_requests_session()
    try:
        resp = session.get(
            url,
            timeout=timeout or settings.request_timeout,
            headers=headers or {},
        )
        return resp.status_code, resp.text
    finally:
        session.close()


def fetch_text_curl_cffi(
    url: str,
    *,
    impersonate: str = "chrome",
    timeout: Optional[float] = None,
    headers: Optional[dict[str, str]] = None,
) -> tuple[int, str]:
    """
    Blocking fetch with curl_cffi (TLS impersonation).
    Wrap in asyncio.to_thread when used from async code.
    """
    settings = get_settings()
    session = build_curl_cffi_session(
        impersonate=impersonate,
        timeout=timeout or settings.request_timeout,
    )
    try:
        resp = session.get(url, headers=headers or {})
        return resp.status_code, resp.text
    finally:
        session.close()


# ------------------------------------------------------------
# Health check
# ------------------------------------------------------------
async def check_proxy_health() -> bool:
    """
    Quick check: does the proxy work for a known endpoint?
    Used by admin /stats or startup diagnostics.
    """
    proxy = get_proxy_config()
    if not proxy.enabled:
        return True

    try:
        async with build_httpx_client(timeout=10) as client:
            resp = await client.get("https://api.ipify.org?format=json")
            return resp.status_code == 200
    except Exception as exc:
        logger.warning("Proxy health check failed: %s", exc)
        return False