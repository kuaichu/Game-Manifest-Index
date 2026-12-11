"""Collect official Silver Palace (Happy Elements) CN PC manifests via Launcher V7 API."""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import ssl
import time
from urllib.error import URLError
from urllib.parse import unquote
from urllib.request import Request, urlopen
import uuid

import certifi
from Crypto.Cipher import AES
from Crypto.Protocol.DH import key_agreement
from Crypto.PublicKey import ECC
from Crypto.Util.Padding import unpad

from backend.fs_safety import atomic_write_text
from backend.schema_v2 import artifact_id, validate_v2_record
from backend.version_store import persist_v2_record, v2_record_path
from url_adapters.common import AdapterError, print_error

GAME_DATA_URL = "https://launch-server-ob.leyuansu.com/api/v2/launch/getGameDataV7"
SERVICE_NAME = "launch-server"
SERVER_PUB_B64 = (
    "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEQ8VBykKJbU402qE1GM6+3Z7D4P+PDhuzi9ibuJzpNXCtsThy"
    "+I4c5DQhzA9OkjWq3QU+4TFoXU3f4lluzsACPg=="
)
SIGN_KEY_ENV = "GMI_SILVERPALACE_SIGN_KEY"
MANIFEST_IV_ENV = "GMI_SILVERPALACE_MANIFEST_IV"


def _ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=certifi.where())


def _load_crypto_env() -> tuple[bytes, bytes, bytes]:
    sign_key_raw = os.environ.get(SIGN_KEY_ENV, "").strip()
    iv_raw = os.environ.get(MANIFEST_IV_ENV, "").strip()
    if not sign_key_raw or not iv_raw:
        raise AdapterError(f"请在运行环境设置 {SIGN_KEY_ENV} 和 {MANIFEST_IV_ENV}")
    sign_key = sign_key_raw.encode("ascii")
    aes_key = base64.b64decode(sign_key)
    aes_iv = iv_raw.encode("ascii") if len(iv_raw) == 16 else base64.b64decode(iv_raw)
    return sign_key, aes_key, aes_iv


def _post_v7(payload: dict, sign_key: bytes, timeout: int) -> dict:
    server_pub = ECC.import_key(base64.b64decode(SERVER_PUB_B64))
    client_priv = ECC.generate(curve="P-256")
    client_pub_b64 = base64.b64encode(client_priv.public_key().export_key(format="DER")).decode("ascii")
    session_key = key_agreement(
        static_priv=client_priv,
        static_pub=server_pub,
        kdf=lambda shared: hashlib.sha256(shared).digest(),
    )

    plaintext = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    nonce = os.urandom(12)
    ciphertext, tag = AES.new(session_key, AES.MODE_GCM, nonce=nonce).encrypt_and_digest(plaintext)
    body = base64.b64encode(nonce + ciphertext + tag)

    ts = str(int(time.time()))
    req_nonce = str(uuid.uuid4())
    body_hash = hashlib.sha256(body).hexdigest()
    sig_msg = f"{SERVICE_NAME}\n{ts}\n{req_nonce}\n{body_hash}".encode("utf-8")
    sign = hmac.new(sign_key, sig_msg, hashlib.sha256).hexdigest()

    headers = {
        "Content-Type": "application/json",
        "Lys-Client-Pub": client_pub_b64,
        "Lys-Sign": sign,
        "Lys-Timestamp": ts,
        "Lys-Nonce": req_nonce,
        "Lys-Service": SERVICE_NAME,
        "lys-request-base64encoded": "true",
    }
    try:
        with urlopen(Request(GAME_DATA_URL, data=body, headers=headers), timeout=timeout, context=_ssl_context()) as resp:
            envelope = json.loads(resp.read().decode("utf-8"))
    except (OSError, URLError, ValueError) as err:
        raise AdapterError(f"无法请求白银之城官方 PC V7 接口：{err}") from err
    if envelope.get("code") != 0 or not envelope.get("data"):
        raise AdapterError(f"白银之城 V7 接口返回失败：{envelope}")
    raw = base64.b64decode(envelope["data"])
    decrypted = AES.new(session_key, AES.MODE_GCM, nonce=raw[:12]).decrypt_and_verify(raw[12:-16], raw[-16:])
    return json.loads(decrypted.decode("utf-8"))


def _fetch_encrypted_manifest(url: str, aes_key: bytes, aes_iv: bytes, timeout: int) -> dict:
    try:
        with urlopen(Request(url), timeout=timeout, context=_ssl_context()) as resp:
            envelope = json.loads(resp.read().decode("utf-8"))
    except (OSError, URLError, ValueError) as err:
        raise AdapterError(f"无法下载官方清单 {url}：{err}") from err
    ct = base64.b64decode(envelope["encryptData"])
    pt = unpad(AES.new(aes_key, AES.MODE_CBC, aes_iv).decrypt(ct), AES.block_size)
    return json.loads(pt.decode("utf-8"))


def _cdn_candidates(cdns: list[str], rel_path: str = "") -> list[dict]:
    rel = rel_path.lstrip("/")
    return [
        {
            "url": f"{cdn.rstrip('/')}/{rel}" if rel else f"{cdn.rstrip('/')}/",
            "provider": "happyelements",
            "source_kind": "official",
            "priority": idx,
        }
        for idx, cdn in enumerate(cdns)
    ]


def _source(name: str, url: str) -> dict:
    return {"source_kind": "official_sync", "source_name": name, "source_url": url}


def discover(
    game_id: str = "silverpalace",
    output_root: Path = Path("data"),
    timeout: int = 30,
) -> Path:
    sign_key, aes_key, aes_iv = _load_crypto_env()
    game_data = _post_v7(
        {
            "appId": "silver",
            "baseVersion": "",
            "clientIp": "0.0.0.0",
            "env": "cn_release",
            "region": "cn",
            "launchPlatform": "official",
        },
        sign_key,
        timeout,
    )
    version = game_data["version"]["current"]
    cdns = game_data["mainPackageCdnNodes"]
    primary_cdn = cdns[0].rstrip("/") + "/"

    full_rel = game_data["fullPackageManifest"]["manifestFileUrl"]
    files_rel = game_data["fileListManifest"]["manifestFileUrl"]
    full_manifest = _fetch_encrypted_manifest(primary_cdn + full_rel, aes_key, aes_iv, timeout)
    file_manifest = _fetch_encrypted_manifest(primary_cdn + files_rel, aes_key, aes_iv, timeout)

    artifacts = [
        {
            "kind": "package",
            "component": "game",
            "package_type": "segment",
            "delivery_mode": "direct",
            "name": chunk["file_name"],
            "part": chunk["index"],
            "size": chunk["size"],
            "checksum": {"md5": chunk["full_md5"].lower()},
            "urls": _cdn_candidates(cdns, chunk["url"]),
            "source": _source("Happy Elements PC fullPackageManifest", primary_cdn + full_rel),
        }
        for chunk in full_manifest["full_package"]["chunks"]
    ]

    resources = [
        {
            "dest": entry["file_path"],
            "md5": entry["full_md5"].lower(),
            "size": entry["size"],
            "object": unquote(entry["url"]),
        }
        for entry in file_manifest["files"]
    ]
    total_files_size = sum(item["size"] for item in resources)
    sidecar_rel = f"manifests/{version}/file_list.json"

    artifacts.append(
        {
            "kind": "package",
            "component": "game",
            "package_type": "full",
            "delivery_mode": "file_manifest",
            "name": f"SilverPalace-{version}-file_list",
            "size": total_files_size,
            "decompressed_size": total_files_size,
            "manifest": {"path": sidecar_rel, "base_urls": _cdn_candidates(cdns)},
            "urls": _cdn_candidates(cdns, files_rel),
            "source": _source("Happy Elements PC fileListManifest", primary_cdn + files_rel),
        }
    )

    record = {
        "schema_version": 2,
        "vendor": "happyelements",
        "game_id": game_id,
        "domain_id": f"{game_id}-pc",
        "platform": "windows",
        "channel": "official",
        "version": version,
        "version_code": version,
        "file_time": None,
        "provenance": _source("Happy Elements PC Launcher getGameDataV7", GAME_DATA_URL),
        "artifacts": artifacts,
        "references": [],
    }
    for artifact in artifacts:
        artifact["artifact_id"] = artifact_id(artifact, record)
    validate_v2_record(record)

    sidecar_doc = {
        "schema_version": 1,
        "vendor": "happyelements",
        "game_id": game_id,
        "platform": "windows",
        "version": version,
        "resource": resources,
        "config": {
            "region": game_data.get("region"),
            "env": game_data.get("env"),
            "requiredDiskSpace": game_data.get("requiredDiskSpace"),
            "fullPackageManifest": game_data["fullPackageManifest"],
            "fileListManifest": game_data["fileListManifest"],
        },
        "provenance": _source("Happy Elements PC fileListManifest", primary_cdn + files_rel),
    }

    target = v2_record_path(record, output_root)
    sidecar_path = target.parent / sidecar_rel
    sidecar_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(sidecar_path, json.dumps(sidecar_doc, ensure_ascii=False, indent=2) + "\n")
    return persist_v2_record(
        record, output_root, preserve_artifacts=True, preserve_references=True, preserve_provenance=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="白银之城 国服 PC 官方清单采集")
    parser.add_argument("--output-root", type=Path, default=Path("data"))
    parser.add_argument("--timeout", type=int, default=30)
    args = parser.parse_args()
    try:
        print(discover("silverpalace", args.output_root, args.timeout).resolve())
        return 0
    except AdapterError as err:
        return print_error(err)


if __name__ == "__main__":
    raise SystemExit(main())
