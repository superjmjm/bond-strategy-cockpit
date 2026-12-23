import hashlib
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

# Allow running unit tests with pure stdlib even if pypdf is absent locally
if "pypdf" not in sys.modules:
    try:
        import pypdf  # noqa: F401
    except ImportError:
        stub = types.ModuleType("pypdf")
        stub.PdfReader = object
        sys.modules["pypdf"] = stub

import verify_selected_report as vsr  # noqa: E402


class _FakePage:
    def __init__(self, text):
        self._text = text

    def extract_text(self, extraction_mode=None):
        return self._text


class _FakeReader:
    def __init__(self, pages):
        self.pages = [_FakePage(t) for t in pages]


class VerifyAnchoredReportTests(unittest.TestCase):
    def _sample(self, tmp: Path):
        fname = "6558693-浙商证券-债市策略思考：再论债市跨年行情-261219.pdf"
        raw = b"%PDF-1.4\nfake-bond-pdf-bytes"
        pdf_path = tmp / fname
        pdf_path.write_bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
        para_text = "我们认为10年国债收益率在跨年窗口仍有下行空间，建议逢调整积极布局。"
        report = {
            "broker": "浙商证券",
            "series": "债市策略思考",
            "title": "再论债市跨年行情",
            "report_date": "2026-12-19",
            "report_id": digest,
            "report_category": "利率策略周报",
            "source_file": fname,
            "cards": [
                {
                    "bucket": "10Y国债",
                    "evidence": [
                        {
                            "page": 2,
                            "pid": "P2-S1",
                            "text": para_text,
                            "excerpt": False,
                        }
                    ],
                }
            ],
        }
        indexed = {
            "report_id": digest,
            "paragraphs": [
                {"pid": "P1-S1", "page": 1, "text": "封面摘要"},
                {"pid": "P2-S1", "page": 2, "text": para_text},
            ],
        }
        reader = _FakeReader(["封面摘要", para_text])
        return report, pdf_path, indexed, reader

    def test_valid_anchored_report_passes_and_catches_tampering(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            report, pdf_path, indexed, reader = self._sample(tmp)

            with (
                patch.object(vsr, "PdfReader", return_value=reader),
                patch.object(vsr, "_index_anchored_pdf", return_value=indexed),
            ):
                res = vsr.verify_new_anchored_reports([], [report], tmp)
                self.assertEqual(len(res), 1)
                self.assertEqual(res[0]["pages"], 2)
                self.assertEqual(res[0]["cards"], 1)
                self.assertEqual(res[0]["evidence"], 1)

                # Wrong physical page number must fail
                bad_page = {
                    **report,
                    "cards": [
                        {
                            "bucket": "10Y国债",
                            "evidence": [{**report["cards"][0]["evidence"][0], "page": 1}],
                        }
                    ],
                }
                with self.assertRaisesRegex(ValueError, "Page mismatch"):
                    vsr.verify_anchored_pdf(bad_page, pdf_path)

                # Out-of-range page must fail
                oob_page = {
                    **report,
                    "cards": [
                        {
                            "bucket": "10Y国债",
                            "evidence": [{**report["cards"][0]["evidence"][0], "page": 99}],
                        }
                    ],
                }
                with self.assertRaisesRegex(ValueError, "Out-of-range page"):
                    vsr.verify_anchored_pdf(oob_page, pdf_path)

                # Tampered quote text must fail
                bad_text = {
                    **report,
                    "cards": [
                        {
                            "bucket": "10Y国债",
                            "evidence": [{**report["cards"][0]["evidence"][0], "text": "伪造引文"}],
                        }
                    ],
                }
                with self.assertRaisesRegex(ValueError, "text/excerpt mismatch"):
                    vsr.verify_anchored_pdf(bad_text, pdf_path)

                # Removing an existing report must fail
                with self.assertRaisesRegex(ValueError, "removed previously published"):
                    vsr.verify_new_anchored_reports([report], [], tmp)

            # Missing local PDF must fail
            pdf_path.unlink()
            with self.assertRaisesRegex(ValueError, "Missing local PDF"):
                vsr.verify_anchored_pdf(report, pdf_path)

    def test_workflow_triggers_anchored_verification(self):
        wf = (ROOT / ".github/workflows/update_dashboard.yml").read_text(encoding="utf-8")
        self.assertIn("--anchored-previous", wf)
        self.assertIn("git diff --quiet -- anchored_reports.json", wf)


if __name__ == "__main__":
    unittest.main()
