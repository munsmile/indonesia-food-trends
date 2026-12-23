"""Shared HTTP session with retries."""
from __future__ import annotations

from functools import lru_cache

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .config import settings


@lru_cache
def session() -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = settings()["http"]["user_agent"]
    retry = Retry(total=3, backoff_factor=2, status_forcelist=[429, 500, 502, 503, 504],
                  allowed_methods=["GET"], respect_retry_after_header=True)
    s.mount("https://", HTTPAdapter(max_retries=retry))
    return s


def get(url: str, **kw) -> requests.Response:
    kw.setdefault("timeout", settings()["http"]["timeout"])
    r = session().get(url, **kw)
    r.raise_for_status()
    return r
