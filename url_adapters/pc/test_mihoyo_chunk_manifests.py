import json
import hashlib
import os
import subprocess
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from backend.schema_v2 import artifact_id, validate_v2_record
from backend.version_store import VersionStoreError, persist_v2_record
from url_adapters.common import AdapterError
from url_adapters.pc import mihoyo_chunk_manifests as chunks
from url_adapters.pc import mihoyo_game_packages
from url_adapters.pc.mihoyo_package_organizer import GAME_IDENTITIES, MihoyoPackageCollection, package_source_url


SECRET = "SECRET_NOT_FOR_OUTPUT"
MANIFEST_RAW = b"\x0a\x0b\x0a\x01a\x20\x01\x2a\x04hash"
# One file 'a' of size 1, no chunks; a genuine zstd frame containing protobuf.
MANIFEST_BYTES = bytes.fromhex("28b52ffd200d6900000a0b0a016120012a0468617368")


def manifest(matching_field="game", marker="1"):
    return {
        "category_id": "7", "category_name": "main",
        "manifest": {"id": f"manifest-{marker}", "checksum": f"checksum-{marker}",
                     "compressed_size": "10", "uncompressed_size": 20},
        "matching_field": matching_field,
        "stats": {"compressed_size": "11", "file_count": 2, "chunk_count": "3"},
        "deduplicated_stats": {"chunk_count": "1"},
        "manifest_download": {"url_prefix": "https://cdn.example.test/manifests/",
                              "url_suffix": ".bin", "compression": 0, "encryption": 1,
                              "password": SECRET},
        "chunk_download": {"url_prefix": "https://cdn.example.test/chunks/",
                           "compression": 0, "encryption": 0, "password": SECRET},
    }


def hyg_manifest(matching_field="game", marker="1"):
    item = manifest(matching_field, marker)
    item["manifest"]["id"] = f"manifest_{marker}_{'a' * 32}"
    item["manifest"]["checksum"] = hashlib.md5(MANIFEST_RAW).hexdigest()
    item["manifest"]["compressed_size"] = str(len(MANIFEST_BYTES))
    item["manifest"]["uncompressed_size"] = str(len(MANIFEST_RAW))
    item["stats"] = {"compressed_size": "0", "uncompressed_size": "1", "file_count": "1", "chunk_count": "0"}
    item["deduplicated_stats"] = dict(item["stats"])
    for field, path in (("manifest_download", "manifests"), ("chunk_download", "chunks")):
        item[field] = {"url_prefix": f"https://autopatchcn.hygxbgd.com/download/update/{path}/game/date/1.0.0/build",
                       "url_suffix": "", "compression": 1, "encryption": 0}
    return item


def responses(game_id="hk4e", tag=None, manifests=None):
    if tag is None:
        tag = "1.0.0" if game_id == "hyg" else "5.5.0"
    hoyoplay_id, biz = GAME_IDENTITIES[game_id]
    branches = {"retcode": 0, "data": {"game_branches": [{
        "game": {"id": hoyoplay_id, "biz": biz},
        "main": {"branch": "main", "package_id": "package-id", "password": SECRET,
                 "tag": tag, "diff_tags": [] if game_id == "hyg" else ["5.4.0"]},
    }]}}
    build = {"retcode": 0, "data": {"build_id": "build-id", "tag": tag,
                                      "manifests": manifests if manifests is not None else [hyg_manifest() if game_id == "hyg" else manifest()]}}
    return branches, build


def collection(game_id="hk4e", tag=None, manifests=None):
    if tag is None:
        tag = "1.0.0" if game_id == "hyg" else "5.5.0"
    _, build = responses(game_id, tag, manifests)
    return chunks.MihoyoChunkCollection(
        game_id=game_id, hoyoplay_game_id=GAME_IDENTITIES[game_id][0], branch="main",
        package_id="package-id", tag=tag, diff_tags=[] if game_id == "hyg" else ["5.4.0"], build_id="build-id",
        manifests=build["data"]["manifests"],
    )


def package_collection(game_id="hk4e", version="5.5.0"):
    hoyoplay_id, biz = GAME_IDENTITIES[game_id]
    return MihoyoPackageCollection(
        game_id=game_id, hoyoplay_game_id=hoyoplay_id, source_url=package_source_url(game_id),
        payload={"retcode": 0, "data": {"game_packages": [{
            "game": {"id": hoyoplay_id, "biz": biz},
            "main": {"major": {"version": version, "game_pkgs": [{
                "url": f"https://cdn.example.test/Game_{version}.zip", "md5": "a" * 32,
                "size": "12", "decompressed_size": "20",
            }], "audio_pkgs": []}, "patches": []}, "pre_download": None,
        }]}},
    )


class ChunkCollectionTests(unittest.TestCase):
    def test_hyg_identity_and_all_five_official_components(self):
        self.assertEqual(GAME_IDENTITIES["hyg"], ("ERYDdvf0w8", "hyg_cn"))
        items = [hyg_manifest(language, str(index)) for index, language in enumerate(("game", "zh-cn", "en-us", "ja-jp", "ko-kr"))]
        document = chunks.organize(collection("hyg", "1.0.0", items))
        self.assertEqual(document["domain_id"], "hyg-pc")
        self.assertEqual(document["version"], "1.0.0")
        self.assertEqual(document["diff_tags"], [])
        self.assertEqual([(item["component"], item["language"]) for item in document["manifests"]],
                         [("game", None), ("voice", "zh-cn"), ("voice", "en-us"), ("voice", "ja-jp"), ("voice", "ko-kr")])
        self.assertNotIn(SECRET, json.dumps(document))
        branches, build = responses("hyg", tag="1.0.0", manifests=items)
        self.assertEqual(branches["data"]["game_branches"][0]["game"], {"id": "ERYDdvf0w8", "biz": "hyg_cn"})
        with patch.object(chunks, "read_small", side_effect=[json.dumps(branches), json.dumps(build)]):
            result = chunks.collect("hyg")
        self.assertEqual((result.hoyoplay_game_id, result.tag, result.diff_tags), ("ERYDdvf0w8", "1.0.0", []))

    def test_collect_registered_ids_and_keeps_secret_only_in_second_request(self):
        for game_id in GAME_IDENTITIES:
            branches, build = responses(game_id)
            with self.subTest(game_id=game_id), patch.object(
                chunks, "read_small", side_effect=[json.dumps(branches), json.dumps(build)]
            ) as reader:
                result = chunks.collect(game_id, 3)
            self.assertEqual(parse_qs(urlsplit(reader.call_args_list[0].args[0]).query), {
                "launcher_id": ["jGHBHlcOq1"], "game_ids[]": [GAME_IDENTITIES[game_id][0]],
            })
            build_query = parse_qs(urlsplit(reader.call_args_list[1].args[0]).query)
            self.assertEqual(build_query["password"], [SECRET])
            self.assertEqual(build_query["plat_app"], ["ddxf5qt290cg"])
            self.assertNotIn(SECRET, repr(result))
            self.assertEqual(result.source_url, chunks.BUILD_URL)

    def test_collect_and_organize_preserve_utf8_metadata_from_curl(self):
        category_name = "中文语音 🎙"
        branches, build = responses(manifests=[{**manifest("zh-cn"), "category_name": category_name}])
        diff_tag = "5.4.0 中文"
        branches["data"]["game_branches"][0]["main"]["diff_tags"] = [diff_tag]
        replies = [
            subprocess.CompletedProcess(
                ["curl"], 0, stdout=json.dumps(payload, ensure_ascii=False).encode("utf-8"), stderr=b""
            )
            for payload in (branches, build)
        ]
        with patch("url_adapters.common.subprocess.run", side_effect=replies):
            result = chunks.collect("hk4e")
        self.assertEqual(result.diff_tags, [diff_tag])
        self.assertEqual(result.manifests[0]["category_name"], category_name)
        item = chunks.organize(result)["manifests"][0]
        self.assertEqual(item["category"], {"id": 7, "name": category_name})
        self.assertEqual((item["component"], item["language"]), ("voice", "zh-cn"))

    def test_collect_rejects_invalid_json_response_and_build_shape(self):
        branches, build = responses()
        cases = [(["{"], "getGameBranches"),
                 ([json.dumps(branches), "{"], "getBuild"),
                 (['"\xff"'], "getGameBranches"),
                 ([json.dumps(branches), '"\xff"'], "getBuild"),
                 ([json.dumps({"retcode": None, "data": {}})], "retcode"),
                 ([json.dumps({"retcode": 0})], "data"),
                 ([json.dumps({"retcode": 0, "data": []})], "data")]
        for side_effect, message in cases:
            with self.subTest(message=message), patch.object(chunks, "read_small", side_effect=side_effect), self.assertRaisesRegex(AdapterError, message):
                chunks.collect("hk4e")
        bad_builds = [{**build, "data": {**build["data"], "tag": "other"}},
                      {**build, "data": {**build["data"], "manifests": []}},
                      {**build, "data": {**build["data"], "build_id": ""}}]
        for bad in bad_builds:
            with self.subTest(bad=bad["data"]), patch.object(
                chunks, "read_small", side_effect=[json.dumps(branches), json.dumps(bad)]
            ), self.assertRaises(AdapterError):
                chunks.collect("hk4e")
        wrong = json.loads(json.dumps(branches))
        wrong["data"]["game_branches"][0]["game"]["biz"] = "hk4e_global"
        with patch.object(chunks, "read_small", return_value=json.dumps(wrong)), self.assertRaisesRegex(AdapterError, "唯一 main"):
            chunks.collect("hk4e")

    def test_direct_collection_identity_and_safe_tag_are_strict(self):
        base = collection()
        invalid = [(object(), "类型"), (replace(base, game_id="unknown"), "不支持"),
                   (replace(base, hoyoplay_game_id="wrong"), "不匹配"),
                   (replace(base, branch=""), "branch"),
                   (replace(base, source_url="https://third-party.test"), "source_url"),
                   (replace(base, diff_tags=[""]), "diff_tags"), (replace(base, manifests=[]), "manifests")]
        for value, message in invalid:
            with self.subTest(message=message), self.assertRaisesRegex(AdapterError, message):
                chunks.organize(value)
        for tag in ("..", "bad.", "bad ", "bad\x01", "COM1", "bad/name"):
            with self.subTest(tag=tag), self.assertRaisesRegex(AdapterError, "tag"):
                chunks.organize(replace(base, tag=tag))


class ChunkOrganizationTests(unittest.TestCase):
    def test_organize_normalizes_components_numbers_and_removes_secrets(self):
        source = collection(manifests=[manifest("game", "g"), manifest("zh-cn", "v"), manifest("resource", "r")])
        document = chunks.organize(source)
        items = document["manifests"]
        self.assertEqual([(item["component"], item["language"]) for item in items],
                         [("game", None), ("voice", "zh-cn"), ("resource", None)])
        self.assertEqual(items[0]["category"]["id"], 7)
        self.assertEqual(items[0]["manifest"]["compressed_size"], 10)
        self.assertEqual(items[0]["stats"]["chunk_count"], 3)
        self.assertEqual(items[0]["deduplicated_stats"]["chunk_count"], 1)
        for item in items:
            for recipe in (item["manifest_download"], item["chunk_download"]):
                self.assertEqual(set(recipe), {"url_prefix", "url_suffix", "compression", "encryption"})
        serialized = json.dumps(document, ensure_ascii=False)
        self.assertNotIn(SECRET, serialized)
        self.assertNotIn("password", serialized)
        record = chunks._record(source)
        validate_v2_record(record)
        self.assertNotIn(SECRET, json.dumps(record, ensure_ascii=False))

    def test_organize_rejects_invalid_manifest_stats_and_recipes(self):
        base = manifest()
        invalid = [({**base, "manifest": None}, "manifest"), ({**base, "stats": []}, "stats"),
                   ({key: value for key, value in base.items() if key != "manifest_download"}, "manifest_download"),
                   ({**base, "manifest_download": {"url_prefix": "http://bad"}}, "https URL"),
                   ({**base, "manifest_download": {"url_prefix": "https://user:secret@cdn.test"}}, "https URL"),
                   ({**base, "chunk_download": {"url_prefix": "https://cdn.test", "compression": True}}, "compression")]
        for item, message in invalid:
            with self.subTest(message=message), self.assertRaisesRegex(AdapterError, message):
                chunks.organize(collection(manifests=[item]))


class ChunkPersistenceTests(unittest.TestCase):
    def setUp(self):
        sender = patch("backend.telegram_notify._send_one", side_effect=AssertionError("unit tests must not send Telegram"))
        self.telegram_send = sender.start()
        notifier = patch("backend.admin_operations.notify_operation")
        self.notify_operation = notifier.start()
        self.operation_managers = []
        def cleanup():
            for manager in self.operation_managers:
                if not manager.shutdown():
                    self.fail("operation worker still running; notification mocks retained")
            notifier.stop()
            sender.stop()
        self.addCleanup(cleanup)

    def test_hyg_five_manifest_resources_use_compressed_md5_and_stable_identity(self):
        items = [hyg_manifest(language, str(index)) for index, language in enumerate(("game", "zh-cn", "en-us", "ja-jp", "ko-kr"))]
        source = collection("hyg", "1.0.0", items)
        with tempfile.TemporaryDirectory() as directory, patch("backend.manifest_readers.HttpUpstream.get_bytes", return_value=(MANIFEST_BYTES, {})) as reader:
            root = Path(directory)
            path = chunks.discover_collection(source, root, timeout=7)
            record = json.loads(path.read_text())
            current = {"state": "available", "checked_at": "2026-12-01T00:00:00Z", "http_code": 206}
            record["artifacts"][0]["urls"][0]["current"] = current
            persist_v2_record(record, root)
            chunks.discover_collection(replace(source, manifests=list(reversed(items))), root)
            refreshed = json.loads(path.read_text())
        self.assertEqual(len(record["artifacts"]), 5)
        expected = hashlib.md5(MANIFEST_BYTES).hexdigest()
        ids = {a["name"]: a["artifact_id"] for a in record["artifacts"]}
        self.assertEqual(ids, {a["name"]: a["artifact_id"] for a in refreshed["artifacts"]})
        for artifact in refreshed["artifacts"]:
            self.assertEqual(artifact["kind"], "resource")
            self.assertEqual(artifact["component"], "resource")
            self.assertEqual(artifact["size"], len(MANIFEST_BYTES))
            self.assertEqual(artifact["checksum"], {"md5": expected})
            self.assertNotEqual(artifact["checksum"]["md5"], hashlib.md5(MANIFEST_RAW).hexdigest())
            self.assertEqual(artifact["artifact_id"], artifact_id(artifact, refreshed))
            self.assertNotIn("package_type", artifact)
            self.assertNotIn("delivery_mode", artifact)
        selected = next(a for a in refreshed["artifacts"] if a["artifact_id"] == record["artifacts"][0]["artifact_id"])
        self.assertEqual(selected["urls"][0]["current"], current)
        self.assertEqual(reader.call_count, 10)
        self.assertEqual(reader.call_args.kwargs["expected_size"], len(MANIFEST_BYTES))

    def test_hyg_refresh_appends_new_manifests_and_preserves_manual_resources_and_currents(self):
        from backend.indexes import index_entry
        from backend.public_projection import version_summary

        source = collection("hyg", "1.0.0")
        with tempfile.TemporaryDirectory() as directory, patch("backend.manifest_readers.HttpUpstream.get_bytes", return_value=(MANIFEST_BYTES, {})):
            root = Path(directory)
            path = chunks.discover_collection(source, root)
            record = json.loads(path.read_text())
            manual = {
                "kind": "resource", "component": "resource", "name": "user/resource.bin",
                "size": 123, "checksum": {"md5": "b" * 32},
                "urls": [{"url": "https://example.invalid/resource.bin", "provider": "user", "source_kind": "manual", "priority": 0}],
                "source": {"source_kind": "manual", "source_name": "user-added"},
            }
            manual["artifact_id"] = artifact_id(manual, record)
            record["artifacts"].append(manual)
            record["artifacts"][0]["urls"][0]["current"] = {"state": "available", "http_code": 206, "checked_at": "2026-12-01T00:00:00Z"}
            record["artifacts"][0]["urls"].append({
                "url": "https://example.invalid/manual-manifest", "provider": "user", "source_kind": "manual", "priority": 1,
                "current": {"state": "unknown"},
            })
            persist_v2_record(record, root)
            chunks.discover_collection(replace(source, manifests=[hyg_manifest(marker="new")]), root)
            refreshed = json.loads(path.read_text())
        self.assertEqual(refreshed["artifacts"][:2], record["artifacts"])
        self.assertEqual(len(refreshed["artifacts"]), 3)
        self.assertIn("manifest_new_", refreshed["artifacts"][-1]["name"])
        self.assertNotIn(refreshed["artifacts"][-1]["artifact_id"], {a["artifact_id"] for a in record["artifacts"]})
        self.assertEqual(index_entry(refreshed, "windows")["size"], 123)
        self.assertEqual(version_summary(refreshed)["packed_size"], 123)

    def test_hyg_invalid_recipe_or_manifest_leaves_all_existing_files_unchanged(self):
        from backend.manifest_readers import ManifestUpstream

        source = collection("hyg", "1.0.0", [hyg_manifest("game", "1"), hyg_manifest("en-us", "2")])
        invalid = []
        for field, value in (("compression", 0), ("encryption", 1), ("url_suffix", "?password=secret")):
            item = hyg_manifest()
            item["manifest_download"][field] = value
            invalid.append(replace(source, manifests=[item]))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch("backend.manifest_readers.HttpUpstream.get_bytes", return_value=(MANIFEST_BYTES, {})):
                path = chunks.discover_collection(source, root)
            before = {p: p.read_bytes() for p in root.rglob("*.json")}
            for bad in invalid:
                with patch("backend.manifest_readers.HttpUpstream.get_bytes") as reader, self.assertRaises(AdapterError):
                    chunks.discover_collection(bad, root)
                reader.assert_not_called()
            for failure in (ManifestUpstream("failed"), (b"x" * len(MANIFEST_BYTES), {}),
                            (MANIFEST_BYTES + b"x", {}), (MANIFEST_BYTES[:4] + b"x" * (len(MANIFEST_BYTES) - 4), {})):
                with patch("backend.manifest_readers.HttpUpstream.get_bytes", side_effect=[(MANIFEST_BYTES, {}), failure]), self.assertRaises(AdapterError):
                    chunks.discover_collection(replace(source, build_id="changed"), root)
            checksum_mismatch = hyg_manifest("en-us", "2")
            checksum_mismatch["manifest"]["checksum"] = "f" * 32
            with patch("backend.manifest_readers.HttpUpstream.get_bytes", return_value=(MANIFEST_BYTES, {})), self.assertRaisesRegex(AdapterError, "内容校验"):
                chunks.discover_collection(replace(source, manifests=[hyg_manifest("game", "1"), checksum_mismatch]), root)
            invalid_protobuf = b"\xff" * len(MANIFEST_RAW)
            invalid_body = MANIFEST_BYTES[:9] + invalid_protobuf
            invalid_item = hyg_manifest()
            invalid_item["manifest"]["checksum"] = hashlib.md5(invalid_protobuf).hexdigest()
            with patch("backend.manifest_readers.HttpUpstream.get_bytes", return_value=(invalid_body, {})), self.assertRaisesRegex(AdapterError, "内容校验"):
                chunks.discover_collection(replace(source, manifests=[invalid_item]), root)
            stats_mismatch = hyg_manifest()
            stats_mismatch["stats"]["file_count"] = 2
            with patch("backend.manifest_readers.HttpUpstream.get_bytes", return_value=(MANIFEST_BYTES, {})), self.assertRaisesRegex(AdapterError, "内容校验"):
                chunks.discover_collection(replace(source, manifests=[stats_mismatch]), root)
            self.assertEqual({p: p.read_bytes() for p in root.rglob("*.json")}, before)
            self.assertTrue(path.is_file())

    def test_hyg_metadata_does_not_become_full_game_size_and_scheduled_probe_only_changes_current(self):
        from backend.admin_operations import OperationManager
        from backend.admin_probe import candidates, probe_records
        from backend.admin_state import AdminStateStore
        from backend.indexes import index_entry
        from backend.public_projection import version_summary
        from probe_adapters.common import ProbeObservation

        source = collection("hyg", "1.0.0", [hyg_manifest(language, str(i)) for i, language in enumerate(("game", "zh-cn", "en-us", "ja-jp", "ko-kr"))])
        def observation(url, timeout):
            return ProbeObservation(206, {"content-range": f"bytes 0-3/{len(MANIFEST_BYTES)}"}, url, MANIFEST_BYTES[:4])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "data"
            with patch("backend.manifest_readers.HttpUpstream.get_bytes", return_value=(MANIFEST_BYTES, {})):
                path = chunks.discover_collection(source, root)
            record = json.loads(path.read_text())
            self.assertEqual(len(list(candidates(record))), 5)
            self.assertIsNone(index_entry(record, "windows")["size"])
            self.assertEqual(version_summary(record)["packed_size"], 0)
            self.assertEqual(version_summary(record)["artifact_kinds"]["resource"]["size"], 5 * len(MANIFEST_BYTES))
            manager = OperationManager(AdminStateStore(Path(directory) / "state"), root)
            self.operation_managers.append(manager)
            try:
                with patch("probe_adapters.service.probe_url", side_effect=observation):
                    manual = probe_records(root, [(path, record)], 3, 1)
                    self.assertEqual(manual["available"], 5, manual)
                    manager.start(["probe"], ["hyg"], "pc", 3, 1, scheduled_mode="full")
                    for _ in range(300):
                        finished = manager.latest()
                        if finished["status"] not in {"running", "cancelling"}:
                            break
                        time.sleep(0.01)
                    else:
                        self.fail("scheduled probe did not finish")
            finally:
                self.assertTrue(manager.shutdown())
            self.assertEqual(finished["result"]["probe"]["available"], 5, finished)
            saved = json.loads(path.read_text())
            for artifact in saved["artifacts"]:
                self.assertEqual(artifact["urls"][0].pop("current")["state"], "available")
            self.assertEqual(saved, record)
            self.notify_operation.assert_called_once()
            payload = self.notify_operation.call_args.args[0]
            self.assertEqual({item["version"] for item in payload["probe"]["items"]}, {"1.0.0"})
            self.telegram_send.assert_not_called()

    def test_chunk_refresh_preserves_existing_artifacts_and_provenance(self):
        source = collection()
        existing = chunks._record(source)
        artifact = {"kind": "package", "component": "game", "package_type": "full",
                    "delivery_mode": "archive", "name": "Game.zip", "urls": [{
                        "url": "https://cdn.example.test/Game.zip", "provider": "mihoyo",
                        "source_kind": "official", "priority": 0}]}
        artifact["artifact_id"] = artifact_id(artifact, existing)
        existing["artifacts"] = [artifact]
        existing["provenance"] = {"source_kind": "manual", "source_name": "keep"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            persist_v2_record(existing, root)
            path = chunks.discover_collection(source, root)
            updated = json.loads(path.read_text(encoding="utf-8"))
            document = json.loads((root / "mihoyo/hk4e/pc/chunk-manifests/5.5.0.json").read_text(encoding="utf-8"))
        self.assertEqual(updated["artifacts"], existing["artifacts"])
        self.assertEqual(updated["provenance"], existing["provenance"])
        self.assertEqual(updated["references"][0]["build_id"], "build-id")
        validate_v2_record(updated)
        self.assertNotIn(SECRET, json.dumps(document, ensure_ascii=False))

    def test_archive_refresh_preserves_existing_chunk_reference(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            chunks.discover_collection(collection(), root)
            path = mihoyo_game_packages.discover_collection(package_collection(), root)
            record = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(record["references"][0]["kind"], "chunk_manifest")
        self.assertEqual(record["references"][0]["build_id"], "build-id")
        self.assertEqual({item["kind"] for item in record["artifacts"]}, {"package"})

    def test_record_failure_leaves_old_record_unchanged_and_manifest_orphan(self):
        source = collection()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            record_path = persist_v2_record(chunks._record(source), root)
            before = record_path.read_bytes()
            with patch.object(chunks, "persist_v2_record", side_effect=VersionStoreError("blocked")):
                with self.assertRaisesRegex(AdapterError, "blocked"):
                    chunks.discover_collection(source, root)
            self.assertEqual(record_path.read_bytes(), before)
            manifest_path = root / "mihoyo/hk4e/pc/chunk-manifests/5.5.0.json"
            self.assertEqual(json.loads(manifest_path.read_text(encoding="utf-8"))["build_id"], "build-id")

    def test_atomic_replace_failure_keeps_previous_manifest_and_cleans_temp(self):
        source = collection()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            chunks.discover_collection(source, root)
            target = root / "mihoyo/hk4e/pc/chunk-manifests/5.5.0.json"
            before = target.read_bytes()
            with patch.object(chunks.os, "replace", side_effect=OSError("replace failed")):
                with self.assertRaisesRegex(AdapterError, "安全写入"):
                    chunks.discover_collection(replace(source, build_id="new-build"), root)
            self.assertEqual(target.read_bytes(), before)
            self.assertEqual(list(target.parent.glob(target.name + ".*")), [])

    def test_symlinked_output_directory_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as external:
            root = Path(directory)
            try:
                os.symlink(external, root / "mihoyo", target_is_directory=True)
            except (OSError, NotImplementedError) as error:
                self.skipTest(f"symlink creation unavailable: {error}")
            with self.assertRaisesRegex(AdapterError, "不安全"):
                chunks.discover_collection(collection(), root)


if __name__ == "__main__":
    unittest.main()
