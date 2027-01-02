#!/usr/bin/env python3
"""Offline translation add-on for LangPlayer (plugin type "translate").

LangPlayer sends one JSON request on stdin and reads one JSON reply on
stdout, then this program exits -- nothing stays running and no memory
is used while you watch:

    {"action": "setup"}
    {"action": "translate", "text": "Hello", "source": "en", "target": "bn"}

Reply: {"ok": true, "text": "..."} or, on failure,
{"error": "translate", "message": "<plain-language text>"}.

Translation itself happens entirely on this computer. The only network
use is one-time setup downloads, all pinned in models.json by exact
HTTPS address, size and SHA-256:

  * the translation engine -- CTranslate2 + SentencePiece (+ NumPy,
    which CTranslate2 imports) as official PyPI wheels matching this
    computer's Python version and platform; and
  * Argos Translate language models (English <-> Bengali during setup;
    any other supported pair the first time it is used, resuming if a
    download is interrupted).

Nothing is bundled in the add-on zip or in LangPlayer. Downloads are
stored outside the replaceable plugin directory, in per-user app data
(plugin-data/translate-offline, or $LANGPLAYER_TRANSLATE_OFFLINE_PLUGIN_DATA),
so updating the add-on does not download them again. Pairs that do not
involve English go through English (for example Spanish -> English ->
Bengali), the same way Argos Translate pivots.
"""

import errno
import hashlib
import json
import os
import platform
import re
import shutil
import sys
import sysconfig
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from contextlib import contextmanager
from urllib.parse import urlsplit

ROOT = os.path.dirname(os.path.abspath(__file__))
PLUGIN_ID = "translate-offline"
USER_AGENT = "LangPlayer-Translate-Offline-Plugin"
MAX_TEXT_CHARS = 5000
LOCK_STALE_SECONDS = 15 * 60

# Only these two official HTTPS locations may ever be downloaded from.
ALLOWED_HOSTS = ("files.pythonhosted.org", "argos-net.com")

SETUP_MESSAGE = (
    "Could not set up translation without internet. "
    "Check your internet connection and try again."
)
UNSUPPORTED_MESSAGE = "Translation without internet does not work on this computer yet."
TRANSLATE_MESSAGE = "Could not translate that without internet right now."
NOT_DOWNLOADED_MESSAGE = (
    "That language is not downloaded yet. Connect to the internet once "
    "to download it, then it works without internet."
)
UNSUPPORTED_LANGUAGE_MESSAGE = (
    "Translation without internet does not cover that language yet."
)


class PluginError(Exception):
    """An error whose message is safe to show to the user."""


def load_config(path=None):
    with open(path or os.path.join(ROOT, "models.json"), encoding="utf-8") as fh:
        return json.load(fh)


def plugin_data_dir():
    override = os.environ.get(
        "LANGPLAYER_TRANSLATE_OFFLINE_PLUGIN_DATA", ""
    ).strip()
    if override:
        return os.path.abspath(override)
    return os.path.normpath(
        os.path.join(ROOT, "..", "..", "plugin-data", PLUGIN_ID)
    )


def normalize_lang(code):
    """'en_US' / 'EN' -> 'en'; 'zh-TW' -> 'zh'; anything unusable -> ''."""
    if not isinstance(code, str):
        return ""
    base = re.split(r"[-_]", code.strip().lower())[0]
    return base if re.fullmatch(r"[a-z]{2,3}", base or "") else ""


def platform_key(system=None, machine=None):
    system = (system or platform.system()).lower()
    machine = (machine or platform.machine()).lower()
    machine = {
        "amd64": "x86_64",
        "x64": "x86_64",
        "aarch64": "arm64",
        "arm64": "arm64",
    }.get(machine, machine)
    system = {"darwin": "macos", "windows": "windows", "linux": "linux"}.get(
        system
    )
    if system is None or machine not in ("x86_64", "arm64"):
        return None
    return "%s-%s" % (system, machine)


def engine_key(version_info=None, system=None, machine=None):
    """models.json engine key for this Python/platform, or None.

    Only regular (non free-threaded) CPython 3.10-3.14 has pinned
    wheels for every engine package; anything else is unsupported.
    """
    version = version_info or sys.version_info
    if not (3, 10) <= (version[0], version[1]) <= (3, 14):
        return None
    if sysconfig.get_config_var("Py_GIL_DISABLED"):
        return None
    plat = platform_key(system, machine)
    if plat is None:
        return None
    return "cp%d%d-%s" % (version[0], version[1], plat)


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _check_url(url):
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.netloc not in ALLOWED_HOSTS
        or parsed.query
        or parsed.fragment
        or ".." in parsed.path.split("/")
    ):
        raise ValueError("downloads must use official HTTPS URLs")


def download(url, destination, size, sha256, opener=None):
    """Download to destination, verifying the pinned size and SHA-256.

    An interrupted download keeps its .part file and the next attempt
    resumes it with a Range request, so a first-use language download
    that outlives LangPlayer's translate timeout still finishes over
    later attempts instead of starting again. The file only appears
    at destination once it is complete and verified.
    """
    _check_url(url)
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    if os.path.exists(destination):
        if os.path.getsize(destination) == size and _sha256(destination) == sha256:
            return destination
        os.remove(destination)
    partial = destination + ".part"
    have = os.path.getsize(partial) if os.path.exists(partial) else 0
    if have > size:
        os.remove(partial)
        have = 0
    headers = {"User-Agent": USER_AGENT}
    if have:
        headers["Range"] = "bytes=%d-" % have
    request = urllib.request.Request(url, headers=headers)
    open_url = opener or (lambda req: urllib.request.urlopen(req, timeout=60))
    try:
        with open_url(request) as response:
            # If the server ignored the Range request, start again.
            if have and getattr(response, "status", 200) != 206:
                have = 0
            with open(partial, "ab" if have else "wb") as fh:
                written = have
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > size:
                        raise PluginError(SETUP_MESSAGE)
                    fh.write(chunk)
        if os.path.getsize(partial) != size or _sha256(partial) != sha256:
            # Wrong bytes will never become right by resuming.
            os.remove(partial)
            raise PluginError(SETUP_MESSAGE)
        os.replace(partial, destination)
    except PluginError:
        raise
    except BaseException as exc:
        # Keep the .part file for resume, except when the disk is full.
        if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
            try:
                os.remove(partial)
            except OSError:
                pass
            raise PluginError(
                "There is not enough space on this computer "
                "for translation without internet."
            )
        raise
    return destination


@contextmanager
def _install_lock(data_dir, wait_seconds):
    """Serialise downloads so two requests cannot fetch the same file."""
    os.makedirs(data_dir, exist_ok=True)
    lock_path = os.path.join(data_dir, ".install.lock")
    deadline = time.monotonic() + wait_seconds
    fd = None
    while fd is None:
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                stale = time.time() - os.path.getmtime(lock_path) > LOCK_STALE_SECONDS
            except OSError:
                stale = False
            if stale:
                try:
                    os.remove(lock_path)
                    continue
                except OSError:
                    pass
            if time.monotonic() > deadline:
                raise PluginError(
                    "Translation without internet is still setting up. "
                    "Please try again in a moment."
                )
            time.sleep(0.25)
    try:
        os.write(fd, str(os.getpid()).encode())
        yield
    finally:
        os.close(fd)
        try:
            os.remove(lock_path)
        except OSError:
            pass


def _safe_join(base, name):
    target = os.path.normpath(os.path.join(base, name))
    if target != base and not target.startswith(base + os.sep):
        raise PluginError(SETUP_MESSAGE)
    return target


def _extract_zip(zip_path, destination, keep=None):
    """Extract a zip, refusing paths that escape destination.

    keep(name) may return the name to store a file under, or None to
    skip it. Stored names are still checked for safety.
    """
    os.makedirs(destination, exist_ok=True)
    base = os.path.abspath(destination)
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            stored = keep(info.filename) if keep else info.filename
            if stored is None:
                continue
            target = _safe_join(base, stored)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            if stored.endswith((".so", ".dylib", ".pyd")):
                os.chmod(target, 0o755)


def _read_marker(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _write_marker(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
        fh.write("\n")


def engine_site_dir(data_dir, key):
    return os.path.join(data_dir, "engine-" + key, "site")


def ensure_engine(config, data_dir, opener=None):
    """Download and unpack the pinned engine wheels if needed."""
    key = engine_key()
    wheels = (config.get("engine") or {}).get(key or "")
    if not wheels:
        raise PluginError(UNSUPPORTED_MESSAGE)
    engine_dir = os.path.join(data_dir, "engine-" + key)
    marker = _read_marker(os.path.join(engine_dir, "installed.json"))
    wanted = {
        "key": key,
        "wheels": {w["package"]: w["sha256"] for w in wheels},
    }
    if marker == wanted and os.path.isdir(engine_site_dir(data_dir, key)):
        return key
    downloads = os.path.join(data_dir, "downloads")
    paths = []
    for wheel in wheels:
        paths.append(
            download(
                wheel["url"],
                os.path.join(downloads, wheel["file"]),
                wheel["size"],
                wheel["sha256"],
                opener=opener,
            )
        )
    staging = tempfile.mkdtemp(prefix=".engine-", dir=data_dir)
    try:
        site = os.path.join(staging, "site")
        for path in paths:
            _extract_zip(path, site)
        _write_marker(os.path.join(staging, "installed.json"), wanted)
        shutil.rmtree(engine_dir, ignore_errors=True)
        os.replace(staging, engine_dir)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    # The wheels and any engine for another Python are dead weight now.
    for path in paths:
        try:
            os.remove(path)
        except OSError:
            pass
    for name in os.listdir(data_dir):
        if name.startswith("engine-") and name != "engine-" + key:
            shutil.rmtree(os.path.join(data_dir, name), ignore_errors=True)
    return key


def model_dir(data_dir, source, target):
    return os.path.join(data_dir, "models", "%s_%s" % (source, target))


def model_installed(config, data_dir, source, target):
    info = (config.get("models") or {}).get("%s_%s" % (source, target))
    if not info:
        return False
    marker = _read_marker(
        os.path.join(model_dir(data_dir, source, target), "installed.json")
    )
    return bool(marker) and marker.get("sha256") == info["sha256"]


def ensure_model(config, data_dir, source, target, opener=None):
    """Download and unpack one pinned Argos model if needed."""
    pair = "%s_%s" % (source, target)
    info = (config.get("models") or {}).get(pair)
    if not info:
        raise PluginError(UNSUPPORTED_LANGUAGE_MESSAGE)
    if model_installed(config, data_dir, source, target):
        return pair
    archive = download(
        info["url"],
        os.path.join(data_dir, "downloads", info["file"]),
        info["size"],
        info["sha256"],
        opener=opener,
    )

    def keep(name):
        # The .argosmodel zip wraps everything in one top folder.
        # Keep the model, its tokenizer and its readme/licence note;
        # the bundled Stanza sentence splitter is not used (sentences
        # are split in split_sentences below), so it is not stored.
        parts = name.split("/", 1)
        rest = parts[1] if len(parts) == 2 else name
        if rest.startswith("model/") or rest in (
            "sentencepiece.model",
            "bpe.model",
            "metadata.json",
            "README.md",
        ):
            return rest
        return None

    staging = tempfile.mkdtemp(prefix=".model-", dir=data_dir)
    try:
        _extract_zip(archive, staging, keep=keep)
        metadata = _read_marker(os.path.join(staging, "metadata.json")) or {}
        if (
            metadata.get("from_code") != source
            or metadata.get("to_code") != target
            or not os.path.isdir(os.path.join(staging, "model"))
            or not (
                os.path.exists(os.path.join(staging, "sentencepiece.model"))
                or os.path.exists(os.path.join(staging, "bpe.model"))
            )
        ):
            raise PluginError(SETUP_MESSAGE)
        _write_marker(
            os.path.join(staging, "installed.json"),
            {"pair": pair, "version": info["version"], "sha256": info["sha256"]},
        )
        destination = model_dir(data_dir, source, target)
        os.makedirs(os.path.dirname(destination), exist_ok=True)
        shutil.rmtree(destination, ignore_errors=True)
        os.replace(staging, destination)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    try:
        os.remove(archive)
    except OSError:
        pass
    return pair


def installed_pairs(config, data_dir):
    pairs = []
    for pair in sorted(config.get("models") or {}):
        source, _, target = pair.partition("_")
        if model_installed(config, data_dir, source, target):
            pairs.append(pair)
    return pairs


def pairs_for(source, target):
    """Model pairs needed: direct with English, else pivot via English."""
    if source == "en" or target == "en":
        return [(source, target)]
    return [(source, "en"), ("en", target)]


_SENTENCE_END = re.compile(r"(?<=[.!?…।])\s+")


def split_sentences(text):
    """Split a word/line into sentences for the model.

    Subtitle lines are usually one sentence; this only matters for a
    longer pasted line. Newlines (paragraphs) are kept as breaks.
    """
    sentences = []
    for paragraph in text.split("\n"):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        for sentence in _SENTENCE_END.split(paragraph):
            sentence = sentence.strip()
            if sentence:
                sentences.append(sentence)
    return sentences


def _load_engine(data_dir, key):
    site = engine_site_dir(data_dir, key)
    if site not in sys.path:
        sys.path.insert(0, site)
    import ctranslate2
    import sentencepiece

    return ctranslate2, sentencepiece


def translate_pair(config, data_dir, key, text, source, target):
    """Translate with one installed model. Engine must be installed."""
    ctranslate2, sentencepiece = _load_engine(data_dir, key)
    directory = model_dir(data_dir, source, target)
    metadata = _read_marker(os.path.join(directory, "metadata.json")) or {}
    sp_path = os.path.join(directory, "sentencepiece.model")
    if not os.path.exists(sp_path):
        # Every model pinned in models.json ships a SentencePiece
        # tokenizer; a BPE-only model would need a different tokenizer
        # and is refused plainly rather than mistranslated.
        raise PluginError(TRANSLATE_MESSAGE)
    processor = sentencepiece.SentencePieceProcessor(model_file=sp_path)
    translator = ctranslate2.Translator(
        os.path.join(directory, "model"),
        device="cpu",
        inter_threads=1,
        intra_threads=max(1, min(4, os.cpu_count() or 1)),
    )
    sentences = split_sentences(text)
    tokenized = [processor.encode(sentence, out_type=str) for sentence in sentences]
    prefix = metadata.get("target_prefix") or ""
    results = translator.translate_batch(
        tokenized,
        target_prefix=[[prefix]] * len(tokenized) if prefix else None,
        replace_unknowns=True,
        beam_size=4,
        length_penalty=0.2,
    )
    translated = []
    for result in results:
        value = processor.decode_pieces(result.hypotheses[0])
        # OPUS-MT-derived models leave the SentencePiece space marker
        # in the decoded text; Argos Translate replaces it the same way.
        value = value.replace("▁", " ").strip()
        if prefix and value.startswith(prefix):
            value = value[len(prefix):].strip()
        translated.append(value)
    return " ".join(part for part in translated if part).strip()


def ensure_ready(config, data_dir, pairs, wait_seconds, opener=None):
    """Install engine + models under the lock; return the engine key."""
    with _install_lock(data_dir, wait_seconds):
        try:
            key = ensure_engine(config, data_dir, opener=opener)
            for source, target in pairs:
                ensure_model(config, data_dir, source, target, opener=opener)
        except PluginError:
            raise
        except (OSError, urllib.error.URLError, zipfile.BadZipFile, ValueError):
            raise PluginError(NOT_DOWNLOADED_MESSAGE)
    return key


def do_setup(config, data_dir, request, opener=None):
    pairs = [tuple(pair) for pair in config.get("defaultPairs") or []]
    for lang in request.get("languages") or []:
        lang = normalize_lang(lang)
        if lang and lang != "en":
            pairs.extend([("en", lang), (lang, "en")])
    for pair in request.get("pairs") or []:
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            pairs.append((normalize_lang(pair[0]), normalize_lang(pair[1])))
    pairs = sorted({pair for pair in pairs if all(pair) and pair[0] != pair[1]})
    try:
        ensure_ready(config, data_dir, pairs, wait_seconds=10 * 60, opener=opener)
    except PluginError as exc:
        if str(exc) == NOT_DOWNLOADED_MESSAGE:
            raise PluginError(SETUP_MESSAGE)
        raise
    return {
        "ok": True,
        "languages": config.get("languages") or [],
        "pairs": installed_pairs(config, data_dir),
    }


def do_translate(config, data_dir, request, opener=None):
    text = (request.get("text") or "").strip()
    source = normalize_lang(request.get("source"))
    target = normalize_lang(request.get("target"))
    languages = config.get("languages") or []
    if not text or len(text) > MAX_TEXT_CHARS or not source or not target:
        raise PluginError(TRANSLATE_MESSAGE)
    if source == target:
        return {"ok": True, "text": text}
    if source not in languages or target not in languages:
        raise PluginError(UNSUPPORTED_LANGUAGE_MESSAGE)
    pairs = pairs_for(source, target)
    # Fast path: everything already downloaded, no lock, no network.
    key = engine_key()
    ready = (
        key
        and os.path.isdir(engine_site_dir(data_dir, key))
        and all(
            model_installed(config, data_dir, s, t) for s, t in pairs
        )
    )
    if not ready:
        key = ensure_ready(config, data_dir, pairs, wait_seconds=20, opener=opener)
    try:
        value = text
        for pair_source, pair_target in pairs:
            value = translate_pair(
                config, data_dir, key, value, pair_source, pair_target
            )
    except PluginError:
        raise
    except Exception:
        raise PluginError(TRANSLATE_MESSAGE)
    if not value:
        raise PluginError(TRANSLATE_MESSAGE)
    return {"ok": True, "text": value}


def main():
    try:
        request = json.load(sys.stdin)
        if not isinstance(request, dict):
            raise ValueError("request is not an object")
    except Exception:
        print(json.dumps({"error": "translate", "message": TRANSLATE_MESSAGE}))
        return
    action = request.get("action")
    try:
        config = load_config()
        data_dir = plugin_data_dir()
        if action == "setup":
            reply = do_setup(config, data_dir, request)
        elif action == "translate":
            reply = do_translate(config, data_dir, request)
        elif action == "status":
            reply = {
                "ok": True,
                "languages": config.get("languages") or [],
                "pairs": installed_pairs(config, data_dir),
            }
        else:
            raise PluginError(TRANSLATE_MESSAGE)
    except PluginError as exc:
        print(
            json.dumps(
                {"error": "translate", "message": str(exc)}, ensure_ascii=False
            )
        )
        return
    except Exception:
        message = SETUP_MESSAGE if action == "setup" else TRANSLATE_MESSAGE
        print(json.dumps({"error": "translate", "message": message}))
        return
    print(json.dumps(reply, ensure_ascii=False))


if __name__ == "__main__":
    main()
