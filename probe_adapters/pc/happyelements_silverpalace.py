"""Probe adapter for official Silver Palace (Happy Elements) PC CDN URLs."""

from __future__ import annotations

from urllib.parse import urlsplit

NAME = "happyelements_silverpalace_pc"
URL_TIME = False
HOSTS = {
    "sppkgprod.happyelement.com.cn",
    "sppkgob.leyuansu.com",
    "sppkgob.happyelement.cn",
}


def matches(vendor: str | None, game_id: str | None, url: str) -> bool:
    parsed = urlsplit(url)
    return (
        parsed.scheme == "https"
        and parsed.hostname in HOSTS
        and (not vendor or vendor == "happyelements")
        and (not game_id or game_id == "silverpalace")
        and parsed.path.startswith(("/cli/app/", "/cn_release/"))
    )


def availability(
    status: int,
    filename: str,
    prefix: bytes,
    *,
    observed_size: int | None = None,
    expected_size: int | None = None,
    **_: object,
) -> bool | None:
    low = prefix.lower()
    if status in {404, 410} or (status in {200, 206} and (b"<html" in low or b"<!doctype" in low)):
        return False
    if status not in {200, 206} or not prefix:
        return None
    if expected_size and observed_size and observed_size != expected_size:
        return None
    return True
