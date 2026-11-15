# SWTOR translation toolkit

Tools for translating *Star Wars: The Old Republic* into a language the game does not ship in, built while making a complete Turkish patch (732,000 of 734,000 lines, verified in the running game on Steam build 26644949).

This is the working toolchain of one finished translation, published so others can do the same for their own language. It is not a one-click product: the pipeline is real and tested, but parts of it are written for Turkish and you will need to adapt them. The section [Adapting it to another language](#adapting-it-to-another-language) says exactly which parts.

**Türkçe özet aşağıda:** [Türkçe](#türkçe)

## What is in here

| Path | What it is |
|---|---|
| `tools/` | The pipeline: indexing the game's text, building translation requests with context, running the translation, validating it, writing the game archives, patching fonts, building an installer. 83 Python files, 465 unit tests. |
| `installer/TurkceYamaKur.cs` | Source of a single-file Windows installer (frameless poster window, right-click menu) that applies the patch as a delta to the player's own game files. |
| `context/` | The database schema, the translation policy, and the Turkish glossary (as a worked example of both). |
| `docs/` | Design notes and the full development log, in Turkish. The log records every measurement, dead end and fix; it is long, and it is where the reasons live. |

## What is deliberately not in here

- **No game files.** No archives, no extracted text, no fonts, no context database. You generate all of that from your own installed copy of the game.
- **No finished translation and no installer binary.** The repository is tools and documentation.
- **No API keys.** The translation step reads keys from a `.env` file that you create and that `.gitignore` excludes.

## How the pipeline works

1. **Index.** `context_build.py` and the `context_*` / `conversation_*` / `ui_*` / `gamedata_*` tools read the game's `.tor` archives into a SQLite database: every string, where it is referenced from, which conversation it belongs to and who speaks it.
2. **Packets.** `produce_batches.py` writes one "packet" per line: the English text, its protected tokens (variables, markup), the surrounding dialogue, the matching glossary entries and the policy. Each packet carries a fingerprint, so a translation is always tied to the context it was made with.
3. **Translate.** `translate_run.py` groups packets into requests, sends them to an LLM (Gemini free-tier keys, rotated), validates every answer, and writes only validated translations. It resumes where it stopped.
4. **Validate.** `context_rules.validate_translation` refuses a translation that changes a variable, markup, a format field or the line structure. Refused lines stay untranslated rather than risk breaking the client.
5. **Write the archive.** `build_full_patch.py` rewrites every string table inside `swtor_en-us_global_1.tor`. The archive's file table is covered by an RSA signature; `lookup3_balance.py` adds balancing records so the existing signature still verifies. No executable is modified.
6. **Fonts.** The game draws text in two different fonts stored in two different archives. `font_patch.py` patches the font library; `ui_font_patch.py` patches the header font embedded in the interface movies.
7. **Installer.** `make_installer_delta.py` and `build_installer.py` pack the three patched archives as deltas against the originals and compile the installer.

Every stage that writes into the game builds a separate candidate first, verifies it by reading it back, refuses to install over a file it does not recognise, and has a `--restore`.

## Requirements

- Windows, the game installed, Python 3.11+
- `pip install -r requirements.txt`
- For the translation step: one or more Gemini API keys in `.env` in the game folder, as `GEMINI_API_KEYS=key1,key2,...`
- For the installer: nothing extra (it is compiled with the `csc.exe` that ships with Windows)

The tools locate the game relative to themselves and expect to live in a folder named `TurkceYama` inside the game directory:

```
Star Wars - The Old Republic/
├── Assets/
├── swtor/
└── TurkceYama/        <- clone this repository here, under this name
    ├── tools/
    ├── context/
    └── ...
```

Run the tests from `TurkceYama/tools`:

```
python -X utf8 -m unittest discover -p "test_*.py"
```

463 of them run on a fresh clone placed as described; the remaining two need files extracted from the game (`out/`) and fail until you have built those. Many tests read the real game archives, so they need the game installed.

## Commands that were used for the Turkish patch

```
# translate (resumes; run from the game folder)
python -X utf8 TurkceYama/tools/translate_run.py --send --env-keys --key-file .env \
    --model gemini-3.1-flash-lite --budget-tokens 200000000 --max-lines 25 \
    --pace 6.0 --parallel 10 --report TurkceYama/out/translation_run.json

# build / install / restore the text archive (game closed)
python -X utf8 TurkceYama/tools/build_full_patch.py
python -X utf8 TurkceYama/tools/build_full_patch.py --apply
python -X utf8 TurkceYama/tools/build_full_patch.py --restore

# fonts
python -X utf8 TurkceYama/tools/font_patch.py --apply
python -X utf8 TurkceYama/tools/ui_font_patch.py --apply

# installer
python -X utf8 TurkceYama/tools/build_installer.py
```

For indexing and packet production, read the docstrings of `context_build.py`, `produce_batches.py` and `batch_plan.py`; those stages were run once and are documented in `docs/BAGLAM_MIMARISI.md`.

## Adapting it to another language

Language-neutral, usable as they are: the archive reader and writer, the signature balancing, the indexer, packet production, the translation runner, validation of variables and markup, the installer.

Written for Turkish, and yours to change:

| What | Where | What to do |
|---|---|---|
| Target language and style rules | `context/translation_policy.json` | Rewrite for your language. |
| Terminology | `context/glossary.json` | Start empty or translate the entries. Decide rank and faction names early: the model is consistent inside a scene, not across scenes. |
| The prompt's opening line | `tools/translate_view.py` | It says "into Turkish". |
| A Turkish-only validation rule | `tools/context_rules.py` (`dynamic_turkish_suffix_requires_review`) | Remove or replace with what your grammar needs. |
| Spelling pass | `tools/turkish_orthography.py` | Turkish-specific; drop it or write your own. |
| Capital letters | `turkish_upper` in `tools/build_full_patch.py` | Turkish i/İ and ı/I rules. |
| Missing glyphs | `tools/turkish_fonts.py`, `tools/glyph_geometry.py` | Composes Ğ ğ İ Ş ş from existing outlines. If your language fits in Latin-1 (Spanish, Italian, Portuguese…) you need no font work at all. Otherwise adapt `compose` to your accents. |
| Plural-choice options | `PLURAL_CHOICES` in `tools/build_full_patch.py` | The table of `[%d seconds/%d second/%d seconds]`-style options is Turkish. |
| Archive hashes | `SOURCE_SHA256` / `SOURCE_HASH` constants | Tied to one game build. After a game update, re-baseline (see below). |

## Things that cost days to find

- **Two fonts, two archives.** Body text asks the font library for `SWTOREuro`; window titles, column headers and tabs use `SWEuro`, embedded in eight interface movies in `swtor/retailclient/main_gfx_1.tor`. Patching one leaves boxes in the other.
- **Interface movies must be stored raw.** In `main_gfx_1.tor` every movie is stored uncompressed. Writing a patched one zstd-compressed makes the game hang at 90% on the loading screen.
- **The client capitalises labels itself, with a table that ends at Latin-1.** Letters beyond it stay lowercase. Writing such labels already capitalised avoids the problem.
- **Plural-choice variables hide untranslated words.** `<<1[%d seconds/%d second/%d seconds]>>` looks like a protected token; its options are text.
- **A game update can silently replace a patched archive.** Compare hashes before diagnosing anything, and never install over a file you have not identified.
- **Short measurement windows lie.** Translation speed measured over twenty minutes was off by a factor of two against a five-hour run, more than once.

## After a game update

Steam restores official files for anything the update touches. Verify the game files, compare each archive's hash with your saved original, refresh the backup and the hash constant for any that changed, and rebuild. The tools refuse to install over an archive they do not recognise, which is what tells you this has happened.

## Legal and risk

This project is not affiliated with or endorsed by Electronic Arts, Broadsword, BioWare, Lucasfilm or Disney. *Star Wars: The Old Republic* and its content belong to their owners.

Modifying game client files may be against the game's terms of service. Use it at your own risk; nobody here can tell you how the publisher will treat a modified client. The patch changes text and font data only, and every installer step keeps a backup of the original files.

Do not redistribute the game's archives, fonts or extracted text.

## License

MIT, for the code and documentation in this repository. See `LICENSE`.

---

## Türkçe

Bu depo, *Star Wars: The Old Republic* için tam bir Türkçe yama yapılırken yazılan araçları içerir (734 bin satırın 732 bini çevrildi ve oyunda doğrulandı). Amaç, başkalarının aynı işi kendi dilleri için yapabilmesidir.

**İçinde ne var:** çeviri hattının tamamı (`tools/`, 83 Python dosyası, 465 test), kurulum programının kaynağı (`installer/`), veritabanı şeması, çeviri politikası ve örnek olarak Türkçe sözlük (`context/`), tasarım notları ve bütün geliştirme günlüğü (`docs/`).

**İçinde ne yok:** oyun dosyası, font, çıkarılmış metin, hazır çeviri, kurulum programının derlenmiş hâli, API anahtarı. Bunların hepsini kendi oyun kopyanızdan siz üretirsiniz.

**Nasıl çalışır:** oyunun metinleri bir veritabanına dizinlenir; her satır için bağlamıyla birlikte bir paket üretilir; paketler bir dil modeline gönderilir; gelen her çeviri oyun kodlarını bozmadığı doğrulandıktan sonra kabul edilir; çeviriler oyunun arşivine, mevcut imzası geçerli kalacak şekilde yazılır; eksik harfler iki ayrı fonta eklenir; son olarak yalnızca farkı taşıyan bir kurulum programı derlenir.

**Kurulum:** depoyu oyun klasörünün içine `TurkceYama` adıyla klonlayın, `pip install -r requirements.txt` çalıştırın. Komutlar yukarıdaki İngilizce bölümde.

**Başka bir dile uyarlamak:** yukarıdaki tabloda Türkçeye özgü parçalar tek tek sayılmıştır. Diliniz Latin-1'e sığıyorsa font işine hiç gerek yoktur.

**Uyarı:** oyun dosyalarını değiştirmek oyunun kullanım koşullarına aykırı olabilir; sorumluluk kullanana aittir. Oyunun arşivlerini, fontlarını ve metinlerini yeniden dağıtmayın.

Günlük (`docs/GELISTIRME_GUNLUGU.md`) uzundur ama her kararın gerekçesi oradadır; başınız bir yerde sıkışırsa önce orada arayın.
