"""Field checks shared by the local web interface and its saved-site actions."""

from __future__ import annotations

import re

from .engine import clean_url, is_safe_page_url, is_same_host, normalize_url


def number(value, low, high, default):
    try:
        result = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, result))


def patterns(value):
    if not isinstance(value, str):
        return ()
    parts = [item.strip() for item in re.split(r"[\n,]+", value) if item.strip()]
    return tuple(parts)


def selected_pages(payload, url):
    """The pages the user picked, or () for a full download."""
    if "selected_pages" not in payload or payload.get("selected_pages") is None:
        return ()
    raw = payload.get("selected_pages")
    if not isinstance(raw, list) or not raw:
        raise ValueError("Pick at least one page.")
    pages = []
    for item in raw[:5000]:
        try:
            page = clean_url(normalize_url(str(item)))
        except ValueError:
            continue
        if (is_same_host(page, url) and is_safe_page_url(page)
                and page not in pages):
            pages.append(page)
    if not pages:
        raise ValueError("Pick at least one page.")
    return tuple(pages)
