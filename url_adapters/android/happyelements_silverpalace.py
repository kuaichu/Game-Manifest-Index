"""Collect the official Silver Palace (Happy Elements) CN Android APK."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
import re
import ssl
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

import certifi

from backend.android_record_compat import android_v2_current_from_result
from backend.schema_v2 import artifact_id
from backend.version_store import persist_v2_record
from probe_adapters.common import ProbeError, content_md5, content_size, file_time, probe_url
from url_adapters.common import AdapterError, print_error

SOURCE_URL = "https://hestore.happyelements.cn/api/he/download?appId=silver_androidcn_prod&source=KHNpZ21vYnx8KQ&platform=he"
_APK_NAME = re.compile(r"silverpalace-cn-(\d+(?:\.\d+)+)-he\.apk", re.I)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _resolve_apk_url(timeout: int) -> tuple[str, str, str]:
    opener = build_opener(_NoRedirect(), HTTPSHandler(context=ssl.create_default_context(cafile=certifi.where())))
    location = None
    try:
        with opener.open(Request(SOURCE_URL), timeout=timeout) as resp:
            location = resp.headers.get("Location")
    except HTTPError as err:
        location = err.headers.get("Location")
    except (OSError, URLError) as err:
        raise AdapterError(f"无法请求白银之城官方 Android 下载入口：{err}") from err
    if not location:
        raise AdapterError("白银之城官网未返回 Android APK 跳转地址")
    parsed = urlsplit(location)
    clean_url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
    filename = PurePosixPath(parsed.path).name
    match = _APK_NAME.fullmatch(filename)
    if not match:
        raise AdapterError(f"无法从 APK 文件名解析版本号：{filename}")
    return clean_url, filename, match[1]


def discover_v2(
    game_id: str,
    output_root: Path,
    timeout: int,
    version: str | None = None,
    version_code: int | None = None,
) -> Path:
    url, filename, discovered_version = _resolve_apk_url(timeout)
    if version is not None and version != discovered_version:
        raise AdapterError(f"指定版本与官方 APK 版本不一致：{discovered_version}")
    try:
        status, headers, final_url, prefix = probe_url(url, timeout)
    except ProbeError as err:
        raise AdapterError(f"无法读取官方 APK 元数据：{err}") from err
    size = content_size(status, headers)
    if status not in {200, 206} or not prefix.startswith(b"PK\x03\x04") or not size:
        raise AdapterError("官方 CDN 未返回有效的 Android APK")
    checksum = {
        k: v for k, v in {
            "crc64": headers.get("x-oss-hash-crc64ecma"),
            "md5": content_md5(headers.get("content-md5")),
        }.items() if v
    }
    current = android_v2_current_from_result({
        "available": True,
        "http_code": status,
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "etag": headers.get("etag", "").strip('"') or None,
        "crc64": checksum.get("crc64"),
        "last_modified": headers.get("last-modified"),
        "response_size": size,
    }, url)
    artifact = {
        "kind": "apk",
        "component": "game",
        "package_type": "full",
        "delivery_mode": "direct",
        "name": filename,
        "size": size,
        "urls": [{"url": url, "provider": "happyelements", "source_kind": "official", "priority": 0, "current": current}],
    }
    if checksum:
        artifact["checksum"] = checksum
    record = {
        "schema_version": 2,
        "vendor": "happyelements",
        "game_id": game_id,
        "domain_id": f"{game_id}-android",
        "platform": "android",
        "channel": "official",
        "version": discovered_version,
        "version_code": version_code,
        "file_time": file_time(url, headers, url_time=False),
        "provenance": {
            "source_kind": "official_sync",
            "source_name": "Happy Elements official Silver Palace download redirect",
            "source_url": SOURCE_URL,
        },
        "artifacts": [artifact],
        "references": [],
    }
    artifact["artifact_id"] = artifact_id(artifact, record)
    return persist_v2_record(
        record, output_root, preserve_artifacts=True, preserve_references=True, preserve_provenance=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="白银之城 国服 Android 官网采集")
    parser.add_argument("--output-root", type=Path, default=Path("data"))
    parser.add_argument("--timeout", type=int, default=30)
    args = parser.parse_args()
    try:
        print(discover_v2("silverpalace", args.output_root, args.timeout).resolve())
        return 0
    except AdapterError as err:
        return print_error(err)


if __name__ == "__main__":
    raise SystemExit(main())
