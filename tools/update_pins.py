#!/usr/bin/env python3
"""Regenerate models.json with pinned engine wheels and language models.

Engine wheels come from PyPI metadata (exact file, size and SHA-256
for each supported Python/platform). Language models come from the
Argos Translate package index; the index publishes no hashes, so each
model is downloaded once here and its size and SHA-256 recorded --
that is what makes the in-plugin download verifiable. Downloads are
cached in --cache-dir so re-running is cheap.

Usage:
    python3 tools/update_pins.py --cache-dir /path/to/cache

Bump the pinned versions below deliberately, then re-test real
translation (README, Development) before releasing. Do not edit
models.json by hand.
"""

import argparse
import concurrent.futures
import hashlib
import json
import os
import re
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
USER_AGENT = "LangPlayer-Translate-Offline-Plugin (update_pins)"

LANGUAGES = ["en", "bn", "es", "hi", "ur", "ar", "de", "fr", "ja", "zh"]
DEFAULT_PAIRS = [["en", "bn"], ["bn", "en"]]

# CTranslate2 imports NumPy at package import time, so NumPy is pinned
# too. PyYAML is a declared CTranslate2 dependency but is only used by
# its converters/specs, which this plugin never imports, so it is not
# downloaded (verified against the pinned CTranslate2: importing it
# and translating works with yaml blocked).
ENGINE_VERSIONS = {"ctranslate2": "4.9.5", "sentencepiece": "0.2.2"}
NUMPY_VERSIONS = {  # by Python tag; windows-arm64 needs 2.3.5 (see below)
    "cp310": "1.26.4",
    "cp311": "1.26.4",
    "cp312": "1.26.4",
    "cp313": "2.3.5",
    "cp314": "2.3.5",
}
PYTHONS = ["cp310", "cp311", "cp312", "cp313", "cp314"]
PLATFORMS = {
    "linux-x86_64": [r"manylinux.*_x86_64"],
    "linux-arm64": [r"manylinux.*_aarch64"],
    "macos-x86_64": [r"macosx_.*_x86_64", r"macosx_.*_universal2"],
    "macos-arm64": [r"macosx_.*_arm64", r"macosx_.*_universal2"],
    "windows-x86_64": [r"win_amd64"],
    "windows-arm64": [r"win_arm64"],
}
ARGOS_INDEX_URL = (
    "https://raw.githubusercontent.com/argosopentech/argospm-index/main/index.json"
)
# The index's es_en package (1.9) is a 285 MB OPUS-MT port with a BPE
# tokenizer, which would need a Moses/BPE tokenizer this plugin does
# not ship. The older Argos-trained es_en 1.0 on the same official host
# is 87 MB, uses SentencePiece like every other pinned model, matches
# the pinned en_es 1.0, and was tested translating correctly, so it is
# pinned instead.
MODEL_OVERRIDES = {
    "es_en": "https://argos-net.com/v1/translate-es_en-1_0.argosmodel",
}


_JSON_CACHE = {}


def fetch_json(url):
    if url not in _JSON_CACHE:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=60) as response:
            _JSON_CACHE[url] = json.loads(response.read().decode("utf-8"))
    return _JSON_CACHE[url]


def pick_wheel(package, version, python_tag, platform_key):
    data = fetch_json("https://pypi.org/pypi/%s/%s/json" % (package, version))
    candidates = []
    for entry in data["urls"]:
        name = entry["filename"]
        if not name.endswith(".whl"):
            continue
        parts = name[:-4].split("-")
        if parts[-3] != python_tag or parts[-2] != python_tag:
            continue
        for rank, pattern in enumerate(PLATFORMS[platform_key]):
            if any(re.fullmatch(pattern, tag) for tag in parts[-1].split(".")):
                candidates.append((rank, parts[-1], entry))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    entry = candidates[0][2]
    return {
        "package": package,
        "version": version,
        "file": entry["filename"],
        "url": entry["url"],
        "size": entry["size"],
        "sha256": entry["digests"]["sha256"],
    }


def engine_pins():
    engine = {}
    for python_tag in PYTHONS:
        for platform_key in PLATFORMS:
            numpy_version = NUMPY_VERSIONS[python_tag]
            if platform_key == "windows-arm64":
                # NumPy 1.26.4 has no windows-arm64 wheel; 2.3.5 does
                # from cp311 up, so cp310/windows-arm64 is unsupported.
                if python_tag == "cp310":
                    continue
                numpy_version = "2.3.5"
            wheels = []
            for package, version in list(ENGINE_VERSIONS.items()) + [
                ("numpy", numpy_version)
            ]:
                wheel = pick_wheel(package, version, python_tag, platform_key)
                if wheel is None:
                    raise SystemExit(
                        "No %s %s wheel for %s-%s"
                        % (package, version, python_tag, platform_key)
                    )
                wheels.append(wheel)
            engine["%s-%s" % (python_tag, platform_key)] = wheels
    return engine


def download(url, path):
    if os.path.exists(path):
        return path
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    partial = path + ".part"
    with urllib.request.urlopen(request, timeout=300) as response, open(
        partial, "wb"
    ) as fh:
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            fh.write(chunk)
    os.replace(partial, path)
    return path


def model_pin(entry, cache_dir):
    pair = "%s_%s" % (entry["from_code"], entry["to_code"])
    url = MODEL_OVERRIDES.get(pair) or [
        link for link in entry["links"] if link.startswith("https://")
    ][0]
    path = download(url, os.path.join(cache_dir, url.rsplit("/", 1)[-1]))
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    with zipfile.ZipFile(path) as zf:
        names = [info.filename for info in zf.infolist() if not info.is_dir()]
        readme_name = [n for n in names if n.endswith("README.md")]
        readme = (
            zf.read(readme_name[0]).decode(errors="replace") if readme_name else ""
        )
        metadata = json.loads(
            zf.read([n for n in names if n.endswith("metadata.json")][0])
        )
    if not any(n.endswith("sentencepiece.model") for n in names):
        raise SystemExit(
            "%s_%s has no SentencePiece tokenizer; this plugin cannot use it"
            % (entry["from_code"], entry["to_code"])
        )
    # Licence as stated in the model package itself (see
    # THIRD-PARTY-NOTICES.md): OPUS-MT-derived packages say CC-BY 4.0;
    # Argos-trained packages name their OPUS training corpora and are
    # released by Argos Open Tech under MIT/CC0.
    if "CC-BY 4.0" in readme or "CC BY 4.0" in readme:
        licence = "CC BY 4.0 (OPUS-MT model, packaged by Argos Translate)"
    elif len([line for line in readme.splitlines() if line.strip()]) <= 1:
        licence = (
            "Not stated in the model package (Argos Translate package; "
            "see THIRD-PARTY-NOTICES.md)"
        )
    else:
        licence = "MIT/CC0 (Argos Translate model; training corpora in its README)"
    version = metadata.get("package_version") or entry["package_version"]
    return pair, {
        "version": version,
        "file": url.rsplit("/", 1)[-1],
        "url": url,
        "size": os.path.getsize(path),
        "sha256": digest.hexdigest(),
        "licence": licence,
        "targetPrefix": metadata.get("target_prefix", ""),
    }


def model_pins(cache_dir):
    index = fetch_json(ARGOS_INDEX_URL)
    wanted = [
        entry
        for entry in index
        if (entry["from_code"] == "en" and entry["to_code"] in LANGUAGES)
        or (entry["to_code"] == "en" and entry["from_code"] in LANGUAGES)
    ]
    if len(wanted) != 2 * (len(LANGUAGES) - 1):
        raise SystemExit("Argos index is missing a wanted pair: %d found" % len(wanted))
    os.makedirs(cache_dir, exist_ok=True)
    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        rows = list(pool.map(lambda entry: model_pin(entry, cache_dir), wanted))
    return dict(sorted(rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", required=True, help="model download cache")
    parser.add_argument(
        "--output", default=os.path.join(ROOT, "models.json"), help="output path"
    )
    args = parser.parse_args()
    config = {
        "languages": LANGUAGES,
        "defaultPairs": DEFAULT_PAIRS,
        "engine": engine_pins(),
        "models": model_pins(args.cache_dir),
    }
    with open(args.output, "w", encoding="utf-8") as fh:
        json.dump(config, fh, indent=2, sort_keys=True)
        fh.write("\n")
    print("Wrote %s" % args.output)
    print(
        "engine combos: %d, models: %d"
        % (len(config["engine"]), len(config["models"]))
    )


if __name__ == "__main__":
    main()
