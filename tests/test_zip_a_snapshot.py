import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "zip_a"))
sys.path.insert(0, str(ROOT / "scripts"))

from build_snapshot import build_snapshot  # noqa: E402
import build_zip_a  # noqa: E402


def _make_view(
    *,
    broker: str,
    series: str,
    report_date: str,
    tenor: str,
    direction: int,
    report_id: str,
    vote_eligible: bool = True,
) -> dict:
    return {
        "broker": broker,
        "series": series,
        "report_date": report_date,
        "report_id": report_id,
        "tenor": tenor,
        "raw_tenor": tenor,
        "direction": direction,
        "action": "波段操作",
        "vote_eligible": vote_eligible,
        "evidence": [{"page": 1, "pid": "p1#1", "text": "测试摘录"}],
        "account_note": None,
        "drivers": [{"layer": "市场微观", "impact": "中性", "phrase": "测试主线"}],
        "logic": "测试逻辑",
    }


class ZipASnapshotTests(unittest.TestCase):
    def test_delta_isolated_by_broker_series_and_tenor(self):
        raw_views = [
            _make_view(
                broker="广发证券",
                series="周策略图谱",
                report_date="2026-10-18",
                tenor="10Y国债",
                direction=-1,
                report_id="gf-chart-1",
            ),
            _make_view(
                broker="广发证券",
                series="债市周思录",
                report_date="2026-10-25",
                tenor="10Y国债",
                direction=1,
                report_id="gf-essay-1",
            ),
            _make_view(
                broker="广发证券",
                series="周策略图谱",
                report_date="2026-11-01",
                tenor="10Y国债",
                direction=-1,
                report_id="gf-chart-2",
            ),
            _make_view(
                broker="广发证券",
                series="债市周思录",
                report_date="2026-11-08",
                tenor="10Y国债",
                direction=0,
                report_id="gf-essay-2",
            ),
        ]
        snap = build_snapshot(raw_views, [])
        by_id = {v["report_id"]: v for v in snap["views"]}

        # First issue of each series is 新覆盖, never a false cross-series shift.
        self.assertEqual(by_id["gf-chart-1"]["delta"], "新覆盖")
        self.assertEqual(by_id["gf-essay-1"]["delta"], "新覆盖")
        self.assertIsNone(by_id["gf-essay-1"]["prev_dir"])

        # Same-series comparisons skip over intervening issues from the other series.
        self.assertEqual(by_id["gf-chart-2"]["delta"], "维持")
        self.assertEqual(by_id["gf-chart-2"]["prev_dir"], -1)
        self.assertEqual(by_id["gf-chart-2"]["gap_weeks"], 2)

        self.assertEqual(by_id["gf-essay-2"]["delta"], "更偏空")
        self.assertEqual(by_id["gf-essay-2"]["prev_dir"], 1)
        self.assertEqual(by_id["gf-essay-2"]["gap_weeks"], 2)

    def test_published_archive_has_only_valid_same_series_shifts(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            build_zip_a.publish(ROOT, out)
            payload = json.loads((out / "data/snapshot.json").read_text(encoding="utf-8"))

        docs = payload["as_of"]
        self.assertGreaterEqual(len(docs), 1)

        for doc in docs:
            vmap = {v["id"]: v for v in doc["views"]}
            by_key: dict[tuple[str, str, str], list[dict]] = {}
            for v in doc["views"]:
                if v["vote_eligible"]:
                    by_key.setdefault((v["broker"], v["series"], v["tenor"]), []).append(v)

            for dash in doc["dash_by_week"]:
                for vid in dash["change_ids"]:
                    v = vmap[vid]
                    self.assertIn(v["delta"], ("更偏多", "更偏空"))
                    self.assertIsNotNone(v["prev_dir"])
                    self.assertNotEqual(v["direction"], v["prev_dir"])
                    self.assertTrue(1 <= v["gap_weeks"] <= 4)

                    same_series = [
                        p
                        for p in by_key[(v["broker"], v["series"], v["tenor"])]
                        if p["week_idx"] < v["week_idx"]
                    ]
                    self.assertTrue(same_series, f"Expected prior same-series view for {v['broker']} {v['series']} {v['tenor']}")
                    self.assertEqual(same_series[-1]["direction"], v["prev_dir"])

        # Verify W50 (2026-12-07) retains its 3 genuine same-series shifts.
        latest = docs[-1]
        latest_w = latest["weeks"][-1]["mon"]
        if latest_w == "2026-12-07":
            vmap = {v["id"]: v for v in latest["views"]}
            w50_changes = [
                (vmap[vid]["broker"], vmap[vid]["series"], vmap[vid]["tenor"], vmap[vid]["prev_dir"], vmap[vid]["direction"])
                for vid in latest["dash_by_week"][-1]["change_ids"]
            ]
            self.assertEqual(
                set(w50_changes),
                {
                    ("华泰证券", "利率周报", "30Y超长债", -1, 1),
                    ("招商证券", "利率策略周报", "10Y国债", 0, 1),
                    ("华创证券", "债券周报", "曲线形态", 1, 0),
                },
            )

    def test_citic_month_end_substitute_maps_to_weekly_series(self):
        from unittest.mock import patch
        import report_scope

        fname = "2026年12月债券策略聚焦—关注理财赎回与免税政策影响.pdf"
        # Filename-only scan (report_io.py) returns truthy manual identity with unified weekly series
        id_name = report_scope.manual_identity(fname)
        self.assertIsNotNone(id_name)
        self.assertEqual(id_name["broker"], "中信证券")
        self.assertEqual(id_name["series"], "每周市场策略聚焦")
        self.assertEqual(id_name["title"], "关注理财赎回与免税政策影响")
        self.assertIsNone(id_name["report_date"])

        # With PDF cover date extraction, report_date resolves cleanly and preserves continuous weekly delta chain
        with patch.object(report_scope, "extract_pdf_cover_date", return_value="2026-11-30"):
            id_full = report_scope.manual_identity(fname, pdf_bytes=b"%PDF-dummy")
        self.assertEqual(id_full["report_date"], "2026-11-30")
        self.assertEqual(id_full["series"], "每周市场策略聚焦")

        snap = build_snapshot(
            [
                _make_view(
                    broker="中信证券",
                    series="每周市场策略聚焦",
                    report_date="2026-11-23",
                    tenor="10Y国债",
                    direction=1,
                    report_id="citic-w48",
                ),
                _make_view(
                    broker=id_full["broker"],
                    series=id_full["series"],
                    report_date=id_full["report_date"],
                    tenor="10Y国债",
                    direction=0,
                    report_id="citic-w49-monthly-sub",
                ),
                _make_view(
                    broker="中信证券",
                    series="每周市场策略聚焦",
                    report_date="2026-12-07",
                    tenor="10Y国债",
                    direction=1,
                    report_id="citic-w50",
                ),
            ],
            [],
        )
        by_id = {v["report_id"]: v for v in snap["views"]}
        self.assertEqual(by_id["citic-w49-monthly-sub"]["delta"], "更偏空")
        self.assertEqual(by_id["citic-w49-monthly-sub"]["prev_dir"], 1)
        self.assertEqual(by_id["citic-w49-monthly-sub"]["gap_weeks"], 1)
        self.assertEqual(by_id["citic-w50"]["delta"], "更偏多")
        self.assertEqual(by_id["citic-w50"]["prev_dir"], 0)
        self.assertEqual(by_id["citic-w50"]["gap_weeks"], 1)


if __name__ == "__main__":
    unittest.main()
