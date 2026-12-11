import json
import unittest
from pathlib import Path

from probe_adapters.registry import ANDROID_ADAPTERS, PC_ADAPTERS, adapter_for
from probe_adapters.common import ProbeError


EXPECTED = {
    ("android", "arknights"): "hypergryph_arknights_hycdn",
    ("android", "endfield"): "hypergryph_endfield_hycdn",
    ("android", "pns"): "kuro_pns_txcdn",
    ("android", "wuwa"): "kuro_wuwa_mc_cdn",
    ("android", "bh2"): "mihoyo_bh2_benghuai",
    ("android", "bh3"): "mihoyo_bh3_cdn",
    ("android", "hk4e"): "mihoyo_autopatch",
    ("android", "hkrpg"): "mihoyo_autopatch",
    ("android", "nap"): "mihoyo_autopatch",
    ("android", "nte"): "perfectworld_webops",
    ("android", "p5x"): "perfectworld_webops",
    ("android", "tof"): "perfectworld_webops",
    ("android", "azurpromilia"): "manjuu_syncstation",
    ("android", "silverpalace"): "happyelements_silverpalace_apk",
    ("windows", "wuwa"): "kuro_cdn",
    ("windows", "arknights"): "hypergryph_arknights_pc",
    ("windows", "endfield"): "hypergryph_endfield_pc",
    ("windows", "bh3"): "mihoyo_bh3_cdn",
    ("windows", "hk4e"): "mihoyo_autopatch",
    ("windows", "hkrpg"): "mihoyo_autopatch",
    ("windows", "nap"): "mihoyo_autopatch",
    ("windows", "nte"): "perfectworld_patcher",
    ("windows", "p5x"): "perfectworld_patcher",
    ("windows", "tof"): "perfectworld_patcher",
    ("windows", "azurpromilia"): "manjuu_syncstation_pc",
    ("windows", "silverpalace"): "happyelements_silverpalace_pc",
}


class ProbeRegistryTests(unittest.TestCase):
    def test_internal_registry_has_nine_specialized_adapters(self):
        self.assertEqual(len(ANDROID_ADAPTERS), 10)
        self.assertEqual(len({adapter.NAME for adapter in ANDROID_ADAPTERS}), 10)

    def test_generic_requires_url_only_http_apk(self):
        self.assertEqual(adapter_for(None, None, "https://x.test/game.apk").NAME, "shared_generic_apk")
        for args in (("mihoyo", None, "https://x.test/game.apk"), (None, "x", "https://x.test/game.apk"),
                     (None, None, "ftp://x.test/game.apk"), (None, None, "https://x.test/game.zip")):
            with self.subTest(args=args), self.assertRaises(ProbeError):
                adapter_for(*args)
    def test_every_stored_url_has_one_vendor_type_adapter(self) -> None:
        root = Path(__file__).resolve().parents[1] / "data"
        count = 0
        for path in root.rglob("*.json"):
            if path.name == "index.json":
                continue
            record = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(record, dict) or "artifacts" not in record:
                continue
            for artifact in record["artifacts"]:
                for candidate in artifact["urls"]:
                    adapters = ANDROID_ADAPTERS if record["platform"] == "android" else PC_ADAPTERS
                    matches = [
                        adapter for adapter in adapters
                        if adapter.matches(record["vendor"], record["game_id"], candidate["url"])
                    ]
                    self.assertEqual(
                        len(matches),
                        1,
                        f"{path}: {candidate['url']}",
                    )
                    adapter = matches[0]
                    self.assertEqual(
                        adapter.NAME,
                        EXPECTED[(record["platform"], record["game_id"])],
                        path,
                    )
                    count += 1
        self.assertGreater(count, 0)

    def test_url_only_dispatch_still_uses_the_specific_adapter(self) -> None:
        adapter = adapter_for(
            None,
            None,
            "https://autopatchcn.yuanshen.com/client_app/download/Android/20260803155301_token/game.apk",
        )
        self.assertEqual(adapter.NAME, "mihoyo_autopatch")

    def test_endfield_android_vendor_oss_url_uses_the_specific_adapter(self) -> None:
        adapter = adapter_for(
            "hypergryph",
            "endfield",
            "https://beyond-prod.oss-cn-shanghai.aliyuncs.com/6LL0KJuqHBVz33WK/1.4/package/1/1/Android/1.4.3_N3kXcstgi31V2hpt/endfield-hg-1-1.4.3.apk",
            platform="android",
        )
        self.assertEqual(adapter.NAME, "hypergryph_endfield_hycdn")


if __name__ == "__main__":
    unittest.main()
