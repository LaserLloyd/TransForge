# TransForge

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/readme/cli-status-plan.png" alt="transforge status, plan and config for a small example site: one sibling current, one stale, the rest missing, with the counts of siblings that match and are behind the English"><br><sub><code>status</code> and <code>plan</code> show which language siblings are current, stale or missing, decided by content hash rather than file times.</sub></td>
    <td width="50%"><img src="docs/screenshots/readme/cli-help.png" alt="transforge --help listing status, plan, run, repair, single, text, accept, verify, baseline, warmup, models, report, config, init, doctor and review, with auth, exit codes and backends"><br><sub>The full command set, config locations, auth and exit codes in <code>transforge --help</code>.</sub></td>
  </tr>
</table>

<sub>Terminal renderings of a real run against a three-page example site; no model server was contacted.</sub>

Config-driven website translator that runs on your own local LLM server — no per-word cost (an OpenAI-compatible cloud API is an opt-in backend). Content-hash manifests translate only what changed, structural verification catches broken output, writes are atomic, and hand-edited translations are never overwritten.

It talks to a StudioForge/llama.cpp server (e.g. `http://localhost:1234`),
discovers English source pages in a site tree, decides which language siblings
are missing or stale using a **content-hash manifest** (never mtimes),
translates only those, verifies the output structurally, and writes siblings
atomically. A hand-edited sibling is never overwritten without `--force`.

The program is two files: `transforge.py` (the CLI) and `review.py` (the optional review
stage, loaded from the same directory). Requires Python 3.11+ (`tomllib`) and
PyYAML.

## Install

Pick your platform; in each, method 1 is the simplest. TransForge is a one-shot command-line tool, so there is no service to start. It only calls
your LLM server (the StudioForge gateway `/v1`, for example `http://localhost:1234`).

| Port | What |
|---|---|
| none | TransForge opens no port of its own. It only makes outbound calls to the LLM server (default `endpoint = "http://localhost:1234"`, the StudioForge **gateway**, which serves `/v1`; the panel on :8080 does not). |

From a container, reach the host's server at `host.docker.internal`; it must listen on an address the container can reach.

Needs Python 3.11 or newer; `uv` fetches one
for you, so you rarely have to check. If the gateway requires a key, set `TRANSFORGE_LLM_API_KEY` (shown below). Never `pip install .` with the
system Python on Debian/Ubuntu: it is refused (PEP 668), so every method below uses `uv`, `pipx` or a venv.

After installing, write a config once (see "First run" below), then `transforge status --all` (offline: it reads
your site tree and manifests and never contacts the rig; exit 1 means work is pending) and `transforge models`
(asks the LLM server: confirms it is reachable and lists its models; exit 4 means unreachable).
`transforge --version` prints the installed version.

### Windows

Run the blocks in PowerShell. After a `winget install`, close and reopen PowerShell.

#### 1. `uv tool install` (simplest)

Choose this to get a `transforge` command on `PATH` with no clone and no venv to manage.

```powershell
winget install --id Git.Git -e --source winget
winget install --id astral-sh.uv -e --source winget
# close and reopen PowerShell, then:
uv tool install --python 3.13 git+https://github.com/LaserLloyd/TransForge   # scrub-ok: public repo URL
uv tool update-shell        # puts uv's tool folder on PATH; close and reopen PowerShell if it says so
transforge --help
```

| Pros | Cons |
|---|---|
| One command; `transforge` is on `PATH` in every folder | Needs git for the first fetch, and uv |
| uv fetches Python 3.13 itself and keeps the tool in its own venv | To edit the code, use method 2 |
| Upgrade and remove with one command each | `PATH` takes one `update-shell` plus a new window |

#### 2. venv from a clone

Choose this to edit the code or when you prefer plain `pip`.

```powershell
winget install --id Git.Git -e --source winget
winget install --id Python.Python.3.12 -e --source winget
# close and reopen PowerShell, then:
git clone https://github.com/LaserLloyd/TransForge.git   # scrub-ok: public repo URL
cd TransForge
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\transforge.exe --help
```

Run it as `.\.venv\Scripts\transforge.exe ...` from the clone, or add `...\TransForge\.venv\Scripts` to `PATH`. Use `pip install -e .` to edit in place.

| Pros | Cons |
|---|---|
| Plain tools: Python, pip, git | The command is not on `PATH` until you add it |
| Editable with `pip install -e .` | Most steps; you manage Python and updates |

#### 3. Docker Desktop

Choose this when you do not want Python on the machine. The config lives in a folder you edit, the manifests on a Docker volume.

```powershell
winget install --id Git.Git -e --source winget
winget install --id Docker.DockerDesktop -e --source winget
# start Docker Desktop once and wait until it says the engine is running, then:
git clone https://github.com/LaserLloyd/TransForge.git   # scrub-ok: public repo URL
cd TransForge
New-Item -ItemType Directory -Force deploy\compose\config, deploy\compose\sites | Out-Null
Copy-Item -Recurse C:\path\to\your\site deploy\compose\sites\example     # or set SITES_PATH in deploy\compose\.env
Copy-Item deploy\compose\.env.example deploy\compose\.env
# optional: edit deploy\compose\.env (LLM_BASE_URL, TRANSFORGE_LLM_API_KEY); the default is http://host.docker.internal:1234/v1
docker compose -f deploy/compose/compose.yml run --rm app status --all
```

The first run writes `deploy\compose\config\config.toml`; edit it (see "First run"), then run `... run --rm app models`.

| Pros | Cons |
|---|---|
| No Python; read-only, non-root image | Docker Desktop is a large install |
| Manifests on a named volume that survives upgrades | Site roots in `config.toml` are container paths (`/sites/example`) |
| Optional `schedule` profile re-runs a command on an interval | The LLM server on the host must accept connections from the container, not only on the host's `127.0.0.1` |

### Linux

Blocks assume Ubuntu or Debian (apt). A bare Ubuntu image has no `git` or `curl`, so the first line installs them.

#### 1. `uv tool install` (simplest)

Choose this to get a `transforge` command on `PATH` with no clone and no venv to manage.

```bash
sudo apt-get update && sudo apt-get install -y git curl ca-certificates
curl -LsSf https://astral.sh/uv/install.sh | sh
source $HOME/.local/bin/env
uv tool install --python 3.13 git+https://github.com/LaserLloyd/TransForge   # scrub-ok: public repo URL
transforge --help
```

| Pros | Cons |
|---|---|
| One command after uv; no PEP 668 error; `transforge` is on `PATH` | Needs git and uv |
| uv fetches Python 3.13 itself, so an old system Python does not matter | To edit the code, use method 3 |
| Upgrade and remove with one command each | New shells need `$HOME/.local/bin` on `PATH` (the uv installer adds it to your profile) |

#### 2. `pipx`

Choose this if you already use pipx and your system Python is 3.11 or newer (Ubuntu 24.04 and Debian 12 are; Ubuntu 22.04 ships 3.10, so use method 1).

```bash
sudo apt-get update && sudo apt-get install -y git pipx
pipx ensurepath
export PATH="$HOME/.local/bin:$PATH"
pipx install git+https://github.com/LaserLloyd/TransForge   # scrub-ok: public repo URL
transforge --help
```

| Pros | Cons |
|---|---|
| Isolated venv, command on `PATH`, no PEP 668 error | Uses your system Python, which must be 3.11 or newer |
| Plain apt packages | `pipx ensurepath` needs a new shell to take effect |

#### 3. venv from a clone

Choose this to edit the code.

```bash
sudo apt-get update && sudo apt-get install -y git python3-venv
git clone https://github.com/LaserLloyd/TransForge.git && cd TransForge   # scrub-ok: public repo URL
python3 -m venv ~/.local/share/transforge-venv
~/.local/share/transforge-venv/bin/pip install .
mkdir -p ~/.local/bin && ln -sf ~/.local/share/transforge-venv/bin/transforge ~/.local/bin/transforge
export PATH="$HOME/.local/bin:$PATH"
transforge --help
```

| Pros | Cons |
|---|---|
| Plain tools: Python, pip, git; `pip install -e .` to edit in place | Most steps; you manage Python and updates |
| The clone is the source of truth for your changes | System Python must be 3.11 or newer |

#### 4. Docker Compose

Choose this when you do not want Python on the machine. The config lives in a folder you edit, the manifests on a Docker volume.

```bash
sudo apt-get update && sudo apt-get install -y git docker.io docker-compose-v2
sudo usermod -aG docker $USER      # log out and in once, or prefix the docker lines below with sudo
git clone https://github.com/LaserLloyd/TransForge.git && cd TransForge   # scrub-ok: public repo URL
mkdir -p deploy/compose/config deploy/compose/sites
cp -r /path/to/your/site deploy/compose/sites/example      # or set SITES_PATH in deploy/compose/.env
sudo chown -R 1000:1000 deploy/compose/config deploy/compose/sites     # the image runs as UID 1000
cp deploy/compose/.env.example deploy/compose/.env
# optional: edit deploy/compose/.env (LLM_BASE_URL, TRANSFORGE_LLM_API_KEY); the default is http://host.docker.internal:1234/v1
docker compose -f deploy/compose/compose.yml run --rm app status --all
```

The first run writes `deploy/compose/config/config.toml`; edit it (see "First run"), then run `... run --rm app models`. Translations are written next to your
sources in `deploy/compose/sites/`, so copy them back or point `SITES_PATH` at your real site tree (it must be writable by UID 1000, or use `compose.puid.yml`).

| Pros | Cons |
|---|---|
| No Python; read-only, non-root image | Needs a Docker engine; config and site paths need the UID 1000 step |
| Manifests on a named volume that survives upgrades | Site roots in `config.toml` are container paths (`/sites/example`) |
| Optional `schedule` profile re-runs a command on an interval | The LLM server on the host must listen on an address the container can reach |

### macOS

The tool is plain Python with one dependency (PyYAML), so nothing is macOS-specific.

#### 1. `uv tool install` (simplest)

```bash
brew install git uv
uv tool install --python 3.13 git+https://github.com/LaserLloyd/TransForge   # scrub-ok: public repo URL
uv tool update-shell        # then open a new Terminal window
transforge --help
```

| Pros | Cons |
|---|---|
| One command after Homebrew; no clone | Needs Homebrew (<https://brew.sh>) |

#### 2. Docker Desktop

Same files and steps as Linux method 4, with Docker Desktop in place of the engine and no `chown` line:

```bash
brew install git
brew install --cask docker     # then open Docker Desktop once and wait for "Engine running"
git clone https://github.com/LaserLloyd/TransForge.git && cd TransForge   # scrub-ok: public repo URL
mkdir -p deploy/compose/config deploy/compose/sites
cp -r /path/to/your/site deploy/compose/sites/example
cp deploy/compose/.env.example deploy/compose/.env
docker compose -f deploy/compose/compose.yml run --rm app status --all
```

| Pros | Cons |
|---|---|
| No Python | Docker Desktop is a large install |

### First run (native installs)

TransForge reads `~/.config/transforge/config.toml` (on Windows `%USERPROFILE%\.config\transforge\config.toml`) and refuses to start without it.
`transforge init` writes a starter file for you and `transforge doctor` checks it (add `--force` to `init` to overwrite); each command run is also logged, metadata only, to `~/.local/state/transforge/transforge.log`.
Write a minimal one, point `endpoint` at the gateway root (no `/v1`), and set `model` to a full StudioForge model id (`transforge models` lists them).

```bash
mkdir -p ~/.config/transforge
cat > ~/.config/transforge/config.toml <<'EOF'
[defaults]
endpoint = "http://localhost:1234"
model = "publisher/repo/file-stem"

[sites.example]
root = "~/sites/example"
content_dirs = ["content/projects", "content/pages"]
languages = ["ja", "de"]
lang_names = { ja = "Japanese", de = "German" }
link_dirs = ["projects"]
no_translate = []
translate_fields = ["title", "excerpt"]
EOF
export TRANSFORGE_LLM_API_KEY=...       # only if the gateway requires a key
transforge config                        # resolved config; offline
transforge models                        # what the server offers
transforge run --site example --dry-run
```

PowerShell:

```powershell
New-Item -ItemType Directory -Force $HOME\.config\transforge | Out-Null
[IO.File]::WriteAllText("$HOME\.config\transforge\config.toml", @'
[defaults]
endpoint = "http://localhost:1234"
model = "publisher/repo/file-stem"

[sites.example]
root = "~/sites/example"
content_dirs = ["content/projects", "content/pages"]
languages = ["ja", "de"]
lang_names = { ja = "Japanese", de = "German" }
link_dirs = ["projects"]
no_translate = []
translate_fields = ["title", "excerpt"]
'@)
$env:TRANSFORGE_LLM_API_KEY = "..."      # this window only; setx TRANSFORGE_LLM_API_KEY "..." keeps it
transforge config
```

### Upgrade and uninstall

- **`uv tool`:** `uv tool install --reinstall git+https://github.com/LaserLloyd/TransForge` upgrades (rollback: add `@<tag or commit>` to the URL);   <!-- scrub-ok: public repo URL -->
  `uv tool uninstall transforge` removes it.
- **`pipx`:** `pipx install --force git+https://github.com/LaserLloyd/TransForge` upgrades; `pipx uninstall transforge` removes it.   <!-- scrub-ok: public repo URL -->
- **venv from a clone:** `git pull` and `pip install .` again with the venv's pip; uninstall = delete the venv and the clone.
- **Docker:** `git pull` then `docker compose -f deploy/compose/compose.yml build`; roll back with `git checkout` of the earlier commit and the same `build`.
  `docker compose ... down` keeps the `transforge-state` volume; **`down -v` deletes the manifests** (translations stay, but TransForge then treats existing
  siblings as `UNTRACKED` until you run `transforge accept`). On the first start of a new image version the config and manifests are copied to
  `image-backups/` in the volume (last 5 kept).

Uninstalling the program never touches your data: the config (`~/.config/transforge/`), the manifests and backups (`~/.local/state/transforge/`) and your
translated pages stay. Delete the first two yourself only if you are done with the site; the manifests are what protect hand-edited translations.

Docker settings in `deploy/compose/.env`:

| Variable | Default | |
|---|---|---|
| `LLM_BASE_URL` | `http://host.docker.internal:1234/v1` | your StudioForge / llama.cpp server as the container sees it; seeds `endpoint` once (a trailing `/v1` is dropped) |
| `TRANSFORGE_LLM_API_KEY` | empty | StudioForge API key, sent as `Authorization: Bearer` on every request (see "Warmup, concurrency, leases") |
| `DEEPSEEK_API_KEY` | empty | only for the opt-in `review` stage |
| `CONFIG_PATH` / `SITES_PATH` | `./config` / `./sites` | host paths, relative to `deploy/compose/` |

Scheduled translation in Docker (optional, `restart: unless-stopped`):

```bash
TRANSFORGE_SCHEDULE_CMD="run --site example" docker compose -f deploy/compose/compose.yml --profile schedule up -d
```

Back up the state volume (scheduler stopped):

```bash
docker compose -f deploy/compose/compose.yml --profile schedule stop
docker run --rm -v transforge_transforge-state:/data:ro -v "$PWD":/backup alpine tar czf /backup/transforge-state-$(date +%F).tgz -C /data .
```

Restore, bind-mount ownership (`PUID`/`PGID`), mounts and upgrades: [`docs/deploy/docker.md`](docs/deploy/docker.md).

## Files and naming

- Config: `~/.config/transforge/config.toml`
- State: `~/.local/state/transforge/` — `<site>-manifest.json`, `backups/<site>/<stamp>/`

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
| `backend` | `"studioforge"` | `"studioforge"` (leases, warmup/load, priority) or `"openai"`: any OpenAI-compatible cloud API (e.g. MiniMax, `endpoint = "https://api.minimax.io"`, key via `api_key_env`). The `openai` backend has no lease/bench gate, no model load or `/api/status`, sends no `priority`/`chat_template_kwargs` (only the `extra_params` you list), uses an integer `concurrency` (`"auto"` = 4), and ignores `fallback_model` (set `openai_fallback_model` for a cloud one). HTTP 402 stops the run (exit 8). |
| `model` | `unsloth/Qwen3.8-27B-GGUF/Qwen3.8-27B-Q5_K_S` | Full StudioForge model id (`publisher/repo/file-stem`) |
| `concurrency` | `"auto"` | `"auto"` = follow the server's parallel slots; an integer caps it (still clamped to the live slot count) |
| `ctx_per_slot` | `16384` | Context per slot requested at warmup |
| `devices` | unset | GPU indexes to pin every model load to, e.g. `[2]` (a single 24 GB card). Unset or `[]` = the rig's planner chooses, as before. See "Pinning to one GPU" below. `studioforge` backend only |
| `temperature` | `0.3` | Sampling temperature |
| `api_timeout` | `300` | Seconds per `/v1/chat/completions` call |
| `priority` | `3` | Load priority tier — background, never displaces chat models |
| `disable_thinking` | `true` | Sends `chat_template_kwargs.enable_thinking = false` |
| `prompt_template` | `"instruct"` | `"instruct"` for general instruct models, `"hunyuan-mt"` for pure-MT models (Hy-MT2 etc.) |
| `max_tokens_fm` | `8192` | Token budget for a frontmatter call |
| `max_tokens_fm_retry` | `24000` | Budget on the frontmatter retry |
| `max_tokens_body` | `12288` | Token budget for a body chunk |
| `max_tokens_body_retry` | `24000` | Budget on a body-chunk retry |
| `max_chunk_chars` | `12000` | Chunk size ceiling before a body is split further |
| `extra_params` | `{}` | Merged verbatim into the completion payload |
| `api_key` / `api_key_env` | `""` | The server key, or the name of the environment variable holding it (see "Warmup, concurrency, leases"); prefer the variable |
| `retry_on_verify_fail` | `2` | Same-model retries of a translation that fails verification, before the fallback model |
| `fallback_model` | `""` | Model tried once after those retries (`""` = none); `studioforge` backend only |
| `fallback_prompt_template` | `"instruct"` | Prompt template for `fallback_model` |
| `openai_fallback_model` | `""` | The fallback for `backend = "openai"` |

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

Existing siblings are copied to `~/.local/state/transforge/backups/<site>/<stamp>/`
before being overwritten.

## Commands

```
transforge status [--site X | --all] [-v]     per-language state table (offline: never contacts the rig)
transforge plan   [--site X] [--langs ..] [--files ..] [--force] [--follow-english]
transforge run    [--site X] [--langs ..] [--files ..] [--force] [--dry-run]
                  [--workers N] [--no-warmup] [--limit N] [--follow-english]
                  [--stop-after SECONDS]
transforge single FILE --lang L [--out PATH] [--site X] [--no-warmup]
transforge text   [TEXT] --to LANG [--from LANG] [--model ID] [--json]
                  [--site X] [--no-warmup]     plain text from TEXT or stdin
transforge accept [--site X] [--langs ..] [--files ..] [--all]
transforge baseline [--site X] [--from DIR ..] [--untracked-from DIR] [--adopt-updated] [--dry-run]
                                              record section baselines (manifest only)
transforge repair [--site X] [--langs ..] [--files ..] [--hand] [--links] [--dry-run]
                  [--workers N] [--no-warmup] [--limit N] [--stop-after SECONDS]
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
   `load-recommended` with `ctx_size = ctx_per_slot` and `priority = 3`, so the
   load queues behind chat models rather than evicting them. `503`/`507`
   responses carrying `retry_after_s` are honoured, up to 6 attempts.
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

`run --stop-after SECONDS` (also `repair`) is for timer slots: no new page is
started after that many seconds, pages in flight finish, the GPU lease is
released and the run exits 6; the next slot carries on where it stopped.

Internal links are rewritten deterministically **after** the model runs, never
by it: `/projects/foo/` becomes `/ja/projects/foo/` only when
`content/projects/foo.ja.md` (or `<pages_dir>/foo.ja.md`) exists on disk.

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
  is not sent again until its English changes or `run --force --files <source>`
  retries it (`status` counts it as "English kept").
- A catalog entry that is malformed or points outside the site root is skipped
  with a warning; it never stops the page run.

The site decides what a missing or stale string looks like; the intended
contract is "use the translation only while its `src` equals the hash of the
current English text, else show the English".

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success / nothing to do |
| 1 | Translation or verification failures, or a page written with a number of its English still missing (`attention`, not marked current); also `status` when work is pending; also any HTTP refusal other than 401/403 |
| 2 | Usage or config error; also StudioForge answered 401/403 (missing or wrong API key) on any request, including the lease list |
| 4 | Rig unreachable |
| 5 | Configured model not present on the rig |
| 6 | Deferred, nothing is wrong: the GPU is leased (every placement option, when `devices` lists several), another transforge command is working on the same site, or a sibling changed on disk during the run. Run again later |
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

## Tests

```bash
python3 -m unittest discover -s tests
```

Offline only: frontmatter splitting, chunking, structural verification, link
rewriting, manifest round-trip, the state machine, discovery and config hashing,
plus the review stage's section extraction, splicing and fail-closed reply
handling against a fake client. No test touches the network.

## Privacy checks

`scripts/scrub_check.py` scans for credentials, private/tailnet IPs, home paths
and similar before anything is published. CI runs it on every push and pull
request (tree, every PR commit's tree, commit messages, and a self-test). In a
local clone, install the matching git hooks once:

```bash
sh scripts/install-hooks.sh      # pre-commit, commit-msg, pre-push
python3 scripts/scrub_check.py --selftest
```

Personal-identifier rules (names, hostnames) go in the git-ignored
`scripts/scrub-rules.local.txt`, one regex per line.

## License

MIT No Attribution ([MIT-0](LICENSE)). You don't need to credit this project — but if you do, a link back is appreciated.
Releases up to 0.2.0 were MIT.
