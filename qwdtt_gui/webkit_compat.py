"""Совместимость с WebKit2 4.1 и 4.0.

WebKit2 4.1 собран с libsoup3, WebKit2 4.0 — с libsoup2.4. Версии нужно
выбирать парой, иначе `Soup.Cookie` из чужой ветки не подойдёт к
`WebKit2.CookieManager` (и приложение упадёт на первом чтении кук).
"""
from __future__ import annotations

import gi


def _require(namespace: str, versions: tuple[str, ...]) -> str:
    errors: list[str] = []
    for version in versions:
        try:
            gi.require_version(namespace, version)
            return version
        except (ValueError, AssertionError) as exc:
            errors.append(f"{version}: {exc}")
    raise ImportError(
        f"не найден {namespace} ({' или '.join(versions)}); "
        f"попытки: {'; '.join(errors)}")


WEBKIT_VERSION = _require("WebKit2", ("4.1", "4.0"))
# 4.1 — только libsoup3, 4.0 — только libsoup2.4.
SOUP_VERSION = _require(
    "Soup", ("3.0",) if WEBKIT_VERSION == "4.1" else ("2.4",))

from gi.repository import Soup, WebKit2  # noqa: E402,F401
