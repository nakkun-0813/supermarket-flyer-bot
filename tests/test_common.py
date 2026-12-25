import sys
import types
import unittest
from unittest.mock import MagicMock

from pydantic import BaseModel

import common


class _DummySchema(BaseModel):
    value: str


class TestCommonHelpers(unittest.TestCase):
    def test_next_store_id_avoids_collisions_after_deletion(self):
        stores = [{"id": "store_1"}, {"id": "store_3"}]
        self.assertEqual(common.next_store_id(stores), "store_4")
        self.assertEqual(common.next_store_id([]), "store_1")

    def test_get_target_models_prefers_listed_models(self):
        client = MagicMock()
        client.models.list.return_value = [
            types.SimpleNamespace(name="models/gemini-2.5-pro"),
            types.SimpleNamespace(name="models/gemini-3.8-flash"),
            types.SimpleNamespace(name="models/text-embedding-004"),
        ]
        result = common.get_target_models(client)
        self.assertEqual(result, ["gemini-3.8-flash", "gemini-2.5-pro"])

    def test_get_target_models_dynamic_fallback_when_none_preferred(self):
        client = MagicMock()
        client.models.list.return_value = [
            types.SimpleNamespace(name="models/gemini-embedding-001", supported_actions=["embedContent"]),
            types.SimpleNamespace(name="models/gemini-2.0-flash", supported_actions=["generateContent"]),
            types.SimpleNamespace(name="models/gemini-4.0-pro", supported_actions=["generateContent"]),
            types.SimpleNamespace(name="models/gemini-4.0-flash", supported_actions=["generateContent"]),
            types.SimpleNamespace(name="models/gemini-2.5-tts", supported_actions=["generateContent"]),
        ]
        result = common.get_target_models(client)
        self.assertEqual(result, ["gemini-4.0-flash", "gemini-2.0-flash", "gemini-4.0-pro"])

    def test_call_gemini_with_fallback_retries_transient_and_falls_back(self):
        fake_genai_types = types.SimpleNamespace(GenerateContentConfig=lambda **kw: kw)
        fake_google = types.ModuleType("google")
        fake_genai = types.ModuleType("google.genai")
        fake_genai.types = fake_genai_types
        fake_google.genai = fake_genai

        client = MagicMock()
        # 1st model: 503 twice -> fallback to 2nd model: 404 -> fallback to 3rd model: success
        client.models.generate_content.side_effect = [
            RuntimeError("503 UNAVAILABLE"),
            RuntimeError("503 UNAVAILABLE"),
            RuntimeError("404 NOT_FOUND"),
            types.SimpleNamespace(text='{"value": "ok"}'),
        ]

        orig_google = sys.modules.get("google")
        orig_genai = sys.modules.get("google.genai")
        sys.modules["google"] = fake_google
        sys.modules["google.genai"] = fake_genai
        try:
            res = common.call_gemini_with_fallback(
                client=client,
                models=["m1", "m2", "m3"],
                contents=["prompt"],
                response_schema=_DummySchema,
                retry_delay=0.0,
            )
            self.assertEqual(res.value, "ok")
            self.assertEqual(client.models.generate_content.call_count, 4)
        finally:
            if orig_google is None:
                sys.modules.pop("google", None)
            else:
                sys.modules["google"] = orig_google
            if orig_genai is None:
                sys.modules.pop("google.genai", None)
            else:
                sys.modules["google.genai"] = orig_genai

    def test_call_gemini_with_fallback_fails_fast_on_auth_error(self):
        fake_genai_types = types.SimpleNamespace(GenerateContentConfig=lambda **kw: kw)
        fake_google = types.ModuleType("google")
        fake_genai = types.ModuleType("google.genai")
        fake_genai.types = fake_genai_types
        fake_google.genai = fake_genai

        client = MagicMock()
        client.models.generate_content.side_effect = RuntimeError("403 API_KEY_INVALID")

        orig_google = sys.modules.get("google")
        orig_genai = sys.modules.get("google.genai")
        sys.modules["google"] = fake_google
        sys.modules["google.genai"] = fake_genai
        try:
            with self.assertRaises(RuntimeError):
                common.call_gemini_with_fallback(
                    client=client,
                    models=["m1", "m2"],
                    contents=["prompt"],
                    response_schema=_DummySchema,
                    retry_delay=0.0,
                )
            self.assertEqual(client.models.generate_content.call_count, 1)
        finally:
            if orig_google is None:
                sys.modules.pop("google", None)
            else:
                sys.modules["google"] = orig_google
            if orig_genai is None:
                sys.modules.pop("google.genai", None)
            else:
                sys.modules["google.genai"] = orig_genai

    def test_click_and_follow_popup_switches_to_new_page(self):
        main_page = MagicMock()
        main_page.viewport_size = {"width": 1440, "height": 1400}
        popup_page = MagicMock()

        context = MagicMock()
        context.pages = [main_page]

        def _click_side_effect(x, y):
            context.pages.append(popup_page)

        main_page.mouse.click.side_effect = _click_side_effect

        active = common.click_and_follow_popup(context, main_page, x=100, y=200, wait_ms=10)
        self.assertIs(active, popup_page)
        popup_page.set_viewport_size.assert_called_once_with({"width": 1440, "height": 1400})
        popup_page.evaluate.assert_called_with("window.scrollTo(0, 0)")

    def test_goto_with_fallback_falls_back_on_networkidle_timeout(self):
        page = MagicMock()
        page.url = "https://example.com/flyer"
        page.goto.side_effect = TimeoutError("networkidle timeout")

        common.goto_with_fallback(page, "https://example.com/flyer", settle_ms=10)
        page.wait_for_load_state.assert_called_once_with("load", timeout=10000)
        page.evaluate.assert_called_with("window.scrollTo(0, 0)")


if __name__ == "__main__":
    unittest.main()
