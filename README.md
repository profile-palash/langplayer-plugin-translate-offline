# Offline translation — LangPlayer add-on

Translate a clicked word or a subtitle line in
[LangPlayer](https://github.com/profile-palash/langplayer-desktop) **on
this computer, without internet** — English, Bengali, Spanish, Hindi,
Urdu, Arabic, German, French, Japanese and Chinese. Pairs that do not
involve English go through English (for example Spanish → English →
Bengali), so those can be a little less exact.

Install it in LangPlayer under **Settings → Add-ons → Translation**.
When it is installed, LangPlayer asks it first for the languages above;
if it cannot translate, LangPlayer's built-in translator is used
instead. Removing or switching it off in Add-ons brings the built-in
translator back.

**Privacy, in plain words:** words and lines are translated on this
computer and are never sent anywhere. The only internet use is
downloading the translation engine and language files once, during
setup and the first time you use a new language. After that it works
fully offline.

## Downloads and space

Nothing is bundled in this add-on (the zip is a few tens of kilobytes)
or in LangPlayer. Setup downloads, over HTTPS and checked against the
exact sizes and SHA-256 hashes pinned in `models.json`:

- the translation engine (CTranslate2 + SentencePiece + NumPy, official
  PyPI wheels for this computer's Python and platform): about
  **14–50 MB** depending on the computer; and
- English ↔ Bengali language models: about **142 MB**.

So setup is about **160–190 MB** once. Each other language is another
**130–300 MB** (both directions; German is the largest) the first time you use it; if that
download is interrupted it resumes next time instead of starting
again, and until it finishes LangPlayer simply uses its built-in
translator. Downloads live in LangPlayer's app data
(`plugin-data/translate-offline`), so updating this add-on does not
download them again.

It needs Python 3.10–3.14 already on the computer (the same Python
LangPlayer uses for every Python add-on), on Windows, macOS or Linux
(x86_64 or arm64; Python 3.10 on Windows arm64 is not covered). On a
computer it cannot run on, setup says so in plain words and LangPlayer
keeps using its built-in translator.

Nothing runs in the background: LangPlayer starts this add-on for one
word or line, it answers and exits, so it uses no memory while you
watch. A line takes about a second or two on a typical computer.

## How LangPlayer talks to it

One JSON request on stdin, one JSON reply on stdout, then the add-on
exits.

```json
{"action": "setup"}
{"action": "translate", "text": "Hello, how are you?", "source": "en", "target": "bn"}
```

Reply: `{"ok": true, "text": "..."}`. On failure (language not
downloaded yet and no internet, unsupported language or computer) it
replies `{"error": "translate", "message": "<plain-language text>"}`
and LangPlayer falls back.

`setup` may also carry `"languages": ["es", "hi"]` to download those
languages (both directions with English) right away instead of on
first use. `{"action": "status"}` replies with the supported languages
and the pairs already downloaded.

## Development

```sh
python3 -m unittest test_plugin -v    # mocked downloads, no network
# Real setup + translation in an isolated data folder (downloads ~190 MB):
export LANGPLAYER_TRANSLATE_OFFLINE_PLUGIN_DATA=/tmp/translate-offline-data
echo '{"action":"setup"}' | python3 main.py
echo '{"action":"translate","text":"Hello, how are you today?","source":"en","target":"bn"}' | python3 main.py
echo '{"action":"translate","text":"Hello, how are you today?","source":"en","target":"es"}' | python3 main.py
python3 tools/update_pins.py --cache-dir /path/to/model-cache   # re-pin models.json
python3 make_release.py               # release zip + latest.json
```

## Licence

MIT — see `LICENSE`. The downloaded engine and language models keep
their own licences; see `THIRD-PARTY-NOTICES.md`.

## Add-on contract

`plugin.json` declares this add-on's category, capabilities,
languages/hosts, sign-in needs, setup and settings schema version 2
for LangPlayer's pluggable add-on core. The older fields stay, so
LangPlayer 0.1.16 keeps working with it.
