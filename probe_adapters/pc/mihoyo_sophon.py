"""Bounded probes for registered official Sophon compressed manifest files."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from backend.catalog_registry import OFFICIAL_SOPHON_HOSTS

NAME = "mihoyo_sophon_pc"
URL_TIME = True
_GAME_HOSTS = {
    "hk4e": "autopatchcn.yuanshen.com",
    "hkrpg": "autopatchcn.bhsr.com",
    "nap": "autopatchcn.juequling.com",
    "bh3": "autopatchcn.bh3.com",
    "hyg": "autopatchcn.hygxbgd.com",
}
_PATH = re.compile(
    r"/download/update/manifests/(?:[A-Za-z0-9_-][A-Za-z0-9._-]*/)+"
    r"manifest_[A-Za-z0-9]+(?:_[A-Za-z0-9]+)*"
)
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


def matches(vendor: str | None, game_id: str | None, url: str) -> bool:
    if not isinstance(url, str) or any(ord(char) <= 32 or ord(char) == 127 for char in url):
        return False
    # Current official recipes use no suffix. Do not persist signed or sensitive queries.
    if "?" in url or "#" in url:
        return False
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and port in (None, 443)
        and parsed.username is None
        and parsed.password is None
        and (not vendor or vendor == "mihoyo")
        and parsed.hostname in OFFICIAL_SOPHON_HOSTS
        and (game_id is None or parsed.hostname == _GAME_HOSTS.get(game_id))
        and _PATH.fullmatch(parsed.path) is not None
    )


def availability(
    status: int,
    filename: str,
    prefix: bytes,
    *,
    observed_size: int | None = None,
    expected_size: int | None = None,
    transport_returncode: int = 0,
    **_: object,
) -> bool | None:
    if status in {404, 410}:
        return False
    if status not in {200, 206} or transport_returncode not in {0, 63}:
        return None
    if not prefix.startswith(ZSTD_MAGIC):
        return None
    if type(observed_size) is not int or observed_size <= 0:
        return None
    if expected_size is None:
        return True
    if type(expected_size) is not int or expected_size <= 0:
        return None
    return True if observed_size == expected_size else None
