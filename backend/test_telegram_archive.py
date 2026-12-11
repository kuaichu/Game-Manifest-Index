import html
import json
import re
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from backend.catalog_registry import GAME_CATALOG
from backend.indexes import rebuild_indexes
from backend.schema_v2 import artifact_id
from backend.telegram_archive import build_archive_messages
from url_adapters.service import DISCOVERERS, PC_DISCOVERERS


SOURCE = {"source_kind": "official_sync", "source_name": "Official launcher"}
MIB = 1024 ** 2
GIB = 1024 ** 3


class TelegramArchiveTests(unittest.TestCase):
    def setUp(self):
        parent = tempfile.TemporaryDirectory()
        self.addCleanup(parent.cleanup)
        self.root = Path(parent.name)
        self.network = []
        stack = self.enterContext(ExitStack())
        stack.enter_context(patch.dict("os.environ", {"GMI_TELEGRAM_BOT_TOKEN": "", "GMI_TELEGRAM_CHAT_ID": ""}))
        for target in ("socket.getaddrinfo", "socket.socket.connect", "socket.socket.connect_ex", "urllib.request.urlopen"):
            self.network.append(stack.enter_context(patch(target, side_effect=AssertionError("unexpected network call"))))

    def record(self, version, *, vendor="mihoyo", game="nap", platform="windows", **changes):
        disk = "pc" if platform == "windows" else "android"
        return {"schema_version": 2, "vendor": vendor, "game_id": game, "domain_id": f"{game}-{disk}",
                "platform": platform, "channel": "official", "version": version, "version_code": None,
                "file_time": None, "artifacts": [], "references": [], "provenance": SOURCE.copy(), **changes}

    def document(self, record, **fields):
        identity = {key: record[key] for key in ("vendor", "game_id", "domain_id", "platform", "version")}
        return {"schema_version": 1, **identity, **fields}

    def update(self, record, **fields):
        return {key: record[key] for key in ("game_id", "platform", "version")} | {"ok": True, "new": True} | fields

    def apk_candidate(self, url, priority=0, **changes):
        return {"url": url, "provider": "mihoyo", "source_kind": "official", "priority": priority, **changes}

    def package(self, record, name="game.zip", **fields):
        artifact = {"kind": "package", "component": "game", "package_type": "full", "delivery_mode": "archive",
                    "name": name, "size": 100 * MIB, "decompressed_size": 200 * MIB,
                    "urls": [self.apk_candidate("https://autopatchcn.juequling.com/game.zip")], **fields}
        artifact["artifact_id"] = artifact_id(artifact, record_identity=record)
        record["artifacts"].append(artifact)
        return artifact

    def file_document(self, record, filenames):
        return self.document(record, resource=[{"dest": name, "size": 123, "md5": "a" * 32} for name in filenames])

    def chunks(self, record, definitions):
        version = record["version"]
        document_path = f"chunk-manifests/{version}.json"
        prefix = "https://autopatchcn.hygxbgd.com/manifests"
        recipe = {"url_prefix": prefix, "url_suffix": "?token=CHUNK_SECRET", "compression": 1, "encryption": 0}
        entries = []
        for i, (component, stats, dedup) in enumerate(definitions):
            manifest_id = f"manifest_{i}"
            entry = {"category": {"id": i, "name": "外网-资源名称"},
                     "manifest": {"id": manifest_id, "checksum": "a" * 32},
                     "component": component, "language": "zh-cn" if component == "voice" else None,
                     "matching_field": component, "stats": stats, "deduplicated_stats": dedup,
                     "manifest_download": recipe.copy(), "chunk_download": recipe.copy()}
            entries.append(entry)
        record["references"] = [{"kind": "chunk_manifest", "path": document_path, "build_id": "build123", "source": SOURCE.copy()}]
        return {document_path: self.document(record, build_id="build123", manifests=entries, provenance=SOURCE.copy())}

    def save(self, record, documents=None):
        disk = "pc" if record["platform"] == "windows" else "android"
        directory = self.root / record["vendor"] / record["game_id"] / disk
        for relative, obj in {f"{record['version']}.json": record, **(documents or {})}.items():
            path = directory / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(obj), encoding="utf-8")
        rebuild_indexes(self.root)

    def build(self, *items):
        def snapshot():
            return {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

        before = snapshot()
        messages = build_archive_messages({"discover": {"items": list(items)}}, self.root)
        self.assertEqual(before, snapshot())
        for network_call in self.network:
            network_call.assert_not_called()
        for message in messages:
            self.assertLessEqual(len(message.encode("utf-16-le")) // 2, 3900)
            self.assertIn('<a href="', message.splitlines()[1])
            self.assertNotIn("<code>", message.splitlines()[1])
            for tag in ("b", "code", "a"):
                self.assertEqual(message.count(f"<{tag}>" if tag != "a" else "<a "), message.count(f"</{tag}>"))
        return messages

    def assert_version(self, message, current, previous=None):
        line = html.unescape(re.sub(r"<[^>]+>", "", message.splitlines()[1]))
        expected = f"{previous} => {current}" if previous is not None else current
        self.assertEqual(line, "版本：" + expected)

    def test_chunk_comparison_only_uses_game_and_complete_statistics(self):
        def stats(files, unit):
            return {"file_count": files, "uncompressed_size": unit * GIB, "compressed_size": unit * MIB}

        old = self.record("1.0", game="hyg")
        self.save(old, self.chunks(old, [("game", stats(5, 9), stats(3, 2))]))
        new = self.record("1.1", game="hyg")
        self.package(new)  # An alternate official delivery, never added to Sophon totals.
        self.package(new, "sophon/game/main", kind="resource", component="resource",
                     checksum={"md5": "b" * 32})
        for key in ("delivery_mode", "package_type", "decompressed_size"):
            del new["artifacts"][-1][key]
        documents = self.chunks(new, [
            ("game", stats(5, 5), {"uncompressed_size": 3 * GIB, "compressed_size": 3 * MIB}),
            ("game", stats(7, 7), {"file_count": 6, "uncompressed_size": 4 * GIB, "compressed_size": 4 * MIB}),
            ("voice", stats(9000, 9000), stats(9000, 9000)),
            ("resource", stats(9000, 9000), stats(9000, 9000)),
        ])
        self.save(new, documents)
        message, = self.build(self.update(new, previous_version="1.0"))
        self.assert_version(message, "1.1", "1.0")
        for line in ("《星布谷地》PC 更新", "文件数：<code>5 =&gt; 12",
                     "资源大小（解压）：<code>9.00 GiB =&gt; 12.00 GiB", "下载大小：<code>2.00 MiB =&gt; 7.00 MiB"):
            self.assertIn(line, message)
        self.assertIn('<a href="https://autopatchcn.juequling.com/game.zip">1.1</a>', message)
        for detail in ("build123", "manifest_0", "外网-资源名称", "/manifests", "CHUNK_SECRET", "a" * 32, "b" * 32):
            self.assertNotIn(detail, message)

    def test_chunk_missing_raw_size_does_not_use_extracted_chunk_size(self):
        record = self.record("1.0", game="hyg")
        documents = self.chunks(record, [
            ("game", {"file_count": 3, "uncompressed_size": GIB, "compressed_size": MIB},
             {"file_count": 3, "uncompressed_size": 80 * MIB}),
            ("game", {"compressed_size": 2 * MIB},
             {"file_count": 5, "uncompressed_size": 40 * MIB, "compressed_size": MIB}),
        ])
        self.save(record, documents)
        message, = self.build(self.update(record))
        for line in ("文件数：<code>8</code>", "资源大小（解压）：<code>UNKNOWN</code>", "下载大小：<code>3.00 MiB</code>"):
            self.assertIn(line, message)

    def test_nonofficial_chunk_sidecar_does_not_contribute_statistics(self):
        record = self.record("1.0", game="hyg")
        documents = self.chunks(record, [("game", {"file_count": 7}, {})])
        del record["references"][0]["source"]
        documents["chunk-manifests/1.0.json"]["provenance"]["source_kind"] = "third_party_history"
        self.save(record, documents)
        message, = self.build(self.update(record))
        self.assert_version(message, "1.0")
        self.assertIn("文件数：<code>UNKNOWN</code>", message)

    def test_local_manifests_and_archive_segments_use_official_body_only(self):
        old = self.record("1.0")
        self.package(old, size=5 * MIB, decompressed_size=10 * MIB)
        self.save(old)
        new = self.record("1.1")
        documents = {}
        for part, paths in ((1, ["a.bin", "shared.bin"]), (2, ["b.bin", "shared.bin"])):
            path = f"manifests/files{part}.json"
            self.package(new, f"test{part}.bin", package_type="segment", part=part, delivery_mode="file_manifest",
                         manifest={"path": path}, urls=[], size=10 * MIB, decompressed_size=15 * MIB)
            documents[path] = self.file_document(new, paths)
        self.package(new, "voice.zip", component="voice", language="zh-cn", size=999 * GIB)
        self.package(new, "history.zip", source={"source_kind": "third_party_history"}, size=999 * GIB)
        self.save(new, documents)
        message, = self.build(self.update(new, previous_version="1.0"))
        for line in ("文件数：<code>3</code>", "资源大小（解压）：<code>10.00 MiB =&gt; 30.00 MiB",
                     "下载大小：<code>5.00 MiB =&gt; 20.00 MiB", "/nap/pc/1.1/packages"):
            self.assertIn(line, message)
        self.assertIn('<a href="https://autopatchcn.juequling.com/game.zip">1.0</a>', message)
        self.assertNotIn("test1.bin", message)

    def test_missing_sidecars_and_old_version_do_not_hide_current_version(self):
        record = self.record("1.1")
        self.package(record, delivery_mode="file_manifest", manifest={"path": "manifests/missing.json"})
        del record["artifacts"][0]["decompressed_size"]
        self.save(record)
        message, = self.build(self.update(record, previous_version="missing"))
        self.assert_version(message, "1.1")
        for line in ("文件数：<code>UNKNOWN", "资源大小（解压）：<code>UNKNOWN",
                     "下载大小：<code>100.00 MiB"):
            self.assertIn(line, message)
        self.assertNotIn("=&gt;", message)
        chunk_record = self.record("1.2")
        self.chunks(chunk_record, [])  # Only write the version file, so the sidecar is missing.
        self.save(chunk_record)
        message, = self.build(self.update(chunk_record, previous_version="1.1"))
        self.assert_version(message, "1.2", "1.1")
        self.assertIn("下载大小：<code>UNKNOWN", message)

    def kuro_packs(self, record, order, *, with_bundles=True):
        documents = {}
        packs = {}
        for i, name in enumerate(("common", "sd", "hd", "uhd"), 1):
            path = f"manifests/{record['version']}/packs/{name}/full.json"
            artifact = self.package(record, f"pack-{name}", package_type="segment", part=1,
                                    delivery_mode="file_manifest", manifest={"path": path}, urls=[],
                                    size=i * order * GIB)
            documents[path] = self.file_document(record, [f"{name}/{n}.bin" for n in range(i * order)])
            packs[name] = {"package": {"artifact_id": artifact["artifact_id"]}}
        if with_bundles:
            documents[f"manifests/{record['version']}/resource-packs.json"] = self.document(
                record, resourcePacks=packs, bundles={
                    "UHD": {"resourcePacks": ["common", "uhd"]},
                    "HD": {"resourcePacks": ["common", "hd"]},
                    "SD": {"resourcePacks": ["common", "sd"]},
                },
            )
        return documents

    def test_kuro_compares_declared_bundles_and_counts_only_common_files(self):
        before = self.record("1.0", vendor="kuro", game="wuwa")
        after = self.record("1.1", vendor="kuro", game="wuwa")
        self.save(before, self.kuro_packs(before, 1))
        self.save(after, self.kuro_packs(after, 2))
        message, = self.build(self.update(after, previous_version="1.0"))
        for line in ("文件数（仅公共包）：<code>1 =&gt; 2", "安装组合下载大小",
                     "极致（UHD）：<code>5.00 GiB =&gt; 10.00 GiB",
                     "高清（HD）：<code>4.00 GiB =&gt; 8.00 GiB",
                     "流畅（SD）：<code>3.00 GiB =&gt; 6.00 GiB"):
            self.assertIn(line, message)
        self.assertNotIn("20.00 GiB", message)

    def test_kuro_missing_combinations_and_transition_from_full_package(self):
        old = self.record("1.0", vendor="kuro", game="wuwa")
        self.package(old, size=99 * GIB)
        self.save(old)
        after = self.record("1.1", vendor="kuro", game="wuwa")
        self.save(after, self.kuro_packs(after, 1, with_bundles=False))
        message, = self.build(self.update(after, previous_version="1.0"))
        self.assert_version(message, "1.1", "1.0")
        self.assertIn("文件数（仅公共包）：<code>1</code>", message)
        self.assertIn("资源包下载大小", message)
        self.assertIn("公共包：<code>1.00 GiB</code>", message)
        self.assertIn("极致：<code>4.00 GiB</code>", message)
        self.assertNotIn("99.00 GiB", message)
        self.assertNotIn("安装组合", message)

    def test_android_selects_one_apk_and_escapes_real_official_link(self):
        old = self.record("1.0", platform="android")
        new = self.record("1.1", platform="android")
        for record, size in ((old, MIB), (new, 2 * MIB)):
            self.package(record, "main.apk", kind="apk", delivery_mode="direct", size=size, urls=[
                self.apk_candidate("https://autopatchcn.juequling.com/main.apk?token=QUERY_SECRET"),
                self.apk_candidate("https://user:USER_SECRET@autopatchcn.juequling.com/main.apk", 1),
                self.apk_candidate("https://autopatchcn.juequling.com/%74oken%2FPATH_SECRET/main.apk", 2),
                self.apk_candidate("https://autopatchcn.juequling.com/legacy.apk", 3, source_kind="legacy"),
                self.apk_candidate(f"https://autopatchcn.juequling.com/abc&def/{record['version']}/main.apk", 4),
            ])
            self.package(record, "other.apk", kind="apk", delivery_mode="direct", size=99 * GIB)
            self.save(record)
        message, = self.build(self.update(new, previous_version="1.0"))
        self.assertIn("Android 更新", message)
        self.assertIn('APK 大小：<code>1.00 MiB =&gt; 2.00 MiB', message)
        self.assert_version(message, "1.1", "1.0")
        for version in ("1.0", "1.1"):
            self.assertIn(f'<a href="https://autopatchcn.juequling.com/abc&amp;def/{version}/main.apk">{version}</a>', message)
        self.assertIn("/nap/android/1.1/apk", message)
        for detail in ("SECRET", "other.apk", "legacy.apk", "99.00 GiB"):
            self.assertNotIn(detail, message)

    def test_hidden_historical_failed_and_duplicate_items_are_not_sent(self):
        records = [self.record(str(i)) for i in range(5)]
        records[0]["is_visible"] = False
        records[1]["provenance"]["source_kind"] = "third_party_history"
        del records[2]["provenance"]
        for record in records:
            self.package(record)
            self.save(record)
        updates = [self.update(record) for record in records]
        with self.assertLogs("backend.telegram_archive", level="WARNING"):
            messages = self.build(
                *updates[:3], self.update(records[3], new=False), self.update(records[3], ok=False),
                self.update(records[3], archived=True), {**updates[3], "version": "missing"},
                self.update(records[4], previous_version="0"), updates[4],
            )
        message, = messages
        self.assert_version(message, "4")
        self.assertNotIn("=&gt;", message)

    def test_oversize_optional_link_and_many_updates_stay_bounded(self):
        records = [self.record(f"1.{i}", platform="android") for i in range(6)]
        for record in records:
            self.package(record, "main.apk", kind="apk", delivery_mode="direct", urls=[
                self.apk_candidate("https://autopatchcn.juequling.com/" + "📋" * 2200 + ".apk"),
            ])
            self.save(record)
        messages = self.build(*(self.update(record) for record in records))
        self.assertEqual(len(messages), 4)
        self.assertIn("项目页面", messages[0])
        self.assertNotIn("📋", "".join(messages))
        self.assertNotIn("官方 APK 直链", "".join(messages))

    def test_all_catalog_games_share_the_update_format_on_registered_platforms(self):
        vendors = {
            "mihoyo": ("hk4e", "hkrpg", "nap", "bh3", "bh2", "hyg"),
            "hypergryph": ("arknights", "endfield"),
            "kuro": ("wuwa", "pns"),
            "perfectworld": ("nte", "tof", "p5x"),
            "manjuu": ("azurpromilia",),
            "happyelements": ("silverpalace",),
        }
        game_vendors = {game: vendor for vendor, games in vendors.items() for game in games}
        updates, titles = [], []
        for game, name, _ in GAME_CATALOG:
            for platform, label, registry in (
                ("windows", "PC", PC_DISCOVERERS), ("android", "Android", DISCOVERERS),
            ):
                if game not in registry:
                    continue
                record = self.record("1.0", game=game, vendor=game_vendors[game], platform=platform)
                if platform == "android":
                    self.package(record, "main.apk", kind="apk", delivery_mode="direct")
                else:
                    self.package(record)
                self.save(record)
                updates.append(self.update(record))
                titles.append(f"<b>《{name}》{label} 更新</b>")
        messages = self.build(*updates)
        self.assertEqual(len(messages), len(titles))
        for message, title in zip(messages, titles):
            with self.subTest(title=title):
                self.assertTrue(message.startswith(title))
                self.assert_version(message, "1.0")
                self.assertIn("项目页面", message)

    def test_pc_versions_link_to_their_full_packages_and_segments_use_the_page(self):
        old, new = self.record("1.0"), self.record("1.1")
        for record in (old, new):
            self.package(record, urls=[self.apk_candidate(
                f"https://autopatchcn.juequling.com/{record['version']}/game.zip",
            )])
            self.save(record)
        message, = self.build(self.update(new, previous_version="1.0"))
        for version in ("1.0", "1.1"):
            self.assertIn(f'<a href="https://autopatchcn.juequling.com/{version}/game.zip">{version}</a>', message)

        segment = new["artifacts"][0]
        segment.update(package_type="segment", part=1)
        segment["artifact_id"] = artifact_id(segment, record_identity=new)
        self.package(new, "part2.zip", package_type="segment", part=2)
        self.save(new)
        message, = self.build(self.update(new, previous_version="1.0"))
        self.assertIn('<a href="https://gmi.yeque.top/games/nap/pc/1.1/packages">1.1</a>', message)
        self.assertNotIn("https://autopatchcn.juequling.com/1.1/game.zip", message)


if __name__ == "__main__":
    unittest.main()
