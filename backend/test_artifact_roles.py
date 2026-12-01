from copy import deepcopy
import unittest

from backend.artifact_roles import SOPHON_MANIFEST_SOURCE_NAME, is_sophon_manifest_resource
from backend.indexes import index_entry
from backend.public_projection import version_summary
from backend.schema_v2 import artifact_id, validate_v2_record


def manifest_record():
    record = {
        "schema_version": 2, "vendor": "mihoyo", "game_id": "hyg", "domain_id": "hyg-pc",
        "platform": "windows", "channel": "official", "version": "1.0.0",
        "version_code": None, "file_time": None,
        "references": [{"kind": "chunk_manifest", "path": "chunk-manifests/1.0.0.json"}],
        "artifacts": [{
            "kind": "resource", "component": "resource", "name": "sophon-manifests/game/manifest_test",
            "size": 16, "checksum": {"md5": "a" * 32},
            "source": {"source_kind": "official_sync", "source_name": SOPHON_MANIFEST_SOURCE_NAME},
            "urls": [{"url": "https://autopatchcn.hygxbgd.com/download/update/manifests/test/manifest_test",
                      "provider": "mihoyo", "source_kind": "official", "priority": 0,
                      "current": {"state": "available", "http_code": 206}}],
        }],
    }
    record["artifacts"][0]["artifact_id"] = artifact_id(record["artifacts"][0], record)
    validate_v2_record(record)
    return record


class SophonManifestRoleTests(unittest.TestCase):
    def test_manifest_probe_does_not_prove_game_size_or_availability(self):
        record = manifest_record()
        entry = index_entry(record, "windows")
        self.assertIsNone(entry["size"])
        self.assertIsNone(entry["available"])
        summary = version_summary(record)
        self.assertEqual(summary["packed_size"], 0)
        self.assertEqual(summary["unpacked_size"], 0)
        self.assertEqual(summary["artifact_count"], 1)
        self.assertEqual(summary["artifact_kinds"]["resource"]["size"], 16)

    def test_manifest_metadata_does_not_change_an_existing_package_total(self):
        record = manifest_record()
        package = {
            "kind": "package", "component": "game", "package_type": "full", "delivery_mode": "direct",
            "name": "Game.zip", "size": 100, "decompressed_size": 200,
            "urls": [{"url": "https://autopatchcn.hygxbgd.com/Game.zip", "provider": "mihoyo",
                      "source_kind": "official", "priority": 0, "current": {"state": "available"}}],
        }
        package["artifact_id"] = artifact_id(package, record)
        record["artifacts"].append(package)
        validate_v2_record(record)
        entry = index_entry(record, "windows")
        self.assertEqual(entry["size"], 100)
        self.assertIs(entry["available"], True)
        summary = version_summary(record)
        self.assertEqual((summary["packed_size"], summary["unpacked_size"]), (100, 200))
        self.assertEqual(summary["artifact_count"], 2)

    def test_ordinary_resource_totals_are_preserved(self):
        record = manifest_record()
        record["artifacts"][0]["source"]["source_name"] = "Official game resources"
        self.assertEqual(index_entry(record, "windows")["size"], 16)
        self.assertEqual(version_summary(record)["packed_size"], 16)

    def test_auxiliary_role_requires_explicit_marker_and_chunk_reference(self):
        base = manifest_record()
        self.assertTrue(is_sophon_manifest_resource(base, base["artifacts"][0]))
        for field, value in (("vendor", "other"), ("platform", "android"), ("references", [])):
            record = deepcopy(base)
            record[field] = value
            with self.subTest(field=field):
                self.assertFalse(is_sophon_manifest_resource(record, record["artifacts"][0]))
        for field, value in (("source", {}), ("name", "Game/asset.r"), ("kind", "package")):
            artifact = deepcopy(base["artifacts"][0])
            artifact[field] = value
            with self.subTest(field=field):
                self.assertFalse(is_sophon_manifest_resource(base, artifact))


if __name__ == "__main__":
    unittest.main()
