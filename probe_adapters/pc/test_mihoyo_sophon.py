import unittest
from unittest.mock import patch

from probe_adapters.common import ProbeError, ProbeObservation
from probe_adapters.pc import mihoyo_sophon as adapter
from probe_adapters.registry import adapter_for, infer_platform
from probe_adapters.service import probe


URL = (
    "https://autopatchcn.hygxbgd.com/download/update/manifests/"
    "cxia5aiodips/20261119/1.0.0/MGbZdCUERe2N/"
    "manifest_9ce7b532db1595be_fbfee859631ee96e79e2a9cb00668561"
)


class SophonProbeTests(unittest.TestCase):
    def test_registered_official_manifest_url_matches_only_pc(self):
        for vendor, game_id in (("mihoyo", "hyg"), (None, None), (None, "hyg")):
            self.assertTrue(adapter.matches(vendor, game_id, URL))
            self.assertIs(adapter_for(vendor, game_id, URL, "windows"), adapter)
        self.assertEqual(infer_platform("mihoyo", "hyg", URL), "windows")
        with self.assertRaises(ProbeError):
            adapter_for("mihoyo", "hyg", URL, "android")
        for game_id, host in (("hk4e", "yuanshen"), ("hkrpg", "bhsr"), ("nap", "juequling"), ("bh3", "bh3")):
            self.assertTrue(adapter.matches("mihoyo", game_id, URL.replace("hygxbgd", host)))

    def test_rejects_other_sources_and_unsafe_or_non_manifest_paths(self):
        invalid = (
            URL.replace("https:", "http:"), URL.replace("https://", "https://u:p@"),
            URL.replace(".com/", ".com:444/"), URL.replace(".com/", ".com.evil.test/"),
            URL.replace("autopatchcn.hygxbgd.com", "cdn.example.test"),
            URL.replace("/manifests/", "/chunks/"), URL.replace("/download/update/", "/other/"),
            URL.replace("/cxia5aiodips/", "/../"), URL.replace("/cxia5aiodips/", "/%2e%2e/"),
            URL.replace("/cxia5aiodips/", "//"), URL + ".apk", URL + "/extra",
            URL + "?token=secret", URL + "?", URL + "#fragment", URL + "#", URL + "\n",
        )
        for url in invalid:
            with self.subTest(url=url):
                self.assertFalse(adapter.matches("mihoyo", "hyg", url))
                self.assertFalse(adapter.matches(None, None, url))
        self.assertFalse(adapter.matches("kuro", "hyg", URL))
        self.assertFalse(adapter.matches("mihoyo", "hk4e", URL))

    def test_only_matching_size_and_zstd_evidence_is_available(self):
        for status in (200, 206):
            self.assertIs(adapter.availability(status, "manifest_test", adapter.ZSTD_MAGIC, observed_size=50, expected_size=50), True)
        for prefix, observed, expected in ((b"<html>", 50, 50), (b"", 50, 50),
                                           (adapter.ZSTD_MAGIC, 49, 50), (adapter.ZSTD_MAGIC, None, 50),
                                           (adapter.ZSTD_MAGIC, 0, None), (adapter.ZSTD_MAGIC, 1, True)):
            with self.subTest(prefix=prefix, observed=observed, expected=expected):
                self.assertIsNone(adapter.availability(206, "manifest_test", prefix, observed_size=observed, expected_size=expected))
        for status in (403, 500):
            self.assertIsNone(adapter.availability(status, "manifest_test", adapter.ZSTD_MAGIC, observed_size=50, expected_size=50))
        for status in (404, 410):
            self.assertIs(adapter.availability(status, "manifest_test", b""), False)
        self.assertIsNone(adapter.availability(206, "manifest_test", adapter.ZSTD_MAGIC, observed_size=50, expected_size=50, transport_returncode=28))

    def test_probe_service_passes_canonical_size_and_revalidates_redirect(self):
        observation = ProbeObservation(206, {"content-range": "bytes 0-3/50"}, URL, adapter.ZSTD_MAGIC)
        with patch("probe_adapters.service.probe_url", return_value=observation):
            result = probe(URL, vendor="mihoyo", game_id="hyg", platform="windows", expected_size=50)
            direct = probe(URL, vendor="mihoyo", game_id="hyg", platform="windows")
            mismatch = probe(URL, vendor="mihoyo", game_id="hyg", platform="windows", expected_size=51)
        self.assertIs(result["available"], True)
        self.assertIs(direct["available"], True)
        self.assertIsNone(mismatch["available"])
        self.assertEqual(result["adapter"], adapter.NAME)
        redirected = ProbeObservation(206, {"content-range": "bytes 0-3/50"}, URL.replace("autopatchcn.hygxbgd.com", "other.test"), adapter.ZSTD_MAGIC)
        with patch("probe_adapters.service.probe_url", return_value=redirected), self.assertRaises(ProbeError):
            probe(URL, vendor="mihoyo", game_id="hyg", platform="windows", expected_size=50)


if __name__ == "__main__":
    unittest.main()
