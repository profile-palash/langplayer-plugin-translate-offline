# Third-party notices

This add-on bundles none of the software or models below. They are
downloaded by the user, on their own computer, from the official
locations pinned in `models.json` (exact HTTPS address, size and
SHA-256), and keep their own licences. This add-on's own code is MIT
(see `LICENSE`); it does not use LibreTranslate (AGPL) or the
argostranslate Python package — it runs the Argos model files directly
with CTranslate2 and SentencePiece, splitting sentences itself.

## Translation engine (official PyPI wheels)

| Package | Pinned version | Licence | Source |
|---|---|---|---|
| CTranslate2 | 4.9.5 | MIT | https://github.com/OpenNMT/CTranslate2 |
| SentencePiece | 0.2.2 | Apache-2.0 | https://github.com/google/sentencepiece |
| NumPy | 1.26.4 / 2.3.5 (by Python version) | BSD-3-Clause (with bundled parts under compatible licences, listed in the wheel) | https://github.com/numpy/numpy |

NumPy is downloaded only because CTranslate2 imports it when the
package loads; the translation itself does not use it. PyYAML, another
declared CTranslate2 dependency, is not downloaded: only CTranslate2's
model converters use it, and this add-on never imports them.

## Language models (Argos Translate packages)

Downloaded from https://argos-net.com (the Argos Translate package
index, https://github.com/argosopentech/argospm-index). Each
`.argosmodel` package's own README is kept next to the installed model.
The bundled Stanza sentence-splitter data inside each package is not
stored or used.

Two kinds of model are pinned, and `models.json` records the licence
of each pair:

- **OPUS-MT models packaged by Argos Translate** — the package README
  states the original OPUS model is licensed **CC BY 4.0**
  (Jörg Tiedemann and Santhosh Thottingal, "OPUS-MT — Building open
  translation services for the World", EAMT 2020;
  https://github.com/Helsinki-NLP/Opus-MT). Attribution is given here
  and in each installed model's README, as CC BY 4.0 requires.
- **Models trained by Argos Open Tech** on OPUS parallel corpora (the
  corpora are named in each package's README, for example
  OpenSubtitles, ParaCrawl and UNPC) — released by Argos Open
  Technologies under **MIT/CC0**, the same licence as Argos Translate
  itself (https://github.com/argosopentech/argos-translate).

- **German ↔ English (1.3)** — the package README states no licence
  or training data at all, so its licence is recorded in `models.json`
  as not stated. It is an official Argos Translate index package, and
  the same open question below applies to it most strongly.
- **Hindi and Japanese models** also name dictionary data from
  Wiktionary (via Wiktextract; Wiktionary content is CC BY-SA) among
  their training data, in their package READMEs.

One open question to be aware of, as with any model trained on
OpenSubtitles/ParaCrawl-style corpora: the exact rights in the
training data are not documented per model beyond the package README.
LangPlayer is free and the models are downloaded by the user rather
than redistributed, but this should be re-checked before any
commercial use or before bundling a model into an installer.
