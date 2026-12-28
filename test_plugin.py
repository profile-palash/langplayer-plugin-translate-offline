#!/usr/bin/env python3
"""Unit tests for the offline translation add-on. No network, no models:
downloads are faked with small zips built here, and the translation
engine is mocked. Real-model translation is checked by hand (see
README, Development) because the models are tens of megabytes each.
"""

import hashlib
import io
import json
import os
import tempfile
import unittest
import zipfile
from unittest import mock

import main as plugin


def zip_bytes(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buffer.getvalue()


def pin(url, data):
    return {
        "file": url.rsplit("/", 1)[-1],
        "url": url,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


class FakeResponse(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def fake_config():
    """A config whose engine/model downloads are tiny fake zips."""
    wheel = zip_bytes({"ctranslate2/__init__.py": b"# fake\n"})
    model = zip_bytes(
        {
            "translate-en_bn-9_9/metadata.json": json.dumps(
                {"from_code": "en", "to_code": "bn"}
            ),
            "translate-en_bn-9_9/sentencepiece.model": b"fake",
            "translate-en_bn-9_9/model/model.bin": b"fake",
            "translate-en_bn-9_9/stanza/en/tokenize/ewt.pt": b"unused",
            "translate-en_bn-9_9/README.md": b"# English - Bengali\n",
        }
    )
    downloads = {
        "https://files.pythonhosted.org/packages/fake.whl": wheel,
        "https://argos-net.com/v1/translate-en_bn-9_9.argosmodel": model,
    }
    config = {
        "languages": ["en", "bn", "es"],
        "defaultPairs": [["en", "bn"]],
        "engine": {
            plugin.engine_key(): [
                dict(
                    package="ctranslate2",
                    version="0",
                    **pin(
                        "https://files.pythonhosted.org/packages/fake.whl", wheel
                    ),
                )
            ]
        },
        "models": {
            "en_bn": dict(
                version="9.9",
                **pin(
                    "https://argos-net.com/v1/translate-en_bn-9_9.argosmodel",
                    model,
                ),
            )
        },
    }
    return config, downloads


def opener_for(downloads, calls=None):
    def opener(request):
        if calls is not None:
            calls.append(request.full_url)
        return FakeResponse(downloads[request.full_url])

    return opener


class NormalizeTest(unittest.TestCase):
    def test_codes(self):
        self.assertEqual(plugin.normalize_lang("en-US"), "en")
        self.assertEqual(plugin.normalize_lang("BN"), "bn")
        self.assertEqual(plugin.normalize_lang("zh_TW"), "zh")
        self.assertEqual(plugin.normalize_lang(""), "")
        self.assertEqual(plugin.normalize_lang(None), "")
        self.assertEqual(plugin.normalize_lang("../etc"), "")

    def test_pairs_pivot_via_english(self):
        self.assertEqual(plugin.pairs_for("en", "bn"), [("en", "bn")])
        self.assertEqual(plugin.pairs_for("bn", "en"), [("bn", "en")])
        self.assertEqual(
            plugin.pairs_for("es", "bn"), [("es", "en"), ("en", "bn")]
        )

    def test_split_sentences(self):
        self.assertEqual(
            plugin.split_sentences("Hello there. How are you?"),
            ["Hello there.", "How are you?"],
        )
        self.assertEqual(plugin.split_sentences("one word"), ["one word"])
        self.assertEqual(
            plugin.split_sentences("First line\nSecond line"),
            ["First line", "Second line"],
        )


class EngineKeyTest(unittest.TestCase):
    def test_supported(self):
        self.assertEqual(
            plugin.engine_key((3, 12), "Linux", "x86_64"), "cp312-linux-x86_64"
        )
        self.assertEqual(
            plugin.engine_key((3, 14), "Darwin", "arm64"), "cp314-macos-arm64"
        )
        self.assertEqual(
            plugin.engine_key((3, 10), "Windows", "AMD64"),
            "cp310-windows-x86_64",
        )

    def test_unsupported(self):
        self.assertIsNone(plugin.engine_key((3, 9), "Linux", "x86_64"))
        self.assertIsNone(plugin.engine_key((3, 15), "Linux", "x86_64"))
        self.assertIsNone(plugin.engine_key((3, 12), "Linux", "riscv64"))


class DownloadTest(unittest.TestCase):
    def test_checksum_mismatch_leaves_nothing(self):
        data = b"hello"
        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "f.bin")
            with self.assertRaises(plugin.PluginError):
                plugin.download(
                    "https://argos-net.com/v1/f.bin",
                    dest,
                    len(data),
                    "0" * 64,
                    opener=lambda req: FakeResponse(data),
                )
            self.assertFalse(os.path.exists(dest))
            self.assertFalse(os.path.exists(dest + ".part"))

    def test_only_official_https(self):
        with tempfile.TemporaryDirectory() as tmp:
            for url in (
                "http://argos-net.com/v1/f.bin",
                "https://example.com/f.bin",
            ):
                with self.assertRaises(ValueError):
                    plugin.download(url, os.path.join(tmp, "f"), 1, "0" * 64)

    def test_resume(self):
        data = b"0123456789"
        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "f.bin")
            with open(dest + ".part", "wb") as fh:
                fh.write(data[:4])
            seen = {}

            def opener(request):
                seen["range"] = request.get_header("Range")
                response = FakeResponse(data[4:])
                response.status = 206
                return response

            plugin.download(
                "https://argos-net.com/v1/f.bin",
                dest,
                len(data),
                hashlib.sha256(data).hexdigest(),
                opener=opener,
            )
            self.assertEqual(seen["range"], "bytes=4-")
            with open(dest, "rb") as fh:
                self.assertEqual(fh.read(), data)


class SetupTranslateTest(unittest.TestCase):
    def test_setup_downloads_engine_and_default_model_once(self):
        config, downloads = fake_config()
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            reply = plugin.do_setup(
                config, tmp, {"action": "setup"}, opener=opener_for(downloads, calls)
            )
            self.assertTrue(reply["ok"])
            self.assertEqual(reply["pairs"], ["en_bn"])
            self.assertEqual(len(calls), 2)
            # Stanza data is not stored; the model and tokenizer are.
            model_dir = plugin.model_dir(tmp, "en", "bn")
            self.assertTrue(
                os.path.exists(os.path.join(model_dir, "sentencepiece.model"))
            )
            self.assertFalse(os.path.exists(os.path.join(model_dir, "stanza")))
            # Second setup downloads nothing.
            calls.clear()
            plugin.do_setup(
                config, tmp, {"action": "setup"}, opener=opener_for(downloads, calls)
            )
            self.assertEqual(calls, [])

    def test_translate_uses_installed_model_without_network(self):
        config, downloads = fake_config()
        with tempfile.TemporaryDirectory() as tmp:
            plugin.do_setup(config, tmp, {}, opener=opener_for(downloads))
            with mock.patch.object(
                plugin, "translate_pair", return_value="হ্যালো"
            ) as translate_pair:
                reply = plugin.do_translate(
                    config,
                    tmp,
                    {
                        "action": "translate",
                        "text": "Hello",
                        "source": "en",
                        "target": "bn",
                    },
                    opener=lambda req: self.fail("network used"),
                )
            self.assertEqual(reply, {"ok": True, "text": "হ্যালো"})
            translate_pair.assert_called_once()

    def test_same_language_and_unsupported_language(self):
        config, _ = fake_config()
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(
                plugin.do_translate(
                    config, tmp, {"text": "Hello", "source": "en", "target": "en-US"}
                ),
                {"ok": True, "text": "Hello"},
            )
            with self.assertRaises(plugin.PluginError) as caught:
                plugin.do_translate(
                    config, tmp, {"text": "Hello", "source": "en", "target": "fr"}
                )
            self.assertEqual(
                str(caught.exception), plugin.UNSUPPORTED_LANGUAGE_MESSAGE
            )

    def test_download_failure_is_plain(self):
        config, _ = fake_config()

        def opener(request):
            raise OSError("no route to host (secret detail)")

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(plugin.PluginError) as caught:
                plugin.do_translate(
                    config,
                    tmp,
                    {"text": "Hello", "source": "en", "target": "bn"},
                    opener=opener,
                )
            self.assertEqual(str(caught.exception), plugin.NOT_DOWNLOADED_MESSAGE)
            self.assertNotIn("secret", str(caught.exception))


class MainTest(unittest.TestCase):
    def run_main(self, request):
        stdin = io.StringIO(json.dumps(request))
        stdout = io.StringIO()
        with mock.patch.object(plugin.sys, "stdin", stdin), mock.patch.object(
            plugin.sys, "stdout", stdout
        ):
            plugin.main()
        return json.loads(stdout.getvalue())

    def test_bad_request_is_plain(self):
        reply = self.run_main({"action": "nope"})
        self.assertEqual(reply["error"], "translate")
        self.assertEqual(reply["message"], plugin.TRANSLATE_MESSAGE)


if __name__ == "__main__":
    unittest.main()
