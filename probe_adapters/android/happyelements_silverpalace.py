"""Probe adapter for official Silver Palace (Happy Elements) Android APK URLs."""

from __future__ import annotations

from urllib.parse import urlsplit

NAME = "happyelements_silverpalace_apk"
URL_TIME = False
HOSTS = {"apksilvercdn.leyuansu.com"}


def matches(vendor: str | None, game_id: str | None, url: str) -> bool:
    parsed = urlsplit(url)
    return (
        parsed.scheme == "https"
        and parsed.hostname in HOSTS
        and (not vendor or vendor == "happyelements")
        and (not game_id or game_id == "silverpalace")
        and parsed.path.lower().startswith("/apkv2/")
        and parsed.path.lower().endswith(".apk")
    )


def availability(status: int, filename: str, prefix: bytes, **_: object) -> bool | None:
    if status in {404, 410}:
        return False
    if status not in {200, 206}:
        return None
    low = prefix.lower()
    if b"<html" in low or b"<!doctype" in low:
        return False
    if filename.lower().endswith(".apk") and prefix.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return True
    return None
