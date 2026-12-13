"""Unit tests that run without ComfyUI or a live Ollama instance.

Run from the repository root:  python -m unittest discover -s tests
"""
import math
import os
import sys
import types
import unittest
from unittest.mock import patch

# Stub the modules ComfyUI provides at runtime before importing the node.
aiohttp = types.ModuleType("aiohttp")
aiohttp.web = types.SimpleNamespace(json_response=lambda data: data)
sys.modules.setdefault("aiohttp", aiohttp)

server = types.ModuleType("server")


class _Routes:
    def post(self, _path):
        return lambda fn: fn

    def get(self, _path):
        return lambda fn: fn


server.PromptServer = types.SimpleNamespace(
    instance=types.SimpleNamespace(routes=_Routes()))
sys.modules.setdefault("server", server)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ollama_prompt_enhancer as ope  # noqa: E402


class GeneratePromptTest(unittest.TestCase):
    def fake_post(self, content):
        captured = {}

        def _post(url, payload, timeout):
            captured.update(url=url, payload=payload, timeout=timeout)
            return {"message": {"content": content}}

        return captured, _post

    def test_payload_and_think_stripping(self):
        captured, post = self.fake_post("<think>secret</think>\nA detailed prompt")
        with patch.object(ope, "_post_json", post):
            result = ope.generate_prompt(
                "a cat", "llama3.2", "http://127.0.0.1:11434/", 120,
                ope.NONE_CHOICE, 0.7, -1, "-1")
        self.assertEqual(result, "A detailed prompt")
        self.assertEqual(captured["url"], "http://127.0.0.1:11434/api/chat")
        # Numeric keep_alive must go out as a number, not the string "-1".
        self.assertEqual(captured["payload"]["keep_alive"], -1)
        self.assertNotIn("seed", captured["payload"]["options"])

    def test_keep_alive_duration_string_kept(self):
        captured, post = self.fake_post("prompt")
        with patch.object(ope, "_post_json", post):
            ope.generate_prompt("a cat", "m", ope.DEFAULT_URL, 60,
                                ope.NONE_CHOICE, 0.5, 42, "5m")
        self.assertEqual(captured["payload"]["keep_alive"], "5m")
        self.assertEqual(captured["payload"]["options"]["seed"], 42)

    def test_code_fence_unwrapped(self):
        _, post = self.fake_post("```\na detailed prompt\n```")
        with patch.object(ope, "_post_json", post):
            result = ope.generate_prompt("a cat", "m", ope.DEFAULT_URL, 60,
                                         ope.NONE_CHOICE, 0.7, -1, "")
        self.assertEqual(result, "a detailed prompt")

    def test_empty_text_is_an_error(self):
        with self.assertRaises(ValueError):
            ope.generate_prompt("  ", "m", ope.DEFAULT_URL, 60,
                                ope.NONE_CHOICE, 0.7, -1, "")

    def test_invalid_url_is_an_error(self):
        with self.assertRaises(ValueError):
            ope.generate_prompt("a cat", "m", "127.0.0.1:11434", 60,
                                ope.NONE_CHOICE, 0.7, -1, "")


class ImageTest(unittest.TestCase):
    def test_images_sent_in_user_message(self):
        captured = {}

        def post(url, payload, timeout):
            captured.update(payload=payload)
            return {"message": {"content": "prompt from image"}}

        with patch.object(ope, "_post_json", post):
            result = ope.generate_prompt(
                "", "llava", ope.DEFAULT_URL, 60, ope.NONE_CHOICE,
                0.7, -1, "", images=["aGVsbG8="])
        self.assertEqual(result, "prompt from image")
        user_message = captured["payload"]["messages"][1]
        self.assertEqual(user_message["images"], ["aGVsbG8="])
        # Empty text + image falls back to a default instruction.
        self.assertIn("reference image", user_message["content"])

    def test_text_plus_image_marks_image_as_reference(self):
        captured = {}

        def post(url, payload, timeout):
            captured.update(payload=payload)
            return {"message": {"content": "prompt"}}

        with patch.object(ope, "_post_json", post):
            ope.generate_prompt("a girl", "llava", ope.DEFAULT_URL, 60,
                                ope.NONE_CHOICE, 0.7, -1, "", images=["aGVsbG8="])
        content = captured["payload"]["messages"][1]["content"]
        self.assertIn("a girl", content)
        self.assertIn("visual reference", content)

    def test_encode_images_produces_jpeg_base64(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("numpy not available")
        import base64
        image = np.zeros((2, 16, 24, 3), dtype="float32")
        encoded = ope.encode_images(image)
        self.assertEqual(len(encoded), 2)
        self.assertTrue(base64.b64decode(encoded[0]).startswith(b"\xff\xd8"))  # JPEG SOI

    def test_encode_images_none(self):
        self.assertEqual(ope.encode_images(None), [])


class IsChangedTest(unittest.TestCase):
    def test_generate_on_run_always_reruns(self):
        value = ope.OllamaPromptEnhancer.IS_CHANGED("a", "b", True)
        self.assertTrue(math.isnan(value))

    def test_empty_stored_result_always_reruns(self):
        # run() falls back to generating when enhanced_text is empty,
        # so that case must not be served from cache either.
        value = ope.OllamaPromptEnhancer.IS_CHANGED("a", "  ", False)
        self.assertTrue(math.isnan(value))

    def test_stored_result_is_cached(self):
        a = ope.OllamaPromptEnhancer.IS_CHANGED("a", "b", False)
        b = ope.OllamaPromptEnhancer.IS_CHANGED("a", "b", False)
        self.assertEqual(a, b)


class ModelChoicesTest(unittest.TestCase):
    def setUp(self):
        ope._MODEL_CACHE.update(at=0.0, models=None)

    def test_fallback_when_ollama_unreachable(self):
        with patch.object(ope, "fetch_models", side_effect=RuntimeError("down")):
            self.assertEqual(ope.model_choices(), ["llama3.2"])

    def test_installed_models_become_dropdown(self):
        with patch.object(ope, "fetch_models", return_value=["qwen3:8b", "llava"]):
            choices, options = ope.OllamaPromptEnhancer.INPUT_TYPES()["required"]["model"]
        self.assertEqual(choices, ["qwen3:8b", "llava"])
        self.assertEqual(options["default"], "qwen3:8b")

    def test_any_model_name_validates(self):
        self.assertTrue(ope.OllamaPromptEnhancer.VALIDATE_INPUTS("not-installed-yet"))


class InstructionTest(unittest.TestCase):
    def test_none_uses_fallback(self):
        self.assertEqual(ope.resolve_instruction(ope.NONE_CHOICE),
                         ope.FALLBACK_SYSTEM)

    def test_path_traversal_is_contained(self):
        with self.assertRaises(FileNotFoundError):
            ope.read_instruction_file("../../etc/passwd.md")


if __name__ == "__main__":
    unittest.main()
