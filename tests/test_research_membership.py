"""只用合成记录复核两路资产的来源归属，不初始化应用或数据库。"""

import json
import unittest
from unittest.mock import patch

from cs2_inventory import inventory_engine as engine
from cs2_inventory.api_inventory import run_api_inventory_query
from cs2_inventory.steam_visible import fetch_visible_inventory
from cs2_inventory.unified import evidence_json, public_payload, unify_inventory


class ResearchMembershipTests(unittest.TestCase):
    def fallback(self, protected_ids, public_ids):
        # 全部同名、同类。严格保护分区和公开页故意带相反的保护提示。
        desc = {"appid": 730, "classid": "900", "instanceid": "0", "name": "样例"}
        provider = [
            {**desc, "assetid": key, "tradeprotected": False} for key in protected_ids
        ]
        visible = {
            "success": 1,
            "total_inventory_count": len(public_ids),
            "assets": [
                {**desc, "contextid": "2", "assetid": key, "amount": "1"}
                for key in public_ids
            ],
            "descriptions": [{**desc, "sealed": 1, "sealed_type": 0, "tradable": 0}],
        }
        with (
            patch.object(
                engine, "steam_urlopen", side_effect=AssertionError("禁止联网")
            ),
            patch.object(
                engine,
                "http_get_json_with_headers",
                side_effect=[
                    (provider, {"steamwebapi-cache": "no"}),
                    engine.SteamQueryError('HTTP 411: {"error":"NO_ITEMS"}'),
                ],
            ) as paid,
            patch.object(engine, "http_get_json", return_value=visible) as public,
        ):
            raw = run_api_inventory_query("fixture", key="fixture", round_id=1)
        self.assertEqual(paid.call_count, 2)
        public.assert_called_once()
        quality = raw["quality"]
        self.assertTrue(quality["final"])
        self.assertFalse(quality["comparable"])
        contexts = quality["api_contexts"]
        self.assertEqual(contexts["protected"]["origin"], "steamwebapi")
        self.assertTrue(contexts["protected"]["complete"])
        self.assertEqual(contexts["other"]["origin"], "steam_public")
        self.assertTrue(contexts["other"]["page_complete"])
        self.assertTrue(contexts["other"]["inventory_complete"])
        self.assertFalse(contexts["other"]["complete"])
        self.assertEqual(contexts["other"]["returned_assets"], len(public_ids))
        self.assertEqual(
            contexts["other"]["public_badges"],
            {"protected": len(public_ids), "listed": 0, "unprotected": 0, "unknown": 0},
        )
        return unify_inventory(raw)

    def test_overlap_survives_in_evidence_but_not_in_display_partition(self):
        merged = self.fallback(["11", "12"], ["11", "13"])
        rows = {row["asset_key"]: row for row in merged["_assets"]}
        evidence = {key: json.loads(evidence_json(row)) for key, row in rows.items()}
        self.assertEqual(merged["total_items"], 3)
        self.assertEqual(evidence["11"]["api_contexts"], ["other", "protected"])
        self.assertEqual(evidence["12"]["api_contexts"], ["protected"])
        self.assertEqual(evidence["13"]["api_contexts"], ["other"])
        self.assertIn("steam:context2:freshness=live", evidence["11"]["sources"])
        self.assertTrue(
            any(
                value.startswith("steamwebapi:api_only:protected:")
                and value.endswith(":freshness=live")
                for value in evidence["11"]["sources"]
            )
        )
        self.assertTrue(rows["11"]["is_trade_protected"])
        display = public_payload(merged)["inventory_sections"]
        self.assertEqual(display["protected"]["total_items"], 2)
        self.assertEqual(display["other"]["total_items"], 1)

    def test_same_name_different_ids_and_derived_flags(self):
        merged = self.fallback(["21"], ["22"])
        rows = {row["asset_key"]: row for row in merged["_assets"]}
        self.assertEqual(set(rows), {"21", "22"})
        self.assertEqual(rows["21"]["api_contexts"], ["protected"])
        self.assertEqual(rows["22"]["api_contexts"], ["other"])
        # 生产适配器按分区写布尔值，快照不保留原始 sealed 字段。
        self.assertTrue(rows["21"]["is_trade_protected"])
        self.assertFalse(rows["22"]["is_trade_protected"])
        self.assertNotIn("sealed", json.loads(evidence_json(rows["22"])))

    def test_public_badges_are_aggregate_only_and_share_the_original_pagination(self):
        common = {"appid": 730, "contextid": "2", "instanceid": "0", "classid": "98765"}
        a = {**common, "assetid": "10101", "amount": "2"}
        b = {**common, "assetid": "20202", "amount": "1", "classid": "87654"}
        first = {
            "success": 1,
            "assets": [a],
            "total_inventory_count": 3,
            "more_items": 1,
            "last_assetid": a["assetid"],
        }
        last = {
            "success": 1,
            "assets": [b],
            "total_inventory_count": 3,
            "descriptions": [
                {**common, "name": "sample", "sealed": 1},
                {
                    **common,
                    "classid": b["classid"],
                    "name": "listed",
                    "sealed": 1,
                    "sealed_type": 1,
                },
            ],
        }
        with patch.object(engine, "http_get_json", side_effect=[first, last]) as get:
            rows, context = fetch_visible_inventory("fixture")
        self.assertEqual(get.call_count, 2)
        self.assertEqual(context["provider_requests"], 0)
        self.assertEqual(
            context["public_badges"],
            {"protected": 1, "unprotected": 0, "listed": 1, "unknown": 0},
        )
        self.assertTrue(context["displayable"])
        self.assertFalse(context["complete"])
        self.assertEqual(sum(row.amount for row in rows), 3)
        self.assertFalse(any(row.tradeprotected for row in rows))
        for value in ("10101", "20202", "sample", "98765"):
            self.assertNotIn(value, json.dumps(context))

        # 重复 ID 可以继续按旧规则去重展示，不能用于徽标观察。
        with patch.object(
            engine, "http_get_json", side_effect=[first, {**last, "assets": [a, b]}]
        ) as get:
            rows, context = fetch_visible_inventory("fixture")
        self.assertEqual(get.call_count, 2)
        self.assertTrue(context["displayable"])
        self.assertNotIn("public_badges", context)
        self.assertEqual(len(rows), 2)
