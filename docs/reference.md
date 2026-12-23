# Reference

Config, manifest and staleness model, commands, leases, verification, catalogs, exit codes and the review stage. Moved from the README unchanged. Back to the [README](../README.md).

## Files and naming

- Config: `~/.config/transforge/config.toml`
- State: `~/.local/state/transforge/` — `<site>-manifest.json`, `backups/<site>/<stamp>/`, and the small files described below (`<site>-behind.json`, `-failures.json`, `-inflight.json`, `-prose.json`)
- `TRANSFORGE_CONFIG` and `TRANSFORGE_STATE_DIR` point a run at another config file and state folder

Sibling naming: `content/projects/foo.md` → `content/projects/foo.ja.md`.

A source page whose frontmatter sets `en_only: true` or `translate: false` is
skipped by discovery: no sibling is made and the page never shows up in
`status`, `plan` or `run`. Use it for pages whose prose lives in a template
rather than in the markdown body.

## Config reference

A minimal config:

```toml
[defaults]
endpoint = "http://localhost:1234"
model = "publisher/repo/file-stem"

[sites.example]
root = "~/sites/example"
content_dirs = ["content/projects", "content/pages"]
languages = ["ja", "de"]
lang_names = { ja = "Japanese", de = "German" }
link_dirs = ["projects"]
no_translate = ["TransForge"]
translate_fields = ["title", "excerpt"]
```

`[defaults]` applies to every site; any key may be repeated inside
`[sites.<name>]` to override it for that site only.

| Key | Default | Meaning |
|---|---|---|
| `endpoint` | `http://localhost:1234` | Base URL of your StudioForge/llama.cpp server, e.g. `http://localhost:1234` |
| `backend` | `"studioforge"` | `"studioforge"` (leases, warmup/load, priority) or `"openai"`: any OpenAI-compatible cloud API, or a local server without StudioForge's routes (llama.cpp's own server, for example) (e.g. MiniMax, `endpoint = "https://api.minimax.io"`, key via `api_key_env`). The `openai` backend has no lease/bench gate, no model load or `/api/status`, sends no `priority`/`chat_template_kwargs` (only the `extra_params` you list), uses an integer `concurrency` (`"auto"` = 4), and ignores `fallback_model` (set `openai_fallback_model` for a cloud one). HTTP 402 stops the run (exit 8). |
| `model` | `unsloth/Qwen3.8-27B-GGUF/Qwen3.8-27B-Q5_K_S` | Full StudioForge model id (`publisher/repo/file-stem`) |
| `concurrency` | `"auto"` | `"auto"` = follow the server's parallel slots; an integer caps it (still clamped to the live slot count) |
| `ctx_per_slot` | `16384` | Context per slot requested at warmup |
| `devices` | unset | GPU indexes to pin every model load to, e.g. `[2]` (a single 24 GB card). Unset or `[]` = the rig's planner chooses, as before. See "Pinning to one GPU" below. `studioforge` backend only |
| `temperature` | `0.3` | Sampling temperature |
| `api_timeout` | `300` | Seconds per `/v1/chat/completions` call |
| `priority` | `3` | How urgent the work is for StudioForge, sent with the lease, the load and every model call: `1` a person is using it now, `2` automated work somebody waits for, `3` background, never displaces chat models. `--priority` on `run`, `repair` and `single` overrides it for one command |
| `disable_thinking` | `true` | Sends `chat_template_kwargs.enable_thinking = false` |
| `prompt_template` | `"instruct"` | `"instruct"` for general instruct models, `"hunyuan-mt"` for pure-MT models (Hy-MT2 etc.) |
| `max_tokens_fm` | `8192` | Token budget for a frontmatter call |
| `max_tokens_fm_retry` | `24000` | Budget on the frontmatter retry |
| `max_tokens_body` | `12288` | Token budget for a body chunk |
| `max_tokens_body_retry` | `24000` | Budget on a body-chunk retry |
| `max_chunk_chars` | `12000` | Chunk size ceiling before a body is split further |
| `extra_params` | `{}` | Merged verbatim into the completion payload |
| `env_files` | `[]` | Files with `NAME=value` lines, read for a key the environment does not have (see "Keys") |
| `api_key` / `api_key_env` | `""` | The server key, or the name of the environment variable holding it (see "Warmup, concurrency, leases"); prefer the variable |
| `retry_on_verify_fail` | `2` | Same-model retries of a translation that fails verification, before the fallback model |
| `fallback_model` | `""` | Model tried once after those retries (`""` = none); `studioforge` backend only |
| `fallback_prompt_template` | `"instruct"` | Prompt template for `fallback_model` |
| `openai_fallback_model` | `""` | The fallback for `backend = "openai"` |
| `away` | unset | The `[defaults.away]` table of the opt-in fallback; see [The away fallback](#the-away-fallback) |

Site keys (only meaningful per-site):

| Key | Meaning |
|---|---|
| `root` | Site tree root (`~` expanded) |
| `content_dirs` | Directories scanned for sources, relative to `root`. Not recursive |
| `pages_dir` | Where standalone pages live; used when resolving bare `/dir/` links (default `content/pages`) |
| `built_root` | Where the site's built pages are (default `root`); decides frontmatter link prefixes (see "Structural verification") |
| `catalogs` / `catalog_index` | String catalogs, inline or in a site-owned TOML file (see "String catalogs") |
| `languages` | Target language codes; each source gets one sibling per code |
| `lang_names` | Code → language name used in the prompt (`ja = "Japanese"`). Optional for the built-in table (ja zh es pt ar fr de it ko ru nl uk id vi tr); a listed language in neither is a config error |
| `link_dirs` | URL path segments treated as internal links (`projects`, `about`, …) |
| `site_description` | One-paragraph context and tone note injected into prompts |
| `no_translate` | Brand/technical terms kept verbatim |
| `glossary` | Path (relative to `root`) of a glossary file: terms kept verbatim and fixed translations per language; see [Glossary](#glossary) |
| `translate_fields` | Frontmatter keys to translate; all others are copied through |
| `list_fields` | Subset of `translate_fields` that are arrays; item count must be preserved |
| `style` | Per-language convention notes (`ja = "Use polite です/ます調 form."`) |
| `follow_english` | `false` (default) keeps hand-edited siblings and hand-locked catalog strings as they are when their English changes; `true` makes them follow the English part by part (see "English leads"). Not part of `cfg_hash` |

## Manifest and staleness model

Paths relative to the site root use `/` on every OS: in manifest keys, catalog entries, `--files` matching and printed lines. A manifest moves between Windows, Linux and the container unchanged, and `--files` accepts either separator. Older spellings (the mixed `/` and `\` keys a Windows run wrote before 0.2.0, backslash keys, `./content/...`) are re-keyed with their history when the manifest is read, so `STALE` pages stay `STALE`. Do not run `accept --all` to "rebuild" an old manifest: it records every existing sibling as current, stale ones included.

The manifest keys `<rel_source>|<lang>` → `{src_sha, out_sha, cfg, model, out,
translated_at, duration_s}`. `cfg` is `cfg_hash()`: a hash of everything that
changes output — model, prompt template, `no_translate`, `style`,
`site_description`, `translate_fields`, `temperature`. It deliberately ignores
transport settings such as `concurrency`, `endpoint` and token budgets.

State is derived per (source, language), checked in this order:

| State | Trigger | Translated by `run`? |
|---|---|---|
| `MISSING` | Sibling file does not exist | yes |
| `UNTRACKED` | Sibling exists but has no manifest entry | only with `--force` |
| `EDITED` | Sibling's current sha ≠ manifest `out_sha` — a human changed it | only with `--force` **and** explicit `--files` |
| `EDITED+STALE` | Both of the above: a hand edit, and the source moved past it | only with `--force` **and** explicit `--files`, and the run prints `WARN ... replacing a HAND-EDITED sibling` |
| `STALE` | Sibling matches the manifest, but the source sha changed | yes |
| `DRIFT` | Source and sibling both match, but `cfg` ≠ current `cfg_hash()` (model or prompt inputs changed) | informational only; `--force` + `--files` |
| `CURRENT` | Everything matches | no |

`EDITED+STALE` is its own state, not `EDITED`: a hand edit that is also out of
date is *not* current, so `status` counts it as pending work (exit 1) and the
nightly `report` line says `N hand-edited+stale (protected)` instead of
`All translations current`. It is never translated automatically — a plain
`run` names the pair and the remedy rather than touching it; `--force --files`
re-translates it and says out loud that the hand edit is being replaced (the
old file is backed up first).

`EDITED` and `EDITED+STALE` are both checked before `STALE`, so a hand-edited
sibling stays protected even when its source also changed.

Markdown inline code spans (`` `like this` ``) are protected structure, like
`<code>`: they are masked out of the model's reach and pasted back verbatim,
and a source span that does not survive is a structure delta (chunk retry /
document rejection) rather than silent damage.

`accept` records existing siblings as current without translating them — the way
to adopt a tree that was translated by something else, or to bless a hand edit.
A copy that a person edited, or that is recorded as made by hand, stays
protected after `accept`: it follows the current English but still reads
`EDITED`, and `EDITED+STALE` once the English moves again. `accept --release`
hands it back to the tool, so the next run may replace it. An `UNTRACKED` copy
that `accept` adopts is recorded as an ordinary translation.

### English leads: only what changed is re-translated

Each manifest entry also records which English text every part of the sibling
was made from: the hash of each `<h2>` section (`src_sections`), of each block
inside it (`src_blocks`: blank-line separated, never splitting an open `<pre>`,
fence, table, list, figure, `<svg>` or `<div>`) and of each translated
frontmatter field (`src_fields`). When the English changes:

- a section, block or field whose English text is unchanged keeps the
  sibling's text exactly as it is, hand corrections and hand-made markup
  included (only the `/<lang>/` prefix of internal links is decided afresh).
  Blocks are matched by content, so English that is reordered, inserted or
  deleted costs a model call only for text that is new;
- only the changed parts go to the model; a changed section with no kept
  block is translated whole, as before;
- a change that needs no model call at all (a date, a non-translated field)
  is written before the rig is even contacted, so a leased rig cannot delay it;
- only what the run translated is verified: a kept part is the sibling's own
  text and is not judged again;
- a sibling that changes on disk while the run is translating it (a person
  saving a correction) is left alone; the run says so and exits 6.

Frontmatter: the fields in `translate_fields` are translated (plain strings and
lists of strings). Text in any OTHER field is the copy's own: a page whose
template is driven by its frontmatter (headline, lede, lists of cards) is
translated by a person in the copy, and no run, `--force` included, puts the
English back over it. Dates, numbers, flags and addresses in such fields follow
the English. When the English text behind an own string changes, the copy keeps
its text, the run prints `ATTN … frontmatter text this tool does not translate`
with the field paths and exits 1, and the pair is not current until a person
has edited those strings in the copy (the next run sees the edit and clears the
flag). A key only the copy has is kept.

`STALE` pages do this by default (they carry no hand edit). An `EDITED+STALE`
page — a hand edit the English moved past — does it only with
`follow_english = true` in the site config, or `run --follow-english`: then the
hand-corrected parts whose English did not change are kept and only the changed
parts are re-translated (job state `FOLLOW(EDITED+STALE)`). A pair without a
usable baseline stays protected and is printed as `HELD`. `--force` still means
"from scratch" and never reuses anything. Under the same switch a hand-locked
catalog string whose English changed is re-translated; the hand text is kept
in its entry as `hand_prev`.

`transforge baseline` records baselines without translating anything (manifest
only): from the current English for every entry it still matches; with
`--from DIR...` from the OLD English, found by hash in a backup tree, for
entries whose English moved on; with `--untracked-from DIR` it gives each
UNTRACKED (hand-made) sibling a record tied to the English at `DIR/<same path>`,
marked `hand` so it stays protected (EDITED, then EDITED+STALE once the English
changes). The site root itself is accepted as `DIR` for siblings written after
their English last changed.

A wrong record is the worst outcome (a stale page that reads as current for
good), so a hand record is only written when the sibling also looks like a
translation of that English: same headings, links, images, tables and code
spans. Numbers of the English that the sibling lacks are listed as `check`
(fix them with `repair --hand`); records that rest on file dates for an English
page edited less than three days before the sibling was saved are listed as
`dated`: read those by eye.

`baseline --adopt-updated` does the same for a sibling the tool already has a
record for: if a person edited it after its English changed and it carries the
current English's headings, links, code spans and numbers, it is recorded as
following the current English (`adopted`). Without the switch the pair is
EDITED+STALE and `follow_english` re-translates every block whose English
changed, including blocks the person had already brought up to date. A change
of wording alone that the person missed cannot be detected: use the switch
when you know the hand update was complete.

### Numbers

Every number in the English prose (frontmatter fields included; code, URLs,
tag attributes and digits glued to a name such as `i18n` or `v0.1.0` excluded;
a bare single digit excluded) must reach the translation with the same value.
Values are compared, not digit strings, so a local way of writing a number is
not a loss: `1,915` = `1.915` = `1 915`; `21.7` = `21,7`; `0.60` = `0,6`;
Arabic-Indic and full-width digits; `128k` = `128,000` = `12万8千`; `49.8M` =
`49,8 Mio.` = `4980万`; `120B` = `1200億`; an ISO date whose month became a
word; `11pm` = `23`. A unit must not be converted: `96 °F` needs 96 in the
translation, and a page whose English says Fahrenheit must still say so.

A value written with a decimal part or a magnitude, or of 100 and more (years
aside), must be there as often as the English block has it: a table that drops
"$15.62" from one row is not saved by the same price in the next row. Smaller
whole numbers and years are needed once ("93/93 checks" = "all 93 checks").

What the run does about a translated block that lost a number:

1. one fresh request that names the exact numbers the block must carry;
2. if some are still missing, the block is translated by its parts
   (paragraphs, list items, table rows), each with its numbers named;
3. if a number is still missing, the block's previous text stays when there
   is one (otherwise the best attempt is written), the run prints
   `ATTN … numbers still missing`, exits 1, and the manifest entry carries
   `attention`.

A pair with `attention` is never counted as current (`status` and `report`
read it as stale and name it). Later runs re-translate only its flagged
blocks, three times for the same English; after that it is `HELD` for a
person. It clears by itself when the numbers are there (a later run, `repair`,
or a hand fix). `accept --files <page> --langs <lang>` is how a person says
"the page is right, the check is wrong".

`transforge repair` applies the same steps to pages translated earlier: it
finds every pair that follows the current English but lacks one of its
numbers, re-translates only the affected blocks or fields with the numbers
named, replaces a block only when the new text carries them all, and backs the
old file up. Hand-edited pages are listed and skipped unless `--hand` is
given. `repair --dry-run` lists the pairs, parts and numbers.

When the block is a list, a table or several paragraphs and its text cuts into
the same items as the English, `repair` re-translates only the items that lack
a number; the other items keep their text.

`transforge repair --links` is a different, model-free pass: it points the
internal links of every sibling at the page in the sibling's own language
where that page exists (the pass every translated page gets). Hand-made
siblings need it once: their links go to the English articles otherwise.

### Failures

A pair that fails verification is counted in `<site>-failures.json`; it is
queued after every fresh pair on the next run (so one page that fails every
night no longer spends the budget first) and `report` names it with the run
count and the reason. A success clears it.

Existing siblings and catalog language files are copied to
`~/.local/state/transforge/backups/<site>/<stamp>/` before being overwritten
(see [`restore`](#restore)).

Trouble that is not the page's fault is handled apart from verification:

| What happens | What the run does | Exit |
|---|---|---|
| The server gives no usable answer (unreachable, timed out, HTTP 429, 502, 503 or 504) after three tries of one request | Prints `WAIT` for the page and leaves its other languages for the next run. When three different pages got no answer with none answered in between, or nothing at all was answered, the run stops and nothing is counted against the pages; they go last in the next runs (for 20 hours), so a page the server cannot handle does not block the others. If other pages were answered (a refused translation is an answer too), those without an answer count as page failures | 4 (1 when counted as failures) |
| The disk is full or read-only | Stops with a message; files are written whole or not at all | 1 |
| A state file (manifest, failures, behind) is damaged | Uses the previous good copy, `<name>.prev`, and says so. With no good copy, a damaged manifest stops the command; the other two start empty | as usual |
| A folder in `content_dirs` that the manifest knows pages in is missing (a moved or half-built site) | `run` and `repair` change nothing | 2 |
| An English page is empty, not valid UTF-8, or its frontmatter is not closed | Left alone and printed as `HELD`, so a half-saved page cannot wipe its copies; `pending` names it (`english_unfinished`) | 6 |
| A copy is not valid UTF-8 (saved in another encoding) | Left alone and printed as `HELD`; save it as UTF-8 or translate it again with `--force --files` | 6 |
| The English page changes while the run is translating it, or a copy is edited | Nothing is written for that pair; the next run takes the new text | 6 |
| A catalog's English file has no text in it while its language file has some | That catalog is left alone and printed as `FAIL`, so hand-locked texts are not wiped | 1 |
| With `--stop-after`, a page already cut off three times before it finished | Tried once a day, and at once when its English changes; otherwise printed as `HELD`. Run it by hand with `--files` and no time limit | 6 |

A copy whose English page was deleted or renamed stays on the site; `pending`
names it (`orphan`) so that you can delete it or restore the English page. A
manifest entry is kept while its copy is still on disk.

## Commands

```
transforge status [--site X | --all] [-v]     summary, then per-language state table (offline: never contacts the rig)
transforge pending [--site X] [--json]        what waits, why, since when, what happens next
transforge keys [--site X] [--test] [--json]  each key by name and status (never its value)
transforge restore [--site X] [--files ..] [--langs ..] [--stamp S] [--list] [--dry-run]
                                              put back a copy that a run replaced
transforge hold ["REASON"] [--clear] [--site X]
                                              record why nothing is being translated
transforge plan   [--site X] [--langs ..] [--files ..] [--force] [--follow-english]
transforge run    [--site X] [--langs ..] [--files ..] [--force] [--dry-run]
                  [--workers N] [--no-warmup] [--limit N] [--follow-english]
                  [--stop-after SECONDS] [--retry-failed] [--priority 1|2|3]
transforge single FILE --lang L [--out PATH] [--site X] [--no-warmup]
                  [--priority 1|2|3]
transforge text   [TEXT] --to LANG [--from LANG] [--model ID] [--json]
                  [--site X] [--no-warmup]     plain text from TEXT or stdin
transforge accept [--site X] [--langs ..] [--files ..] [--all] [--release]
transforge baseline [--site X] [--from DIR ..] [--untracked-from DIR] [--adopt-updated] [--dry-run]
                                              record section baselines (manifest only)
transforge repair [--site X] [--langs ..] [--files ..] [--hand] [--links] [--dry-run]
                  [--workers N] [--no-warmup] [--limit N] [--stop-after SECONDS]
                  [--priority 1|2|3]
                                              re-translate only the parts that lost a number
transforge verify [--site X]                  re-run structural checks on outputs
transforge warmup [--site X]                  load the model on a sane plan
transforge models [--site X]                  rig models, with loaded plans (the command that checks the rig)
transforge report [--append FILE]             one-shot text report (cron-friendly)
transforge config [--site X]                  resolved config + cfg_hash
transforge init [--force]                     write a starter config.toml
transforge doctor [--site X]                  read-only checks: config, folders, rig, model, key
transforge review [--site X] [--langs ..] [--files ..] [--dry-run]
                  [--include-edited] [--limit N]
```

`--site` may be omitted when the config defines exactly one site.

Examples:

```bash
transforge status --all
transforge plan --site example --langs ja zh
transforge run --site example --langs ja --limit 3
transforge run --site example --dry-run
transforge run --site example --files content/projects/foo.md --langs ja --force
transforge single ~/notes/page.md --lang de --out /tmp/page.de.md
echo "Thanks for reading." | transforge text --to ja
transforge accept --site example --all
transforge verify --site example
transforge report --append ~/reports/translations.md
transforge review --site example --dry-run
```

### `pending`

Answers, in plain words: is everything up to date, and if not, which pages (all
languages of one reason on one line), why each waits, how long it has waited,
what happens next (the next run retries it, or the exact command to run), and the
last run's result. Exit 0. Nothing is written.

`--json` carries the same: `up_to_date`, `behind_days_max`, `needs_person` (a
count), `counts` (`items`, `pages`, `pairs`, `languages`, `catalog_texts`,
`needs_person`, `incomplete`), `last_run` (with one site; `last_runs` per site), `holds` (per site, `reason` and `days`),
`fallbacks` (per site with an `away` table, `enabled` and `model`), and `items`,
each with `site`, `kind` (`page` or `catalog`), `page`, `langs`,
`all_languages`, `code`, `reason`, `details` (per language), `next`, `command`
(or null), `needs_person`, `held`, `strings`, `since` and `days`. `code` is one of
`new_page`, `english_changed`, `glossary_missing`, `number_retry`, `number_held`,
`field_by_hand`, `check_failed`, `check_failed_waits`, `hand_edited`,
`untracked`, `catalog_waiting`, `catalog_locked`, `catalog_failed`,
`catalog_unreadable`, `cut_off`, `in_progress`, `looks_incomplete`, `orphan`, `english_unfinished`,
`copy_unreadable`, `no_answer`.

The summary at the top also shows a recorded hold, a configured but switched-off
fallback, and, when no run has finished for two days or more while something
waits and no hold explains it, a line telling you to check the timer and the
model server. `orphan` items are listed but, like `looks_incomplete`, do not
count as waiting.

`looks_incomplete` names a copy that is current by its record but where the prose
checks find something missing; it does not count as waiting (`up_to_date`), and
`verify` prints it as `WARN` without a non-zero exit. New model output with the
same finding is still refused. `accept --files <page> --langs <lang>`
records that a flagged copy is right as it is, until its text changes. The findings are kept in
`<site>-prose.json` by the two texts' hashes (written by `run` and `report`), so
`pending` and `status` stay quick.

### `restore`

Puts back a copy that a run replaced.

```bash
transforge restore --list                                   # every backed-up file and its stamps
transforge restore --files content/projects/foo.md --langs ja --dry-run
transforge restore --files content/projects/foo.md --langs ja
transforge restore --files content/projects/foo.md --langs ja --stamp 20260101-120000
```

`--files` takes English paths (or a catalog's source file) and `--langs`
defaults to every language of the site. Without `--files`, or with `--list`,
nothing is changed. Without `--stamp` the newest backup made by a run is used
(backups made by `restore` itself are skipped; name one with `--stamp` to undo a
restore). The file that is replaced is backed up first, under a stamp ending in
`-restore`. Exit 1 if a named file has no such backup.

A restored page copy counts as hand-edited. The record of the English it was
made from is kept beside each backup (`<file>.entry.json`) and goes back with
it. So a copy made from older English is behind again (`EDITED+STALE`), and
`restore` says so: with `follow_english` the next run updates only the parts
whose English changed, without it runs leave the copy alone. To keep it exactly
as it is, use `accept --files <page> --langs <lang>`; to translate it again, use
`run --force` with the same options. A backup without a record (made by an older
version) counts as behind, for a person to decide. A restored catalog
file is not protected that way: a string whose English has changed since is
translated again unless it has `lock: true`.

### `hold`

A scheduler that skips its runs (the graphics card is busy, say) records why, so
that `pending` and `status` can tell a person:

```bash
transforge hold --site example "the graphics card is in use for a benchmark"
transforge hold --site example            # show the current hold
transforge hold --site example --clear
```

The hold ends with `--clear`, or when a `run` gets work done with the model or
finishes cleanly (exit 0). A dry run does not end it. It changes nothing about what
`run` does.

### How long a copy has been behind

`<site>-behind.json` in the state folder records when each pair, and each catalog
and language, was first seen behind. A further English edit does not reset it;
the entry goes when the copy matches again. `run` and `report` write it, never
`--dry-run`. Without the file (first run after an upgrade) the ages start from the
English files' modification times. `report` counts its "7+ days" from this
record, and `run` translates the oldest first. A pair that failed in the last 20
hours goes after all others, then takes its turn by age again. An attempt is
noted before a page's first model call, so a page whose run was killed (a timer's
hard limit) counts like a failed one and cannot block the rest; after three such
kills `pending` asks for a run by hand without a time limit. Catalog strings
come after the pages; when a run had to leave them, the next run does them first.

### A run that is killed

A copy is noted in `<site>-inflight.json` before it is written and recorded in the
manifest afterwards. If the process dies in between, the next command takes the
record over, but only when the file is exactly what was about to be written; a
file changed since is treated as a hand edit, as always. Catalog files need no
such note: each carries its own record and is replaced in one step.

### Keys

`keys` lists the translation key, the `away` fallback's key when that table names
one (marked `(off)` while it is disabled) and, when the review is on, the review key: the
variable name, where it was read from, `present` / `missing` (with `--test`:
`accepted` / `refused`), when it last worked, and where to set it. `--test` sends
one authenticated GET per key that changes nothing. A value is never printed.
Keys are looked up in the environment, then in the `env_files` listed in the
config (plain `NAME=value` lines; the files are read, never run), then in
`api_key`. A key the server refuses during `run` or `review` stops the command
with exit 2 and a line naming it; no page is counted as failed for it. A 403
stops the command only if a harmless read is refused too; otherwise it fails that
one page. `run --retry-failed` also sends the catalog strings kept English once
more, next to whatever else is waiting; with `--files <catalog>` only that
catalog is done. Where a service's model list is public, `keys --test` cannot
prove a key and says so.

## Switching models

Edit `model` in `~/.config/transforge/config.toml` — under `[defaults]` to move
every site, or inside a `[sites.<name>]` block for one site. It must be the
**full StudioForge id** (`publisher/repo/file-stem`), e.g.

```toml
model = "mradermacher/Hy-MT2-30B-A3B-i1-GGUF/Hy-MT2-30B-A3B.i1-Q4_K_S"
prompt_template = "hunyuan-mt"   # pure-MT models take the short MT prompt
```

`transforge models` lists what the rig actually serves; an unknown id exits 5
with the nearest matches. Changing the model changes `cfg_hash()`, so previously
translated pages report `DRIFT` — they are **not** retranslated automatically.
Re-run them deliberately with `--force --files ...`, or leave them.

## Warmup, concurrency, leases

`warmup` (run automatically by `run`, `single` and `text` unless `--no-warmup`) does:

1. Check `/api/leases`. If a benchmark holds a lease (the server marks it
   `kind = "benchmark"` or `holder_family` `crucibleforge`; on an
   older server without those fields, a holder named `crucibleforge` or
   `crucibleforge-…`), it prints the holder and exits **6**
   without touching the rig — benchmark runs are never disturbed.
2. Confirm the model is in `/v1/models`; exit 5 if not.
3. Inspect the loaded plan. If the model is already resident with
   `parallel >= 2` (or `>= 1` when `concurrency` is an integer), keep it.
4. Otherwise unload a degenerate resident (a leftover JIT single-slot load —
   `load-recommended` would return that plan unchanged) and call
   `load-recommended` with `ctx_size = ctx_per_slot` and the configured `priority` (3), so the
   load queues behind chat models rather than evicting them. `503`/`507`
   responses carrying `retry_after_s` are honoured, up to 6 attempts; a hold for
   more urgent work is waited out instead (see [Holds](#holds)).
5. Wait for `state == "ready"` (up to 900 s).

Worker count is the model's live `parallel` slot count when
`concurrency = "auto"`, otherwise `min(concurrency, parallel)`. `--workers N`
overrides it. Smaller `ctx_per_slot` generally buys more slots.

Steps 1–4 send `Authorization: Bearer <key>` on every request. Set `TRANSFORGE_LLM_API_KEY`
(or `STUDIOFORGE_API_KEY`, or `api_key_env` / `api_key` under `[defaults]` in the config); `transforge config`
shows where the key came from and never prints it. The legacy `X-MCP-Pin` credential
(`STUDIOFORGE_MCP_PIN`, `TRANSFORGE_PIN_ENV_FILE`) was removed in 0.3.0 and is ignored. A 401/403 on the lease list now stops the run (exit code 2)
instead of reading as "no lease"; an unreachable StudioForge or a 404/5xx on the lease list behaves as before (silently); a 200 that is not a lease list prints one warning and proceeds without benchmark protection.

`--no-warmup` skips the model load and plan check (steps 2–5), not the lease check everywhere: `run` still reads
`/api/leases` once before the first job (exit **6** if a benchmark holds a lease), while `single` and `text` with
`--no-warmup` make no lease check at all.

### Holds

StudioForge answers `503` with `priority_hold`, `model_busy`, `benchmark_busy`
or `model_benchmarking` while something more urgent loads or runs. That is not a
failure: the same request is sent again when the server says so, until the
`--stop-after` time of the run is used up (without it: 10 minutes for one hold).
Then the page is deferred and the command exits **6**, printing
`rig leased by 'more urgent work'`; nothing is counted against the page. A page in
flight when the time is up gets at least one more minute. `preempted` and
`preempting` (the card was given to somebody else) defer at once.

### Pinning to one GPU (`devices`)

`devices = [2]` keeps TransForge on GPU 2 so the other cards stay free for
benchmarks. `devices = [2, 3]` lists placement options in order: GPU 2, or
GPU 3 when 2 is leased or cannot hold the model (never both, never forced);
cards that must be used together are written as one option,
`devices = [[0, 1], 2]`. A lease defers the run only when every option is
taken. Can be set under `[defaults]` or per site (`devices = []` on a site
turns it off). With it set:

- The load is `POST /api/models/{id}/load` with `devices = [2]` (exactly those
  cards, never another), `ctx_size = ctx_per_slot` and `parallel` stepping down
  from 8 (or from the integer `concurrency`) to 1 until the card accepts it
  (HTTP 507 = that many slots do not fit), so a 24 GB card gets fewer slots
  instead of a refusal. `concurrency = "auto"` then follows the live slot
  count. One line says what it got, e.g.
  `pinned to GPU [2]: 2 slot(s), ctx/slot=16384`. (`allowed_devices` is not
  used: it can only narrow a model's saved setting, which may exclude the card.)
  If the model is resident on other cards, TransForge unloads its own model and
  reloads it on the pinned card; it never touches another model.
- The lease gate looks at which cards a lease covers. A lease (benchmark or
  not) on other cards no longer defers the run; a lease on a pinned card held
  by someone else still does (exit **6**, holder named). A lease record that
  lists no cards counts as covering them.
- For the run TransForge leases the pinned cards itself under the holder
  `transforge-run` (never forced, 10-minute idle TTL renewed while it runs) and
  releases it on every exit: normal end, error, Ctrl-C, SIGTERM. A key that is
  not allowed to take leases (HTTP 403/404/405) runs pinned without one.
- `transforge status` and `transforge config` show the pinned cards.

With `devices` unset, any benchmark lease on the rig still defers the run.

## Structural verification

Every translated document is checked before it is written; a failure aborts that
file and leaves the old sibling in place. Checks: no `no_translate` term
injected that the source lacks; equal counts of h2/h3
headings, `<svg>`/`</svg>`, `<pre><code>`/`</code></pre>`, `<code>`, tables,
figures, `<img>`, `href="`, `src="`, `d="`, `<text>`; internal-link accounting;
target-script presence (CJK for ja/zh, Arabic for ar, Hangul for ko, Cyrillic
for ru/uk; a cheap echo guard for the Latin-script vi, id and tr); and an
output-size floor of `max(200, 0.35 × source)` characters. Also: equal counts
of block-level tags (`<p>`, `<li>`, `<td>` … — a chunk returned with every tag
stripped fails; inline emphasis is not counted) and of Markdown headings; link
and image targets unchanged (order is free, a mangled URL in model output is
put back from the English); the word "NSFW" only where the English has it; a
chunk that comes back in English is asked for once more (then accepted: a
prompt to copy may be meant to stay English); and a page that is still mostly
English fails, for Latin-script languages too.

Addresses: Markdown links (`[text](address)`) are handled like `href`: counted,
put back from the English when the model mangles one, and given the `/<lang>/`
prefix when the page exists in that language. A link inside FRONTMATTER text gets the
prefix only when the site builds that address for that language: the copy must
exist and, when the site has a built tree (`built_root`, default the site
root), the page must be in it at `/<lang>/<dir>/<slug>/` — a site may build an
article somewhere else than its file name suggests, and a frontmatter string
reaches the template as written. Nothing built for the address yet, or a copy
newer than the last build, and the copy decides. In the body the copy decides,
as always (a site generator post-processes body links). A copy that carries a link or
image address its English does not have (the prefix aside) fails, in a run and
in `verify`, whoever wrote it: a mangled URL and a placeholder nobody filled in
are both dead links.

Never sent to the model, always put back exactly: `<pre><code>` blocks, inline
code, fenced code, `<style>` and `<script>` blocks. A copy whose style or
script block differs from its English (whitespace aside) fails. An inline
`<svg>` is not sent as a piece either: the words of its `<text>` elements are
translated one label at a time and the drawing is put back whole. A section
too large for one request is cut between whole blocks, never inside a
`<figure>`, `<pre>`, table, list or fence.

A `no_translate` name counts as injected only when the English page does not
carry it in any spelling ("acmetools" for "Acme Tools").

One writing command per site at a time (`run`, `repair`, `baseline`, `accept`,
`review`): a second one stands down with exit 6. The lock is an advisory
`flock`, so it applies on Linux, macOS and in the container; on native Windows
there is no lock.

### `verify`

`verify` re-runs the checks on the copies on disk and prints:

| Line | Meaning |
|---|---|
| `BAD <lang> <page>: ...` | A copy that follows the current English fails a check. Makes the exit code 1 |
| `WARN <lang> <page>: ...` | Worth a look: more paragraph or code tags than the English, an internal link that could point at the page in the reader's language, or prose that looks incomplete. Does not change the exit code |
| `BEHIND <page>: <langs>` | The copy was made from older English and waits for a run. It is not compared with the new English, except for what no copy may carry (scripts, forms and other active content the English lacks) and for a copy that is nearly empty: those are `BAD` |
| `fix: transforge ...` | The command that would translate the `BAD` copies again, or (`repair --links`, no model) fix the links. Read the page first: `--force` replaces hand edits |

`run --stop-after SECONDS` (also `repair`) is for timer slots: no new page is
started after that many seconds, pages in flight finish, the GPU lease is
released and the run exits 6; the next slot carries on where it stopped.

Internal links are rewritten deterministically **after** the model runs, never
by it: `/projects/foo/` becomes `/ja/projects/foo/` only when
`content/projects/foo.ja.md` (or `<pages_dir>/foo.ja.md`) exists on disk.

The prose between the tags is judged too: a paragraph or list item left in
English (quoted text, `<em>`/`<q>`, Markdown quotes and image prompts are
exempt), an emptied one, one cut to under a seventh of its English, a stretch the
model repeats (four times or more in one block, or more identical neighbouring
blocks than the English has), and model commentary such as "Here is the
translation:". Catalog strings are checked for the last two. Swapped link targets
between two links are not reported: a translation may reorder links.

## String catalogs (YAML / JSON)

Pages are not the only thing a site translates: a web app's button labels, a
data file's column names or a tooltip text live in YAML or JSON. A site can list
such files as **string catalogs**; `run`, `plan`, `status` and `report` treat
them like pages.

```toml
[sites.mysite]
# a TOML file under the site root with [[catalog]] entries (the site owns the list) ...
catalog_index = "content/i18n/catalogs.toml"
# ... and/or inline entries:
[[sites.mysite.catalogs]]
source  = "content/i18n/ui.en.yaml"          # the English file (.yaml, .yml or .json)
out     = "content/i18n/ui.{lang}.yaml"      # one file per language
select  = ["/*/text"]                        # JSON Pointers; "*" = any one key or list index
skip_if = { class = "legal" }                # never translate a string whose parent has class: legal
```

Only the strings the `select` pointers reach are ever sent to the model, one
string per request. The out file is YAML:

```yaml
strings:
  /ui.save/text: {src: 3f1c9a0b7d2e4c55, text: "保存"}
  /ui.legal/text: {src: 9a0e..., text: "...", lock: true}
```

- `src` is `sha256(english)[:16]`. A string whose `src` matches is never sent
  again; a changed English string is re-translated alone; a removed one is
  dropped. The file is rewritten after every string, so a cut-off run keeps its
  progress.
- `lock: true` protects a hand fix; `status` reports it when its English moves.
- `status` / `plan` print `MISSING(n)` / `STALE(n)` / `CURRENT` per catalog and
  language in the usual `STATE lang source -> out` shape, so the nightly queue
  picks catalogs up; `run --files <catalog source>` translates just that one.
- `{placeholders}` reach the model as numbered stand-ins (`{0}`, `{1}`) and get
  their names back afterwards, so a model cannot translate a placeholder name.
- Each string is verified: `{placeholders}`, link targets and URLs, HTML tag
  names and digit runs must survive (Arabic-Indic and full-width digits count),
  no new lines, a sane length, and the target script for ja/zh/ar/ko/ru/uk (the
  echo guard for vi/id/tr) when the English has at least three words. A failing string is retried at a lower
  temperature; one that still fails gets an entry with `failed: <reason>` and
  no `text` (the site shows English for it), the run exits 1, and that string
  is not sent again until its English changes, the model changes (one more
  try) or `run --force --files <source>` retries it (`status` counts it as "English kept").
- A catalog entry that is malformed or points outside the site root is skipped
  with a warning; it never stops the page run.

The site decides what a missing or stale string looks like; the intended
contract is "use the translation only while its `src` equals the hash of the
current English text, else show the English".

## The away fallback

A second path for the days your server cannot be used. It is off unless you
switch it on, and it sends the English text of waiting pages to the service you
name, so only enable it for content you may send there.

```toml
[sites.example.away]                   # or [defaults.away] for every site
enabled = true
endpoint = "https://api.example.com"   # OpenAI-compatible root
model = "your-model"
api_key_env = "YOUR_API_KEY"           # the variable NAME
after_hours = 48
max_chars = 200000
usd_per_million_tokens = 0.5           # optional, for the printed estimate
```

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Nothing is sent while this is false. Must be `true` or `false` without quotes; anything else is a config error |
| `endpoint`, `model`, `api_key_env` | none | All three are required. The key is read from the environment or `env_files`; the rig's own key is never sent |
| `after_hours` | `48` | The fallback starts only when something this run would translate has been waiting this long; copies that wait for a person do not count |
| `max_chars` | `200000` | Cap per run, counted as characters of the English files sent, oldest first; a page that does not fit is left. Catalog texts go all together or not at all |
| `usd_per_million_tokens` | unset | Used to print an estimated cost (about four characters to a token, counted in and out). It is an estimate, not a bill |
| `prompt_template` | `"instruct"` | As above |
| `temperature` | `0.3` | As above |
| `concurrency` | `4` | Requests at once |
| `extra_params` | `{}` | Merged into the payload |

A site's `away` table replaces the whole `[defaults.away]` table; the two are not
merged.

It applies to `run` and `repair`, and only when the run cannot begin: the server
is unreachable or answers with a 5xx error, or the GPU is leased. A server that
stops answering part way through does not switch over. The run prints an `AWAY`
line with what it is about to send and the estimated cost. Copies are checked
like any other, and the manifest records the fallback model's name. When the
table is present but disabled, or nothing has waited long enough, the run says
so and exits as it would have without it. HTTP 402 from the service exits 8.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success / nothing to do |
| 1 | Translation or verification failures, or a page written with a number of its English still missing (`attention`, not marked current); a full or read-only disk; also `status` when work is pending; also any HTTP refusal other than 401/403 (a 5xx when a run starts exits 4) |
| 2 | Usage or config error, including a missing content folder; also StudioForge answered 401/403 (missing or wrong API key) on any request, including the lease list |
| 4 | Rig unreachable, answering with a 5xx error when the run starts, or no longer answering during it |
| 5 | Configured model not present on the rig |
| 6 | Deferred, nothing is wrong: the GPU is leased (every placement option, when `devices` lists several), another transforge command is working on the same site, an English page or a sibling changed during the run, or pages are `HELD` because of an unfinished English page, an unreadable copy or a page cut off again and again (whatever else the run wrote). Run again later |
| 7 | `review`: the configured API-key environment variable is not set |
| 8 | `backend = "openai"`: the cloud plan's usage window is exhausted (HTTP 402); stopped without retrying |

## Optional review stage

Translation runs on the configured backend (the local server unless you set
`backend = "openai"`). `transforge review` is a separate, **opt-in**
second pass that sends only the high-visibility part of each translated page —
the summary frontmatter fields and the body intro through the first `tl;dr`
callout — to an OpenAI-compatible API for correction. Everything below the fold
stays untouched local-model output.

It is off unless you enable it, and no endpoint, model or key is baked into the
code: all three come from your config and environment. (If `api_key_env` is
unset it names `DEEPSEEK_API_KEY`; point it at whichever variable holds your
key.)

```toml
[review]
enabled = true
base_url = "https://api.example.com"   # OpenAI-compatible root
model = "your-reviewer-model"
api_key_env = "YOUR_API_KEY"           # the variable NAME; the value is never logged
sections = ["title", "excerpt", "description", "plain",
            "you_setup", "llm_does", "llm_prompt", "intro_through_tldr"]
max_tokens = 16384
temperature = 0.2
reasoning_effort = "none"   # sent only when non-empty
timeout_s = 120

[sites.example.review]                 # optional per-site override
enabled = false
```

Guarantees, in the same spirit as the rest of the tool:

- **Nothing leaves the machine unless you turn it on.** Sending anything to a
  third party is your decision to make per site, and it should only ever be
  content you already publish.
- **Fail-closed.** A reply that will not parse, drops a key, changes a list's
  length, injects a glossary term or breaks the structural checks is discarded:
  the original text is kept, a `WARN` is printed and the exit code is 1.
- **Surgical.** Only the reviewed sections are rewritten. Untouched frontmatter
  fields and the whole body past the callout stay byte-for-byte identical, and
  a document that will not survive a no-op splice unchanged is refused.
- **Hand edits win.** An `EDITED` sibling is skipped. `--include-edited` reviews
  one only when the newest backup proves the hand-edit lies outside every
  reviewed section; otherwise it refuses and says which section overlapped.
- **Idempotent.** The manifest records a hash of the reviewed sections plus the
  reviewer model, so a second run sends nothing. Applying a review also updates
  the sibling hash, so reviewed output is not later mistaken for a hand edit.

On a *reasoning* model, remember that `max_tokens` covers the hidden reasoning:
a model that thinks past the budget answers with an empty string. The client
detects that and retries once with reasoning off and double the ceiling, but
setting `reasoning_effort = "none"` up front is faster and cheaper.

Start with `--dry-run`, which lists exactly what would be sent and makes no API
calls at all.

## Glossary

`glossary = "glossary.toml"` in a site's config names a TOML file that lives with
the site (a relative path is read from `root`):

```toml
keep = ["AcmeBench", "Acme+", "VRAM", "Q8_0", "llama.cpp"]   # never translated

[translate."cut-off answer"]                                  # one fixed form per language
de = "abgebrochene Antwort"
ja = "途中で切れた回答"
```

- **Protect.** Before a text goes to the model every occurrence of a term is
  swapped for a placeholder (the term stays visible inside it as a hint); after
  the call the fixed form is pasted back, whatever the model did to the hint.
  Pages (body and frontmatter fields) and catalog strings are covered. A
  `translate` term with no form for a language is left to the model.
- **Verify.** A term the output carries less often than the English does fails
  verification for that page or string, like any other failed check: a string
  keeps its English, a page keeps its old copy. Only translated text is checked
  (body and `translate_fields`). Matching is exact (case sensitive) and by whole
  word on the English side, so list a plural or a capitalised variant as its own
  term; an ending after a fixed form in the output ("Antwort" + "en") is not a
  loss. Terms inside code, HTML comments, tags and addresses are not prose and
  are neither protected nor checked. A glossary in which two terms have the same
  fixed form for a language, like any bad glossary file, is ignored for that site with one warning line in `run` and `status`. A page or string that failed this check
  is not tried again until its English or the glossary changes (`--force --files`
  retries a page).
- **Changes.** Nothing is recorded per page: a page, section, field or string is
  stale for the glossary only when its existing copy lacks a term of its English
  (or the fixed form). A copy that already carries every term is left alone, hand
  edits included, and a locked catalog string is never replaced. Adding or
  re-wording a term therefore re-translates only what really lacks it. The
  glossary is not part of `cfg_hash`.
- `no_translate` still works; use the glossary where the output must be enforced.

## HTML comments

A comment (`<!-- ... -->`) in a source page or catalog string is never sent to the
model and is copied to the translation byte for byte. A heading or blank line
inside a comment does not cut the page into sections.
