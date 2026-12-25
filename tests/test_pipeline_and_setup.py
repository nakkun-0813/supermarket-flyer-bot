import io
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from PIL import Image

import run_pipeline
import setup_store


def _make_png_bytes(color: tuple[int, int, int]) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (200, 100), color=color).save(buf, format="PNG")
    return buf.getvalue()


class TestPipelineAndSetup(unittest.TestCase):
    def test_deduplicate_items_merges_overlap_duplicates(self):
        items = [
            {
                "name": "赤たまご 10個入",
                "box_date_type": "PERIOD_VALID",
                "box_date_label": "12/24〜26",
                "price_without_tax": 198,
                "price_with_tax": None,
                "condition": None,
            },
            {
                "name": "赤たまご　１０個入",
                "box_date_type": "TODAY_ONLY",
                "box_date_label": "12/25",
                "price_without_tax": 198,
                "price_with_tax": 213,
                "condition": "お一人様1点限り",
            },
            {
                "name": "赤たまご 10個入",
                "box_date_type": "TODAY_ONLY",
                "box_date_label": "12/25",
                "price_without_tax": 250,
                "price_with_tax": 270,
                "condition": None,
            },
        ]
        deduped = run_pipeline.deduplicate_items(items)
        self.assertEqual(len(deduped), 2)
        self.assertEqual(deduped[0]["price_with_tax"], 213)
        self.assertEqual(deduped[0]["box_date_type"], "TODAY_ONLY")
        self.assertEqual(deduped[0]["condition"], "お一人様1点限り")
        self.assertEqual(deduped[1]["price_without_tax"], 250)

    def test_format_item_line_handles_zero_price(self):
        line = run_pipeline.format_item_line(
            {
                "name": "試食サンプル",
                "price_without_tax": 0,
                "price_with_tax": 0,
                "box_date_label": "12/25",
                "condition": "null",
            }
        )
        self.assertEqual(line, "・試食サンプル：税抜0円 (税込0円) ※12/25")

    def test_capture_store_flyer_uses_initial_click_and_multi_page(self):
        p1 = _make_png_bytes((255, 0, 0))
        p2 = _make_png_bytes((0, 255, 0))
        p3 = _make_png_bytes((0, 0, 255))

        page = MagicMock()
        page.url = "https://example.com/list"
        page.viewport_size = {"width": 1440, "height": 1400}
        # page 1 -> page 2 -> page 3 -> repeats page 1 (stops)
        page.screenshot.side_effect = [p1, p2, p3, p1]

        context = MagicMock()
        context.pages = [page]

        store = {
            "id": "store_1",
            "name": "テストスーパー",
            "url": "https://example.com/list",
            "initial_click": {"x": 300, "y": 400},
            "clip_area": {"x": 0, "y": 0, "width": 200, "height": 100},
            "is_double_spread": False,
            "next_page_click": {"x": 1300, "y": 700},
            "max_pages": 4,
        }

        with patch.object(run_pipeline, "to_optimized_jpeg_part", side_effect=lambda img, name: name):
            parts, err = run_pipeline.capture_store_flyer(context, page, store)

        self.assertIsNone(err)
        self.assertEqual(parts, ["store_1_front", "store_1_back", "store_1_p3"])
        # 1 initial_click + 3 next_page_click calls
        clicks = [call.args for call in page.mouse.click.call_args_list]
        self.assertEqual(clicks[0], (300, 400))
        self.assertEqual(clicks[1:], [(1300, 700), (1300, 700), (1300, 700)])

    def test_main_returns_nonzero_when_missing_key_or_config(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(run_pipeline.main([]), 1)

        with tempfile.TemporaryDirectory() as tmpdir:
            missing_path = os.path.join(tmpdir, "missing.json")
            with patch.dict(
                os.environ,
                {"GEMINI_API_KEY": "dummy", "STORES_CONFIG_PATH": missing_path},
                clear=True,
            ):
                self.assertEqual(run_pipeline.main([]), 1)

            empty_path = os.path.join(tmpdir, "empty.json")
            with open(empty_path, "w", encoding="utf-8") as f:
                f.write('{"stores": []}')
            with patch.dict(
                os.environ,
                {"GEMINI_API_KEY": "dummy", "STORES_CONFIG_PATH": empty_path},
                clear=True,
            ):
                self.assertEqual(run_pipeline.main([]), 1)

    def test_norm_to_pixel_box_clamps_and_handles_inverted_coords(self):
        box = setup_store.norm_to_pixel_box([800, 900, 200, 100], 1000, 1000)
        self.assertEqual(box, {"x": 100, "y": 200, "width": 800, "height": 600})


if __name__ == "__main__":
    unittest.main()
