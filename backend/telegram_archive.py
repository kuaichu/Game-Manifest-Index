"""Build a short, read-only Telegram summary of newly archived official versions."""

from __future__ import annotations

import html
import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from backend.api_contract import ApiContract
from backend.catalog_registry import GAME_CATALOG
from backend.inventory_loader import ApiFault, DomainData
from backend.manifest_projection import kuro_pack_name
from backend.manifest_readers import ManifestError, local_files
from backend.public_projection import safe_public_url

LOGGER = logging.getLogger(__name__)
LIMIT = 3900
_NAMES = {game: name for game, name, _ in GAME_CATALOG}
_QUALITIES = {"uhd": "极致", "hd": "高清", "sd": "流畅"}
_SENSITIVE_PATH = re.compile(
    r"(?i)(?:^|[/;?&])(?:access[-_]?token|token|password|passwd|secret|"
    r"signature|sign|auth(?:[-_]?key)?|key|credential)[=/]"
)


@dataclass
class _Metrics:
    kind: str
    file_count: int | None = None
    resource_size: int | None = None
    download_size: int | None = None
    bundles: dict[str, int] = field(default_factory=dict)
    packs: dict[str, int | None] = field(default_factory=dict)
    download_url: str | None = None


def _units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _link(url: str, label: str) -> str:
    return f'<a href="{html.escape(url)}">{label}</a>'


def _download_url(value: Any) -> str | None:
    safe = safe_public_url(value, allow_query=False)
    if (
        safe is None or any(ord(char) <= 32 or ord(char) == 127 for char in safe)
        or any(char in safe for char in "?#\\")
    ):
        return None
    path = unquote(urlsplit(safe).path)
    return None if _SENSITIVE_PATH.search(path) else safe


def _number(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _sum(values: list[int | None]) -> int | None:
    return sum(value for value in values if value is not None) if values and None not in values else None


def _size(value: int) -> str:
    for unit, divisor in (("GiB", 1024 ** 3), ("MiB", 1024 ** 2), ("KiB", 1024)):
        if value >= divisor:
            return f"{value / divisor:,.2f} {unit}"
    return f"{value:,} B"


def _change(label: str, current: Any, previous: Any = None, format_value=str) -> str:
    new = html.escape(format_value(current)) if current is not None else "UNKNOWN"
    old = html.escape(format_value(previous)) + " =&gt; " if previous is not None else ""
    return f"{label}：<code>{old}{new}</code>"


def _official(source: Any) -> bool:
    return isinstance(source, dict) and source.get("source_kind") == "official_sync"


def _visible_official(record: dict[str, Any]) -> bool:
    return record.get("is_visible") is not False and _official(record.get("provenance"))


def _game_artifacts(record: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    return [
        artifact for artifact in record["artifacts"]
        if artifact.get("kind") == kind and artifact.get("component") == "game"
        and artifact.get("package_type") in {"full", "segment"}
        and ("source" not in artifact or _official(artifact["source"]))
        and (
            artifact.get("delivery_mode") == "file_manifest" or _official(artifact.get("source"))
            or any(candidate["source_kind"] == "official" for candidate in artifact.get("urls", []))
        )
    ]


def _artifact_download(artifact: dict[str, Any]) -> str | None:
    urls = sorted(artifact.get("urls", []), key=lambda candidate: candidate["priority"])
    return next((url for candidate in urls if candidate["source_kind"] == "official"
                 and (url := _download_url(candidate.get("url"))) is not None), None)


def _chunk_metrics(service: ApiContract, domain: DomainData, record: dict[str, Any]) -> _Metrics:
    try:
        document = service.chunk_document(domain, record)
    except ApiFault:
        return _Metrics("chunks")
    if not _official(document.get("provenance")):
        return _Metrics("chunks")
    entries = [entry for entry in document["manifests"] if entry.get("component") == "game"]

    def total(key: str, *stat_fields: str) -> int | None:
        # Never sum a partial field or mix raw and deduplicated values.
        for field in stat_fields:
            values = [_number(stats.get(key)) if isinstance(stats := entry.get(field), dict) else None for entry in entries]
            if (amount := _sum(values)) is not None:
                return amount
        return None

    return _Metrics(
        "chunks", total("file_count", "stats", "deduplicated_stats"),
        # The size of assembled files differs from the extracted size of unique chunks.
        total("uncompressed_size", "stats"),
        total("compressed_size", "deduplicated_stats", "stats"),
    )


def _file_count(service: ApiContract, domain: DomainData, record: dict[str, Any], packages: list[dict[str, Any]]) -> int | None:
    if not packages or any(artifact.get("delivery_mode") != "file_manifest" for artifact in packages):
        return None
    paths = set()
    try:
        for artifact in packages:
            _, document, base_urls = service.package_document(domain, record, artifact["artifact_id"])
            paths.update(item["path"] for item in local_files(document, base_urls))
    except (ApiFault, ManifestError):
        return None
    return len(paths)


def _kuro_metrics(
    service: ApiContract, domain: DomainData, record: dict[str, Any], packs: dict[str, dict[str, Any]],
) -> _Metrics:
    common = packs.get("common")
    metrics = _Metrics(
        "kuro_packs",
        file_count=_file_count(service, domain, record, [common]) if common else None,
        packs={name: _number(artifact.get("size")) for name, artifact in packs.items()},
    )
    try:
        resource_packs = service.resource_packs(domain, record, common or next(iter(packs.values())))
    except (ApiFault, TypeError, ValueError):
        return metrics
    for bundle in (resource_packs or {}).get("bundles", []):
        name, members = bundle["name"], bundle["packs"]
        size = _number(bundle.get("size"))
        if (
            name.lower() in _QUALITIES and size is not None
            and len(set(members)) == len(members)
            and all(metrics.packs.get(member) is not None for member in members)
        ):
            metrics.bundles[name] = size
    return metrics


def _metrics(service: ApiContract, domain: DomainData, record: dict[str, Any]) -> _Metrics:
    if record["platform"] == "android":
        apk = next(iter(_game_artifacts(record, "apk")), {})
        return _Metrics("apk", download_size=_number(apk.get("size")), download_url=_artifact_download(apk))

    packages = _game_artifacts(record, "package")
    download_url = (
        _artifact_download(packages[0])
        if len(packages) == 1 and packages[0].get("package_type") == "full"
        and packages[0].get("delivery_mode") in {"archive", "direct"} else None
    )
    if any(
        reference.get("kind") == "chunk_manifest" and ("source" not in reference or _official(reference["source"]))
        for reference in record["references"]
    ):
        metrics = _chunk_metrics(service, domain, record)
        metrics.download_url = download_url
        return metrics

    if record["vendor"] == "kuro":
        packs = {name: artifact for artifact in packages if (name := kuro_pack_name(artifact)) is not None}
        if packs:
            return _kuro_metrics(service, domain, record, packs)

    return _Metrics(
        "packages",
        _file_count(service, domain, record, packages),
        _sum([_number(artifact.get("decompressed_size")) for artifact in packages]),
        _sum([_number(artifact.get("size")) for artifact in packages]),
        download_url=download_url,
    )


def _project_url(game: str, disk: str, version: str, metrics: _Metrics) -> str:
    view = "packages" if metrics.kind == "kuro_packs" else metrics.kind
    return f"https://gmi.yeque.top/games/{game}/{disk}/{version}/{view}"


def _version_link(game: str, disk: str, version: str, metrics: _Metrics) -> str:
    url = metrics.download_url
    # Keep both versions clickable even when an upstream URL is too long for Telegram.
    if url is None or _units(url) > 1024:
        url = _project_url(game, disk, version, metrics)
    return _link(url, html.escape(version))


def _message(game: str, disk: str, version: str, previous: str | None, current: _Metrics, before: _Metrics | None) -> str:
    name = html.escape(_NAMES.get(game, game))
    version_line = "版本："
    if previous is not None and before is not None:
        version_line += _version_link(game, disk, previous, before) + " =&gt; "
    version_line += _version_link(game, disk, version, current)
    lines = [f"<b>《{name}》{'PC' if disk == 'pc' else 'Android'} 更新</b>", version_line]
    if before is None or before.kind != current.kind:
        before = _Metrics(current.kind)

    if current.kind == "apk":
        lines.append(_change("APK 大小", current.download_size, before.download_size, _size))
        extras = []
    elif current.kind == "kuro_packs":
        lines.append(_change("文件数（仅公共包）", current.file_count, before.file_count, "{:,}".format))
        if current.bundles:
            lines.append("安装组合下载大小：")
            extras = [
                _change(f"{_QUALITIES[name.lower()]}（{name.upper()}）", size, before.bundles.get(name), _size)
                for name, size in sorted(current.bundles.items(), key=lambda item: list(_QUALITIES).index(item[0].lower()))
            ]
        else:
            lines.append("资源包下载大小：")
            extras = [
                _change(_QUALITIES.get(name, "公共包" if name == "common" else name), size, before.packs.get(name), _size)
                for name, size in sorted(current.packs.items())
            ]
    else:
        lines.extend([
            _change("文件数", current.file_count, before.file_count, "{:,}".format),
            _change("资源大小（解压）", current.resource_size, before.resource_size, _size),
            _change("下载大小", current.download_size, before.download_size, _size),
        ])
        extras = []

    project = _link(_project_url(game, disk, version, current), "项目页面")
    note = "统计仅含游戏本体，不含语音包。" if disk == "pc" and current.kind != "kuro_packs" else ""
    footer = [project, note + "大小采用二进制单位（1 GiB = 1024³ B）。"]
    used = _units("\n".join([*lines, *footer]))
    for line in extras:
        size = _units(line) + 1
        if used + size <= LIMIT:
            lines.append(line)
            used += size
    message = "\n".join([*lines, *footer])
    return message if used <= LIMIT else ""


def build_archive_messages(result: dict[str, Any], data_root: Path) -> list[str]:
    """Read canonical records and local sidecars without fetching or writing resources."""
    discover = result.get("discover", result)
    items = discover.get("items") if isinstance(discover, dict) else None
    if not isinstance(items, list):
        return []
    service = ApiContract(data_root)
    seen: set[tuple[str, str, str]] = set()
    sent: Counter[str] = Counter()
    messages = []
    for item in items:
        if not isinstance(item, dict) or item.get("ok") is not True or item.get("new") is not True or item.get("archived"):
            continue
        game, platform, version = (item.get(key) for key in ("game_id", "platform", "version"))
        if not all(isinstance(value, str) and value for value in (game, platform, version)) or platform not in {"windows", "android"}:
            continue
        identity = (game, platform, version)
        if identity in seen or sent[game] >= 4:
            continue
        seen.add(identity)
        try:
            disk = "pc" if platform == "windows" else "android"
            domain = service.domain(f"{game}-{disk}")
            record = service.record(domain, version)
            if not _visible_official(record):
                continue
            previous = item.get("previous_version")
            before = None
            if isinstance(previous, str) and previous != version:
                try:
                    old = service.record(domain, previous)
                except ApiFault:
                    previous = None
                else:
                    if _visible_official(old):
                        before = _metrics(service, domain, old)
                    else:
                        previous = None
            else:
                previous = None
            current = _metrics(service, domain, record)
            if message := _message(game, disk, version, previous, current, before):
                messages.append(message)
                sent[game] += 1
        except Exception:  # One invalid archive must not affect the inspection summary.
            LOGGER.warning("Telegram resource archive skipped: invalid_data")
    return messages
