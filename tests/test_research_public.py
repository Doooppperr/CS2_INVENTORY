"""仅用虚构资产和受控响应测试其他人公开 SteamID 的观察路径。"""

from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from cs2_inventory.research import public
from cs2_inventory.research.observations import parse_public_pages
from scripts import research_yellow_lock
from scripts.research_coverage import Aggregate, compute

# 此处只校验 SteamID64 格式。所有联网操作都被替换。
ID = str((1 << 56) + (1 << 52) + (1 << 32) + 42)


def page(aid=100, **fields):
    common = {"appid": 730, "classid": "8", "instanceid": "1"}
    return {
        "success": 1,
        "total_inventory_count": 1,
        "assets": [{**common, "contextid": "2", "assetid": str(aid), "amount": "1"}],
        "descriptions": [{**common, "market_hash_name": "private-name", **fields}],
    }


def response(obj):
    return json.dumps(obj).encode()


class PublicClassificationTests(unittest.TestCase):
    def test_sealed_market_and_conflict(self):
        for fields, expected in (
            ({"sealed": 1}, "protected"),
            ({"sealed": True, "sealed_type": "0", "tradable": 0}, "protected"),
            ({"sealed": 1, "sealed_type": 1}, "listed"),
            ({"sealed": 0, "sealed_type": 0}, "unprotected"),
            ({"sealed": 0, "tradable": 0}, "unprotected"),
            ({"tradable": "1"}, "unprotected"),
            ({"sealed_type": 0}, "unknown"),
            ({"sealed_type": 1}, "unknown"),
            ({"sealed": "false"}, "unknown"),
            ({"sealed": 1, "sealed_type": 2}, "unknown"),
            ({"sealed": 1, "tradable": 1}, "unknown"),
            ({"sealed": 1, "marketable": True}, "unknown"),
            ({"tradable": 0, "market_tradable_restriction": 7}, "unknown"),
            (
                {"tradeprotected": 1, "tradelocked": 1, "tradeprotectedmaxdays": 7},
                "unknown",
            ),
            (
                {"name": "trade protected", "tags": [{"internal_name": "sealed"}]},
                "unknown",
            ),
        ):
            with self.subTest(fields=fields):
                self.assertEqual(
                    parse_public_pages([page(**fields)]).items[0].state, expected
                )

    def test_does_not_guess_missing_items(self):
        p = page(tradable=0)
        p["total_inventory_count"] = 15
        p["missing_assets"] = [{"assetid": "999", "sealed": 1}]
        p["assets"][0]["amount"] = "3"
        observed = parse_public_pages([p])
        self.assertFalse(observed.protected)
        summary = observed.summary()
        self.assertEqual(summary["visible_unknown"], 1)
        self.assertEqual(summary["declared_minus_assets"], 14)
        self.assertEqual(summary["visible_units"], 3)
        self.assertEqual(summary["missing_asset_rows"], 1)

    def test_types_match_only_on_exact_description(self):
        for fields in (
            {"instanceid": "0"},
            {"appid": 570},
            {"contextid": "16"},
            {"classid": "55"},
        ):
            p = page(sealed=1)
            p["descriptions"][0].update(fields)
            self.assertEqual(parse_public_pages([p]).items[0].state, "unknown")
        p = page(sealed=1)
        p["descriptions"].append({**p["descriptions"][0], "sealed": 0})
        self.assertEqual(
            parse_public_pages([p]).items[0].reason, "conflicting_descriptions"
        )

    def test_incomplete_malformed_and_duplicate(self):
        p = page(sealed=1)
        for pages in (
            [],
            [{"success": 1}],
            [{"success": 0, "total_inventory_count": 0}],
            [{"success": 1, "total_inventory_count": True}],
            [{**p, "response": p}],
            [{**p, "more_items": 1, "last_assetid": "100"}],
            [{**p, "more_items": 1, "last_assetid": "100"}, p],
            [{**p, "more_items": "false"}],
            [{**p, "assets": p["assets"] * 2}],
            [{**p, "assets": [{**p["assets"][0], "contextid": "16"}]}],
            [{**p, "assets": [{**p["assets"][0], "missing": 1}]}],
            [{**p, "assets": [{**p["assets"][0], "amount": 0}]}],
        ):
            with self.assertRaises(ValueError):
                parse_public_pages(pages)

    def test_cross_page_description_and_diagnostics(self):
        first, second = page(100, sealed=1), page(101)
        first.update(more_items=True, last_assetid="98", total_inventory_count=2)
        second["descriptions"] = []
        view = parse_public_pages([first, second])
        self.assertEqual(len(view.protected), 2)
        self.assertEqual(view.diagnostics["cursor_not_page_tail"], 1)
        self.assertTrue(view.diagnostics["declared_changed"])
        self.assertIsNone(view.diagnostics["declared_minus_assets"])


class SteamIDOnlyTests(unittest.TestCase):
    def test_invalid_first_page_never_requests_next_page(self):
        normal = page(sealed=1)
        for bad in (
            {"assets": "not-a-list"},
            {"total_inventory_count": 0},
            {"assets": [{**normal["assets"][0], "contextid": "16"}]},
            {"missing_assets": [{"assetid": "100", "appid": 730, "contextid": "2"}]},
            {"missing_assets": ["100"]},
        ):
            first = {**normal, **bad, "more_items": 1, "last_assetid": "100"}
            with patch.object(
                public, "_read_public_page", return_value=response(first)
            ) as get:
                result = public.query_public(ID)
            self.assertEqual(result.status, "invalid_response")
            self.assertIsNone(result.view)
            self.assertEqual(get.call_count, 1)

    def test_missing_and_present_across_pages_invalidates_result(self):
        for missing_in_first in (True, False):
            first, second = page(100, sealed=1), page(101, sealed=1)
            first.update(more_items=1, last_assetid="100", total_inventory_count=2)
            second.update(total_inventory_count=2)
            if missing_in_first:
                first["missing_assets"] = [{"assetid": "101"}]
            else:
                second["missing_assets"] = [{"assetid": "100"}]
            with patch.object(
                public,
                "_read_public_page",
                side_effect=[response(first), response(second)],
            ):
                result = public.query_public(ID)
            self.assertEqual(result.status, "invalid_response")
            self.assertIsNone(result.summary()["observed"])

    def test_query_can_finish_multiple_pages_or_stop_at_budget(self):
        first, second = page(100, sealed=1), page(101, sealed=1)
        first.update(more_items=1, last_assetid="100", total_inventory_count=4)
        second["total_inventory_count"] = 4
        with patch.object(
            public, "_read_public_page", side_effect=[response(first), response(second)]
        ):
            result = public.query_public(ID)
        self.assertEqual(result.status, "badge_observed")
        self.assertEqual(len(result.view.protected), 2)
        self.assertEqual(result.view.diagnostics["declared_minus_assets"], 2)
        with (
            patch.object(public, "_MAX_PAGES", 1),
            patch.object(public, "_read_public_page", return_value=response(first)),
        ):
            result = public.query_public(ID)
        self.assertEqual(result.status, "incomplete_pages")
        self.assertIsNone(result.view)

    def test_reject_arbitrary_url_and_account_types_before_network(self):
        with patch.object(public, "_read_public_page") as get:
            for bad in (
                None,
                "",
                42,
                "1" * 17,
                ID + "/16",
                "https://host/" + ID,
                ID + " ",
                str(2**64),
            ):
                self.assertEqual(public.query_public(bad).status, "invalid_steamid")
            get.assert_not_called()

    def test_single_public_route_no_login_or_redirect(self):
        opener = MagicMock()
        payload = opener.open.return_value.__enter__.return_value
        payload.status = 200
        payload.read.return_value = response(page(sealed=1))
        with patch.object(public, "build_opener", return_value=opener) as build:
            result = public.query_public(ID)
        self.assertEqual(result.status, "badge_observed")
        self.assertEqual(result.view.protected[0].market_name, "private-name")
        self.assertIsNone(result.summary()["account_protected_total"])
        self.assertIsNone(build.call_args.args[0].redirect_request())
        url = urlsplit(opener.open.call_args.args[0])
        self.assertEqual(
            (url.scheme, url.netloc, url.path),
            ("https", "steamcommunity.com", f"/inventory/{ID}/730/2"),
        )
        self.assertEqual(
            set(parse_qs(url.query)),
            {"count", "l", "preserve_bbcode", "raw_asset_properties"},
        )
        self.assertEqual(opener.open.call_count, 1)
        for text in (
            repr(result),
            repr(result.view),
            repr(result.view.protected),
            json.dumps(result.summary()),
        ):
            self.assertNotIn("private-name", text)
            self.assertNotIn(ID, text)

    def test_429_drops_partial_positives_without_retry(self):
        first = page(sealed=1)
        first.update(more_items=1, last_assetid="100")
        error = HTTPError("redacted", 429, "rate", {}, io.BytesIO())
        with patch.object(
            public, "_read_public_page", side_effect=[response(first), error]
        ) as get:
            result = public.query_public(ID)
        self.assertEqual(get.call_count, 2)
        self.assertEqual(get.call_args.args[1], "100")
        self.assertEqual(result.status, "rate_limited")
        self.assertEqual(result.http_status, 429)
        self.assertIsNone(result.summary()["observed"])
        self.assertIsNone(result.summary()["account_protected_total"])

    def test_public_classification_never_claims_whole_inventory(self):
        cases = [
            ({"success": 1, "total_inventory_count": 0}, "no_badge_observed"),
            (page(sealed=0), "no_badge_observed"),
            (page(sealed=1, sealed_type=1), "no_badge_observed"),
            ({"success": False}, "invalid_response"),
        ]
        for data, expected in cases:
            with patch.object(public, "_read_public_page", return_value=response(data)):
                result = public.query_public(ID)
                self.assertEqual(result.status, expected)
                self.assertIsNone(result.summary()["account_protected_total"])

    def test_transport_errors_stop(self):
        for exc, expected in (
            (HTTPError("redacted", 403, "private", {}, io.BytesIO()), "access_denied"),
            (HTTPError("redacted", 302, "redirect", {}, io.BytesIO()), "http_error"),
            (HTTPError("redacted", 500, "error", {}, io.BytesIO()), "http_error"),
            (TimeoutError("timeout"), "transport_error"),
        ):
            with patch.object(public, "_read_public_page", side_effect=exc) as get:
                result = public.query_public(ID)
                self.assertEqual(result.status, expected)
                self.assertIsNone(result.view)
                self.assertEqual(get.call_count, 1)

    def test_reject_duplicate_fields_oversize_and_cursor_loops(self):
        with patch.object(
            public,
            "_read_public_page",
            return_value=b'{"success":0,"success":1,"total_inventory_count":0}',
        ):
            self.assertEqual(public.query_public(ID).status, "invalid_response")
        with (
            patch.object(public, "_LIMIT", 2),
            patch.object(public, "_read_public_page", return_value=b"abc"),
        ):
            self.assertEqual(public.query_public(ID).status, "response_too_large")
        p = page(sealed=1)
        p.update(more_items=1, last_assetid="100")
        with patch.object(public, "_read_public_page", return_value=response(p)) as get:
            self.assertEqual(public.query_public(ID).status, "incomplete_pages")
            self.assertEqual(get.call_count, 2)

    def test_cli_lists_only_confirmed_public_badges_on_request(self):
        p = page(sealed=1)
        second = page(200, sealed=1, sealed_type=1)
        second["assets"][0].update(classid="9")
        second["descriptions"][0].update(classid="9", market_hash_name="listed-name")
        p.update(total_inventory_count=2)
        p["assets"].extend(second["assets"])
        p["descriptions"].extend(second["descriptions"])
        with patch.object(public, "_read_public_page", return_value=response(p)):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(research_yellow_lock.main([ID, "--items"]), 0)
            self.assertNotIn(ID, out.getvalue())
            self.assertNotIn("listed-name", out.getvalue())
            self.assertEqual(
                json.loads(out.getvalue())["visible_protected_items"],
                [{"assetid": "100", "name": "private-name", "amount": 1}],
            )
            quiet = io.StringIO()
            with redirect_stdout(quiet):
                self.assertEqual(research_yellow_lock.main([ID]), 0)
            self.assertNotIn("private-name", quiet.getvalue())
            self.assertNotIn("visible_protected_items", quiet.getvalue())

    def test_cli_takes_only_one_id(self):
        with patch.object(
            public, "_read_public_page", return_value=response(page(sealed=0))
        ) as get:
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(research_yellow_lock.main([ID]), 3)
            self.assertNotIn(ID, out.getvalue())
            self.assertNotIn("private-name", out.getvalue())
            self.assertEqual(
                json.loads(out.getvalue())["observed"]["visible_protected"], 0
            )
            with redirect_stdout(io.StringIO()):
                self.assertEqual(research_yellow_lock.main(["--input", "secret"]), 2)
                self.assertEqual(research_yellow_lock.main([ID, ID]), 2)
            self.assertEqual(get.call_count, 1)


class CohortTests(unittest.TestCase):
    def test_production_aggregate_is_not_ground_truth(self):
        result = compute(Aggregate())
        self.assertEqual(result["usable_snapshot_fraction"], 55 / 95)
        self.assertEqual(result["recorded_id_overlap_fraction_of_supplier"], 0)
        self.assertEqual(result["supplier_observations_without_public_id_match"], 2193)
        self.assertEqual(result["union_id_observations_when_supplier_positive"], 8191)
        self.assertEqual(result["count_gap_positive_but_supplier_empty"], 15)
        self.assertEqual(result["public_observations_when_supplier_empty"], 1010)
        self.assertIsNone(result["independent_accuracy"])
        self.assertIsNone(result["independent_recall"])

    def test_aggregate_validates_and_does_not_hardcode_zero(self):
        self.assertEqual(
            compute(replace(Aggregate(), both_memberships=1))[
                "recorded_id_overlap_fraction_of_supplier"
            ],
            1 / 2193,
        )
        for changes in (
            {"both_memberships": 2194},
            {"incomplete_public": 39},
            {"paired_targets": -2},
            {"positive_public_count_gaps": 54},
        ):
            with self.assertRaises(ValueError):
                compute(replace(Aggregate(), **changes))
