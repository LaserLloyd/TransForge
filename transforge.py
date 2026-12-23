#!/usr/bin/env python3
"""TransForge — config-driven website translator on a local LLM server.

Point it at a local site tree; it discovers English source pages, decides which
language siblings are MISSING or STALE via a content-hash manifest (never
mtimes), translates only those through a configurable model on your own
StudioForge/llama.cpp server, verifies structure deterministically, and writes
siblings atomically.
Nothing is ever re-translated while its EN source hash is unchanged, and a
hand-edited sibling is never overwritten without --force.

Config: ~/.config/transforge/config.toml  ([defaults] + [sites.<name>])
State:  ~/.local/state/transforge/<site>-manifest.json  (+ backups/, logs)
        <site>-behind.json (since when each copy is behind, last run's result),
        <site>-inflight.json (copies written but not yet recorded),
        <site>-prose.json (what the prose checks found, by text hashes)

Commands:
  status   [--site X|--all]                a short summary, then what is current/stale/missing/edited
  pending  [--site X] [--json]             in plain words: what waits, why, for how long,
                                           and what happens next (exit 0)
  keys     [--site X] [--test] [--json]    each key by name and status, never its value
                                           (exit 1: one is missing or refused)
  restore  [--site X] [--files ..] [--langs ..] [--stamp S] [--list] [--dry-run]
                                           put back a copy that a run replaced; the
                                           restored copy counts as hand-edited
  hold     ["reason"] [--clear]            record why nothing is being translated
                                           (shown by pending and status)
  plan     [--site X] [--langs ..]         list the jobs run would execute
  run      [--site X] [--langs ..] [--files ..] [--force] [--dry-run]
           [--workers N] [--no-warmup] [--limit N] [--priority 1|2|3]
  single   FILE --lang L [--out PATH]      translate one arbitrary page
           [--priority 1|2|3]
  text     [TEXT] --to LANG [--from LANG]  translate stdin/arg as PLAIN TEXT
           [--model ID] [--json]           (no frontmatter/HTML rules; a
                                            pasted paragraph or chat export)
  repair   [--site X] [--langs ..] [--files ..] [--hand] [--dry-run]
                                           re-translate only the parts of translated
                                           pages that lost a number of the English
  baseline [--from DIR..] [--untracked-from DIR] [--dry-run]
                                           record what each sibling was made from
  accept   [--site X] [--files ..|--all]   record existing siblings as current; a
           [--release]                     hand-edited copy stays protected unless
                                           --release hands it back to the tool
  verify   [--site X]                      re-run structural checks on outputs
                                           (exit 1 only for a BAD line)
  warmup   [--site X]                      ensure the model is loaded well
  models                                   list rig models (loaded state)
  report   [--append FILE]                 one-shot text report (cron-friendly)
  config   [--site X]                      show resolved configuration

Auth:   StudioForge API key -> `Authorization: Bearer` on every request:
        $TRANSFORGE_LLM_API_KEY (or $STUDIOFORGE_API_KEY, or `api_key_env` /
        `api_key` in the config). A key missing from the environment is also
        looked up in the NAME=value files listed in `env_files`.
        The old X-MCP-Pin credential was removed in 0.3.0.

Exit codes: 0 ok · 1 translation/verify failures, or a page written with a
            number still missing (not marked current), or a full or read-only
            disk · 2 usage/config (also: the server refused credentials / the
            lease list with 401/403, or a content folder is missing) ·
            4 rig unreachable or not answering · 5 model missing on rig ·
            6 deferred, nothing is wrong (the GPU is leased or kept for more
            urgent work, another transforge command holds the site, or a
            sibling changed during the run): run again later ·
            7 `review`: API key variable not set ·
            8 cloud plan exhausted (HTTP 402 on `backend = "openai"`; no retry,
            wait for the plan window to reset)

Away:   `[defaults.away]` or `[sites.<name>.away]` with `enabled = true` sends
        work to an OpenAI-compatible service when the server cannot be used and
        something has waited `after_hours`. Off by default.

Backends: `backend = "studioforge"` (default; leases, warmup, priority) or
        `backend = "openai"` (any OpenAI-compatible cloud API, e.g. MiniMax:
        no lease/bench gate, no model load, plain integer concurrency).
"""
import sys

if sys.version_info < (3, 11):
    sys.exit("transforge needs Python 3.11+")

import argparse
import atexit
import concurrent.futures
import contextlib
import copy
import datetime as _dt
import errno
import functools
import hashlib
import importlib.metadata
import json
import os
import posixpath
import re
import shutil
import signal
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request

import yaml

# TRANSFORGE_CONFIG / TRANSFORGE_STATE_DIR point a run at another config and manifest (a scratch
# copy of a site must never write the live site's manifest).
CONFIG_PATH = os.path.expanduser(os.environ.get("TRANSFORGE_CONFIG") or "~/.config/transforge/config.toml")
STATE_DIR = os.path.expanduser(os.environ.get("TRANSFORGE_STATE_DIR") or "~/.local/state/transforge")

# StudioForge API key, sent as `Authorization: Bearer <key>` on EVERY request
# (chat, models, status, leases, load/unload). Resolution order, first hit wins:
#   1. the env var named by the `api_key_env` config key (if set)
#   2. $TRANSFORGE_LLM_API_KEY
#   3. $STUDIOFORGE_API_KEY            (shared name used by the other tools)
#   4. the `api_key` config key        (literal; prefer an env var -- config.toml
#                                       is a plain file and `config` never prints it)
# The key is never logged, printed, or included in an error message.
API_KEY_ENV = "TRANSFORGE_LLM_API_KEY"
API_KEY_ENV_FALLBACK = "STUDIOFORGE_API_KEY"

# lease holders whose runs must not be disturbed (CrucibleForge doctrine).
# FALLBACK ONLY since StudioForge 1.26-09-04: every lease record now carries
# `holder_family` + `kind` and _is_bench_lease() prefers those; the prefix
# hack runs only for a record that has neither key (an older server).
BENCH_LEASE_HOLDERS = ("crucibleforge",)

def _is_bench_holder(holder: str) -> bool:
    """FALLBACK: True for any CrucibleForge lease, including its phase-suffixed
    ones, by holder-string prefix.

    Exact membership was a hole: the benchmark leases the run as
    "crucibleforge" but the JUDGE phase as **"crucibleforge-judge"**
    (crucibleforge/judge.py: JUDGE_LEASE_HOLDER), so an exact test saw no lease
    for the whole judging window and this side would have run straight into the
    benchmark. Match the family prefix, not the literal string.
    """
    h = str(holder or "").strip().lower()
    return h in BENCH_LEASE_HOLDERS or h.split("-", 1)[0] in BENCH_LEASE_HOLDERS


def _is_bench_lease(lease) -> bool:
    """True when a lease RECORD belongs to a benchmark.

    Prefers the rig's own classification (StudioForge A4, 2026-09-04): `kind ==
    "benchmark"`, or a `holder_family` in BENCH_LEASE_HOLDERS -- the server
    derives both from the holder with one family rule, so `crucibleforge-judge`
    arrives as family `crucibleforge` / kind `benchmark`. A record with neither
    key falls back to _is_bench_holder(); a present `kind: "render"` is believed.
    """
    if not isinstance(lease, dict):
        return False
    kind = str(lease.get("kind") or "").strip().lower()
    family = str(lease.get("holder_family") or "").strip().lower()
    if kind or family:
        return kind == "benchmark" or family in BENCH_LEASE_HOLDERS
    return _is_bench_holder(lease.get("holder", ""))


USAGE_ERROR = 2
QUOTA_EXHAUSTED = 8      # cloud plan window used up (HTTP 402): stop, don't retry

# StudioForge's per-client attribution header (`/api/status.clients`). One
# distinct value per tool on the box; without it every caller is one bare-IP row.
SF_CLIENT = "transforge"


class QuotaExhausted(Exception):
    """HTTP 402 from an `openai`-backend server: the plan's usage window is
    spent. Deliberately NOT a RuntimeError, so the recovery ladder (which
    catches RuntimeError) cannot swallow it and retry into a dead plan."""


class RigLeased(RuntimeError):
    """A 507 `gpu_leased` from StudioForge: the card this request needs is
    inside somebody else's lease. Carries the lease so the caller can tell a
    benchmark (stand down, exit 6) from anything else (back off)."""
    def __init__(self, msg, lease=None, retry_after_s=None):
        super().__init__(msg)
        self.lease = lease if isinstance(lease, dict) else {}
        self.retry_after_s = retry_after_s


# "Come back later, nothing is wrong": a more urgent load is under way, or the
# model or the card is busy. Waited out (Rig.wait_out_hold), never an error.
HOLD_CODES = ("priority_hold", "model_busy", "benchmark_busy", "model_benchmarking")
# Our own place on the card was given to more urgent work: asking again under
# the old lease cannot help, so the run stands down at once.
MOVED_CODES = ("preempted", "preempting")
HOLD_WAIT_S = 600       # how long one hold is waited out without --stop-after
HOLD_GRACE_S = 30       # with it: this long after its end, so a page in flight can finish
HOLD_HOLDER = "more urgent work"


class RigHeld(RigLeased):
    """The server kept this run waiting for more urgent work for longer than
    the run may wait. Everything that defers a page or a run on a lease does the
    same here (exit 6); nothing is counted against a page or the server."""
    def __init__(self, msg, code=None, retry_after_s=None):
        super().__init__(msg, {"holder": HOLD_HOLDER, "kind": code or "priority_hold"},
                         retry_after_s)


def sf_error(e):
    """(code, retry_after_s, lease, body) from a StudioForge HTTPError.

    Since 1.26-09-04 every refusal carries `error.code` (`gpu_leased`,
    `insufficient_vram`, `allowed_devices_unavailable`, `priority_hold`,
    `context_exceeded`, ...) plus `error.studioforge.{retry_after_s, lease}`
    and a `Retry-After` header. Branching on the bare HTTP status treated all
    three 507 conditions alike -- one of which is "wait", one "it will never
    fit", one "fix the call". Body is read once here; HTTPError.read() is not
    re-readable."""
    body = e.read().decode("utf-8", "replace")[:600]
    code, retry, lease = None, None, None
    try:
        err = json.loads(body).get("error") or {}
        code = err.get("code")
        sf = err.get("studioforge") or {}
        lease = sf.get("lease") if isinstance(sf.get("lease"), dict) else None
        retry = (err.get("retry_after_s") or sf.get("retry_after_s"))
    except Exception:
        pass
    if retry is None:
        try:
            retry = float(e.headers.get("Retry-After") or 0) or None
        except (TypeError, ValueError, AttributeError):
            retry = None
    return code, retry, lease, body


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow an HTTP redirect from the LLM server.

    urllib's default handler copies EVERY request header -- `Authorization:
    Bearer <key>` included -- onto the redirected request, to
    whatever host the Location names. The StudioForge / OpenAI-compatible API
    never redirects; a 3xx means a proxy in front of it (typically an SSO
    login) or a wrong endpoint, and following it would hand the key to that
    host and, for the lease list, read a login page as "no lease". The 3xx is
    raised as an HTTPError instead (see Rig.leases() for how that one fails)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urlsplit(newurl)
        raise urllib.error.HTTPError(
            req.full_url, code,
            f"{msg} (redirect to {target.scheme}://{target.netloc} not followed; "
            "point `endpoint` at the server itself)", headers, fp)


_OPENER = urllib.request.build_opener(_RefuseRedirect)


def _urlopen(req, timeout):
    """urlopen() without redirects (credentials never leave the endpoint)."""
    return _OPENER.open(req, timeout=timeout)


_LEASE_WARNED = []


def _warn_no_lease_list(endpoint):
    """Once per process: /api/leases answered 200 but not with a lease list."""
    if not _LEASE_WARNED:
        _LEASE_WARNED.append(True)
        print(f"warning: /api/leases at {endpoint} did not return a lease list; "
              "proceeding without benchmark protection", file=sys.stderr)


def env_file_value(paths, name):
    """(value, path) of NAME in the first env file that sets it. The files are
    read as plain `NAME=value` lines (`export ` and quotes allowed), never run."""
    for path in paths or []:
        try:
            with open(os.path.expanduser(path), encoding="utf-8") as f:
                for line in f:
                    k, sep, v = line.strip().partition("=")
                    if not sep or k.removeprefix("export ").strip() != name:
                        continue
                    v = v.strip()
                    if v[:1] in ("'", '"') and v.find(v[0], 1) > 0:
                        v = v[1:v.find(v[0], 1)]
                    else:
                        v = re.split(r"\s+#", v)[0].rstrip()
                    if v:
                        return v, path
        except (OSError, UnicodeDecodeError):
            continue
    return "", ""


def key_where(names):
    """Where a key is set, for every message about a missing or refused one."""
    return (f"set {names[0]} in the environment (a timer needs it in its own), or in "
            f"a file listed in `env_files`, or `api_key_env` in {CONFIG_PATH}; "
            "check with `transforge keys --test`")


def key_problem(site):
    """One line naming the key a refused request used and where to set it."""
    rig = Rig(site)
    src = rig.api_key_source()
    names = rig.api_key_names() or ["`api_key`"]
    said = (f"the key from {src} was refused" if src else
            f"no key was sent (looked for {', '.join(names)})")
    return f"{said}: {key_where(names)}"


class ServerDown(RuntimeError):
    """The model server did not give a usable answer (unreachable, timed out,
    busy, or not speaking the protocol): not the page's fault."""


MAX_REPLY_BYTES = 8 * 1024 * 1024     # no reply to a chunk is ever this large


class RigAuthError(RuntimeError):
    """StudioForge answered 401/403 to a request whose answer we must have.

    Raised by Rig.leases(): the lease list is the benchmark-protection gate,
    and "I was not allowed to read it" is NOT "there is no lease". Failing open
    here would let a run start straight into a CrucibleForge benchmark. Maps to
    exit code 2 (a credentials/config problem the operator must fix)."""


def http_refusal_message(e, site=None):
    """One line for a reachable-but-refused StudioForge (never contains the key)."""
    msg = f"rig returned HTTP {e.code} {e.reason} for {e.url}"
    if e.code in (401, 403) and site is not None:
        msg += " -- " + key_problem(site)
    elif e.code in (401, 403):
        msg += (f" -- StudioForge requires credentials: set ${API_KEY_ENV} "
                "(or `api_key_env` / `api_key` in the config)")
    return msg


def http_refusal_exit_code(e):
    """Exit code for a reachable-but-refused StudioForge: 401/403 is a
    credentials problem (USAGE_ERROR, like the lease-list refusal); anything
    else is a failed run (1)."""
    if e.code == 402:
        return QUOTA_EXHAUSTED        # cloud plan window used up
    return USAGE_ERROR if e.code in (401, 403) else 1


def die(msg, code=USAGE_ERROR):
    """Usage/config error: message on stderr, deterministic exit code."""
    print(msg, file=sys.stderr)
    sys.exit(code)


DEFAULTS = {
    "endpoint": "http://localhost:1234",
    "model": "unsloth/Qwen3.8-27B-GGUF/Qwen3.8-27B-Q5_K_S",
    "concurrency": "auto",          # follow server parallel slots, or an int cap
    "ctx_per_slot": 16384,          # warmup load-recommended tier
    "temperature": 0.3,
    "api_timeout": 300,
    "priority": 3,                  # background load tier: never displace chat models
    "devices": None,                # e.g. [2]: pin every model load to that GPU; [2, 3]:
                                    # GPU 2, or GPU 3 when 2 is taken; [[2, 3]]: both together
    "disable_thinking": True,
    "prompt_template": "instruct",  # or "hunyuan-mt" for pure-MT models
    "max_tokens_fm": 8192,
    "max_tokens_fm_retry": 24000,
    "max_tokens_body": 12288,
    "max_tokens_body_retry": 24000,
    "max_chunk_chars": 12000,
    "extra_params": {},             # merged verbatim into the completion payload
    "api_key": "",                  # StudioForge bearer key (prefer the env var)
    "api_key_env": "",              # name of an env var holding the key
    "env_files": [],                # NAME=value files read for keys not in the environment
    "backend": "studioforge",       # or "openai": generic cloud OpenAI-compatible API
    "openai_fallback_model": "",    # openai backend only; "" = no model fallback
    # --- self-recovery from a glossary-bleed verification failure -----------
    "retry_on_verify_fail": 2,      # same-model retries before the fallback model
    "fallback_model": "",           # "" = no model fallback (retries only)
    "fallback_prompt_template": "instruct",
    # --- English leads -------------------------------------------------------
    # false (default): a hand-edited sibling whose English moved on
    # (EDITED+STALE) and a hand-locked catalog string whose English moved on
    # stay as they are and are reported. true: they follow the English -- only
    # the <h2> sections / strings whose English changed are re-translated, the
    # rest of the hand edit is kept. Not part of cfg_hash (it changes WHICH
    # pairs run, not how a text is translated).
    "follow_english": False,
}

CJK_RE = re.compile(r"[぀-ヿ一-鿿]")
AR_RE = re.compile(r"[؀-ۿ]")
KO_RE = re.compile(r"[가-힯]")
CYR_RE = re.compile(r"[Ѐ-ӿ]")
SCRIPT_CHECKS = {"ja": CJK_RE, "zh": CJK_RE, "zh-CN": CJK_RE, "zh-TW": CJK_RE,
                 "ar": AR_RE, "ko": KO_RE, "ru": CYR_RE, "uk": CYR_RE}

# Latin-script targets have no script to test, so a cheap echo guard looks for
# positive evidence of the language instead: Vietnamese diacritics, or common
# Indonesian / Turkish function words (plus Turkish-only letters). English
# contains none of these, so an English echo fails the guard. Short strings may
# legitimately lack the evidence ("Total" -> "Toplam"), hence the per-language
# minimum of source words before the guard applies.
VI_RE = re.compile(r"[ăâđêôơưĂÂĐÊÔƠƯạ-ỹẠ-Ỹ]")
ID_RE = re.compile(r"\b(?:yang|dan|untuk|dengan|adalah|dari|tidak|pada|akan|juga|atau|dalam)\b",
                   re.IGNORECASE)
# (the letters stay case-sensitive: under IGNORECASE Python lets "İ" match "i")
TR_RE = re.compile(r"[ğışİĞŞ]|(?i:\b(?:ve|bir|için|ile|olarak|gibi|daha|çok|değil|veya)\b)")
ECHO_GUARDS = {"vi": (VI_RE, 3), "id": (ID_RE, 8), "tr": (TR_RE, 8)}


def echo_guard_failed(lang, src_words, out):
    """True when a Latin-script target language shows no sign of the language
    in `out` although the source was long enough that a real translation must."""
    guard = ECHO_GUARDS.get(lang)
    if not guard:
        return False
    rx, min_words = guard
    return src_words >= min_words and not rx.search(out)


def now_iso():
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_text(path):
    """A file's text. Bytes that are not UTF-8 (a file cut inside a character)
    become U+FFFD instead of ending the whole run; `half_written` stops such an
    English page from being translated."""
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def bad_bytes(path):
    """True when a file is not valid UTF-8 (cut inside a character, or saved in
    another encoding). Text read from it must never be written anywhere."""
    try:
        with open(path, "rb") as f:
            f.read().decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def write_atomic(path, text, mode=0o644, sync=True):
    """Atomic write with explicit world-readable mode (a 0600 file copied to a
    web server answers 403 -- never inherit a restrictive umask here)."""
    # its own temporary name, flushed to disk before the rename, and removed
    # when anything fails: a full disk leaves the old file and no litter
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            if sync:          # against a power cut; not worth it for every string
                f.flush()
                os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


def read_state(path):
    """A state file's dict. A damaged one is replaced by the previous good copy
    (`<name>.prev`), with a warning. None when there is neither."""
    for candidate in (path, path + ".prev"):
        try:
            with open(candidate, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            if candidate == path:
                return None
            continue
        except ValueError:          # damaged; "cannot be read" is another matter
            continue
        if isinstance(data, dict):
            if candidate != path:
                print(f"warning: {path} was damaged; using the previous good copy",
                      file=sys.stderr)
            return data
    return None


def write_state(path, data):
    """Replace a state file, keeping what it held as `<name>.prev`."""
    try:
        with open(path, encoding="utf-8") as f:
            old = f.read()
        json.loads(old)
    except (OSError, ValueError):
        pass
    else:
        write_atomic(path + ".prev", old, mode=0o600, sync=False)
    write_atomic(path, json.dumps(data, indent=1, sort_keys=True), mode=0o600)


DISK_ERRNOS = (errno.ENOSPC, errno.EDQUOT, errno.EROFS)


def disk_message(e):
    what = "read-only" if e.errno == errno.EROFS else "full"
    return (f"the disk is {what} ({e.filename or 'while writing'}): nothing was left "
            "half-written; make room and run again")


# ------------------------------------------------------------------ config
# The single table of language names used in prompts. A config's
# [sites.X.lang_names] overrides an entry; a listed language that is in neither
# is a config error (SiteConfig).
LANG_NAMES = {"ja": "Japanese", "zh": "Simplified Chinese", "es": "Spanish",
              "pt": "Portuguese", "ar": "Arabic", "fr": "French", "de": "German",
              "it": "Italian", "ko": "Korean", "ru": "Russian", "nl": "Dutch",
              "uk": "Ukrainian", "id": "Indonesian", "vi": "Vietnamese",
              "tr": "Turkish"}


def parse_devices(site_name, raw):
    """`devices` config value -> list of placement OPTIONS, tried in the order
    written, or None (unset or empty list = no pinning, behaviour exactly as
    before). An option is one GPU index, or a list of indexes used together:

        devices = [2]          GPU 2 only
        devices = [2, 3]       GPU 2; if it is leased or the model does not
                               fit there, GPU 3
        devices = [[0, 1], 2]  GPUs 0 and 1 together; else GPU 2

    -> e.g. [[2], [3]] (each option sorted, duplicates dropped)."""
    if raw is None or raw == []:
        return None

    def index(d):
        return isinstance(d, int) and not isinstance(d, bool) and d >= 0

    options = []
    ok = isinstance(raw, list)
    for item in (raw if ok else []):
        if index(item):
            opt = [item]
        elif isinstance(item, list) and item and all(index(d) for d in item):
            opt = sorted(set(item))
        else:
            ok = False
            break
        if opt not in options:
            options.append(opt)
    if not ok:
        die(f"site {site_name}: devices must be a list of GPU indexes such as "
            f"[2] or [2, 3] (got {raw!r})")
    return options


# ---------------------------------------------------------------- glossary
# Terms that are never translated (`keep`) or always translated one fixed way
# per language (`translate`), kept in a TOML file the SITE owns:
#
#     keep = ["AcmeBench", "Acme+", "VRAM", "Q8_0", "llama.cpp"]
#     [translate."cut-off answer"]
#     de = "abgebrochene Antwort"
#
# Applied before the model call (every occurrence becomes a placeholder and the
# fixed form is pasted back) and checked after it (a term the output lost or
# altered fails verification for that string). Matching is exact (case
# sensitive) on whole words; code, comments, tags and addresses are not text.
_WORD_CH = "A-Za-z0-9_"


def _edge_pattern(text, trailing=True):
    """`text` as a regex, whole-word only where its edge is a word character.
    `trailing=False`: no word boundary after it -- a fixed form is pasted in by
    the tool, so an ending the language adds after it ("Antwort" + "en") is
    grammar, not a loss."""
    pat = re.escape(text)
    if re.match(rf"[{_WORD_CH}]", text[0]):
        pat = rf"(?<![{_WORD_CH}])" + pat
    if not re.match(rf"[{_WORD_CH}]", text[-1]):
        # a name ending in a symbol ("Acme+") is not the name when a letter
        # is glued to it ("Acme+x"), whatever an inflected language adds
        pat += rf"(?![{_WORD_CH}])"
    elif trailing:
        pat += rf"(?![{_WORD_CH}])"
    return pat


class GlossaryError(ValueError):
    pass


class Glossary:
    def __init__(self, keep=(), translate=None, source=""):
        self.source = source
        self.keep = list(keep)
        self.translate = {t: dict(m) for t, m in (translate or {}).items()}
        self._rx = {}

    @classmethod
    def from_file(cls, path):
        try:
            with open(path, "rb") as f:
                doc = tomllib.load(f)
        except OSError as e:
            raise GlossaryError(f"glossary {path} unreadable: {e.__class__.__name__}")
        except tomllib.TOMLDecodeError as e:
            raise GlossaryError(f"glossary {path} is not valid TOML: {e}")
        keep, tr = doc.get("keep", []), doc.get("translate", {})
        if (not isinstance(keep, list) or not all(isinstance(t, str) and t.strip()
                                                  for t in keep)):
            raise GlossaryError(f"glossary {path}: `keep` must be a list of non-empty strings")
        if not isinstance(tr, dict) or not all(
                isinstance(m, dict) and all(isinstance(l, str) and isinstance(v, str)
                                            and v.strip() for l, v in m.items())
                for m in tr.values()):
            raise GlossaryError(f"glossary {path}: each [translate.\"term\"] table maps a language "
                "code to the fixed translation (a non-empty string)")
        langs = {l for m in tr.values() for l in m}
        for lang in sorted(langs):
            forms = {}
            for term, form in cls(keep, tr).terms(lang).items():
                if form in forms:
                    raise GlossaryError(f"glossary {path}: `{forms[form]}` and `{term}` have the same "
                        f"form for {lang} (\"{form}\"): one form cannot stand for two terms")
                forms[form] = term
        both = sorted(set(keep) & set(tr))
        if both:
            raise GlossaryError(f"glossary {path}: in both `keep` and `translate`: {', '.join(both)}")
        return cls(keep, tr, source=path)

    def __bool__(self):
        return bool(self.keep or self.translate)

    def terms(self, lang):
        """{term: the form the translation must carry} for one language."""
        out = {t: t for t in self.keep}
        for term, per in self.translate.items():
            if lang in per:
                out[term] = per[lang]
        return out

    def _alternatives(self, items, trailing=True):
        return "|".join(_edge_pattern(x, trailing) for x in
                        sorted(set(items), key=lambda x: (-len(x), x)))

    def regex(self, lang, code=True, side="src"):
        """Compiled scanner. Group `g` = a glossary hit (a term on the English
        side, its fixed form on the output side); group `skip` = text that is
        not prose (tags, link and bare addresses): left alone. Comments and,
        with `code`, code spans come first and swallow what they contain."""
        key = (lang, code, side)
        if key not in self._rx:
            t = self.terms(lang)
            hits = list(t) if side == "src" else list(set(t.values()))
            lead = CODE_SPAN_RE.pattern if code else COMMENT_PATTERN
            if not hits:
                rx = re.compile(lead, re.S)
            else:
                rx = re.compile(
                    lead + r"|(?P<skip><[A-Za-z/][^<>]*>|\]\([^()\s]*\)"
                    r"|https?://[^\s<>\"')]+)"
                    r"|(?P<g>" + self._alternatives(hits, side == "src") + ")", re.S)
            self._rx[key] = rx
        return self._rx[key]

    def count(self, text, lang, side="src", code=True):
        """{term: occurrences} -- the terms of the English text, or on the
        output side the fixed forms read back as their terms."""
        t = self.terms(lang)
        back = {}
        if side != "src":
            for term, form in t.items():
                back.setdefault(form, term)
        found = {}
        for m in self.regex(lang, code, side).finditer(text):
            if "g" in m.re.groupindex and m.group("g") is not None:
                term = m.group("g") if side == "src" else back.get(m.group("g"))
                if term is not None:
                    found[term] = found.get(term, 0) + 1
        return found


COMMENT_PATTERN = r"<!--.*?-->"


def glossary_lost(site, src, out, lang, code=True):
    """[(term, in the English, in the translation)] for every glossary term the
    translation carries less often than the English does."""
    g = getattr(site, "glossary", None)
    if not g or not g.terms(lang):
        return []
    a, b = g.count(src, lang, "src", code), g.count(out, lang, "out", code)
    return [(t, n, b.get(t, 0)) for t, n in sorted(a.items()) if b.get(t, 0) < n]


GLOSSARY_LOST_PREFIX = "glossary term lost or altered: "


def duplicated_glossary_marks(raw, spans, pattern):
    """[term] for each glossary mark of `spans` that the model's raw output
    carries more than once (a duplicated placeholder pastes the term twice)."""
    seen = {}
    for m in pattern.finditer(raw):
        seen[int(m.group(1))] = seen.get(int(m.group(1)), 0) + 1
    return [str(spans[i]) for i, n in sorted(seen.items())
            if n > 1 and 0 <= i < len(spans) and isinstance(spans[i], GlossSpan)]


GLOSS_MARK_RE = re.compile(r'<tfspan\s+i="(\d+)"')


def glossary_view(site, text):
    """The part of a page the tool translates: the frontmatter fields in
    `translate_fields` and the body. A term in a field that is copied through
    in English is not the translation's to carry."""
    fm_text, body = split_frontmatter(text)
    if fm_text is None:
        return text
    fm = _fm_dict(fm_text)
    fields = [_field_text(fm[k]) for k in site.translate_fields if k in fm]
    return "\n\n".join(fields + [body])


def glossary_failure(exc):
    """True for a failure that a retry cannot fix: the glossary check failed
    where the model is deterministic enough to fail the same way again."""
    msg = str(exc)
    return "glossary term" in msg and "injected" not in msg


def glossary_fingerprint(site, src_sha, lang):
    g = site.glossary
    return sha256_text(json.dumps([src_sha, g.terms(lang) if g else {}],
                                  sort_keys=True, ensure_ascii=False))[:16]


def gl_lacks(site, en, copy, lang, code=True):
    """True when `copy` carries a glossary term of `en` less often than `en`
    does (or lacks its fixed form): the one reason the glossary makes a part
    stale. A copy that already carries every term is left as it is."""
    return bool(glossary_lost(site, en, copy, lang, code))


def glossary_problem(site, src, out, lang, code=True):
    lost = glossary_lost(site, src, out, lang, code)
    return ([GLOSSARY_LOST_PREFIX + ", ".join(f"{t} ({a} -> {b})" for t, a, b in lost)]
            if lost else [])


class GlossSpan(str):
    """A masked glossary hit: the str value is the English text (what a
    sub-division re-masks), `.form` the fixed form that goes into the output."""
    form = ""



class SiteConfig:
    def __init__(self, name, defaults, site):
        self.name = name
        merged = dict(DEFAULTS)
        merged.update(defaults or {})
        merged.update(site or {})
        self.raw = merged
        self.root = os.path.normpath(os.path.expanduser(merged.get("root", ".")))
        self.content_dirs = merged.get("content_dirs", [])
        self.languages = merged.get("languages", [])
        nameless = [x for x in self.languages if x not in LANG_NAMES
                    and x not in (merged.get("lang_names") or {})]
        if nameless:
            die(f"site {name}: no language name for {', '.join(nameless)}; add "
                f"[sites.{name}.lang_names] entries (or extend LANG_NAMES)")
        # one table of names; the config's [lang_names] only overrides it
        self.lang_names = dict(LANG_NAMES)
        self.lang_names.update(merged.get("lang_names") or {})
        self.link_dirs = merged.get("link_dirs", [])
        self.pages_dir = merged.get("pages_dir", "content/pages")
        # where the site's built pages are (see _translation_exists)
        self.built_root = os.path.normpath(os.path.expanduser(
            merged.get("built_root") or self.root))
        self.site_description = merged.get("site_description", "")
        self.no_translate = merged.get("no_translate", [])
        gpath = merged.get("glossary") or ""
        self.glossary_path = (os.path.normpath(os.path.join(self.root, os.path.expanduser(gpath)))
                              if gpath else "")
        self.glossary, self.glossary_error = None, ""
        if gpath:
            # a bad glossary file never stops a run: the site runs without one
            # and every run and status says so (see glossary_notice)
            try:
                self.glossary = Glossary.from_file(self.glossary_path)
            except GlossaryError as e:
                self.glossary_error = str(e)
            except (OSError, ValueError, TypeError, AttributeError) as e:
                self.glossary_error = (f"glossary {self.glossary_path} unusable "
                                       f"({e.__class__.__name__})")
        self.translate_fields = merged.get("translate_fields", [])
        self.list_fields = set(merged.get("list_fields", []))
        self.style = merged.get("style", {})
        self.catalogs = list(merged.get("catalogs") or [])
        self.catalog_index = merged.get("catalog_index") or ""
        for k in ("endpoint", "model", "concurrency", "ctx_per_slot",
                  "temperature", "api_timeout", "priority", "disable_thinking",
                  "prompt_template", "max_tokens_fm", "max_tokens_fm_retry",
                  "max_tokens_body", "max_tokens_body_retry", "max_chunk_chars",
                  "extra_params", "retry_on_verify_fail", "fallback_model",
                  "fallback_prompt_template", "api_key", "api_key_env", "backend",
                  "openai_fallback_model"):
            setattr(self, k, merged[k])
        self.away = dict(merged.get("away") or {})
        if not isinstance(self.away.get("enabled", False), bool):
            die(f"site {name}: [away] enabled must be true or false (without quotes), "
                f"not {self.away['enabled']!r}")
        ef = merged.get("env_files") or []
        self.env_files = [ef] if isinstance(ef, str) else [str(x) for x in ef]
        # device_options: the placement options in order; devices: every card
        # any of them names (sorted), None when unpinned
        self.device_options = parse_devices(name, merged.get("devices"))
        self.devices = (sorted({d for o in self.device_options for d in o})
                        if self.device_options else None)
        self.follow_english = bool(merged.get("follow_english"))
        if self.backend not in ("studioforge", "openai"):
            die(f"site {name}: backend must be \"studioforge\" or \"openai\" "
                f"(got {self.backend!r})")
        if self.openai and self.devices:
            die(f"site {name}: `devices` pins GPUs on a StudioForge rig and "
                "cannot be combined with backend = \"openai\"")
        if self.openai:
            # `fallback_model` names a RIG model; never send it to a cloud API.
            self.fallback_model = self.openai_fallback_model
            if self.concurrency == "auto":
                self.concurrency = 4
        if self.concurrency != "auto":
            try:
                self.concurrency = int(self.concurrency)
            except (TypeError, ValueError):
                die(f"site {name}: concurrency must be \"auto\" or an integer "
                    f"(got {self.concurrency!r})")

    @property
    def openai(self):
        return self.backend == "openai"

    def lang_name(self, lang):
        return self.lang_names.get(lang) or LANG_NAMES.get(lang, lang)

    def glossary_notice(self):
        """Print the one line that says this site runs without its glossary."""
        if self.glossary_error:
            print(f"WARN site {self.name}: glossary ignored, running without one -- "
                  f"{self.glossary_error}", file=sys.stderr)

    def glossary_for(self, text, lang, code=True):
        """{term: fixed form} of the glossary terms `text` carries, for one
        language. What a translation was made under: recorded per page and per
        catalog string, so a glossary change finds exactly what contains it."""
        g = self.glossary
        if not g or not g.terms(lang):
            return {}
        t = g.terms(lang)
        return {term: t[term] for term in g.count(text, lang, "src", code)}

    def cfg_hash(self):
        """Hash of everything that changes translation OUTPUT (model + prompt
        inputs). Stored per manifest entry; a mismatch is reported as drift,
        never auto-retranslated."""
        basis = json.dumps({
            "model": self.model, "prompt_template": self.prompt_template,
            "no_translate": self.no_translate, "style": self.style,
            "site_description": self.site_description,
            "translate_fields": self.translate_fields,
            "temperature": self.temperature,
        }, sort_keys=True)
        return sha256_text(basis)[:16]


def load_config():
    if not os.path.isfile(CONFIG_PATH):
        die(f"config not found: {CONFIG_PATH} (create it; see README)")
    try:
        with open(CONFIG_PATH, "rb") as f:
            cfg = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        die(f"config is not valid TOML: {CONFIG_PATH}: {e}")
    defaults = cfg.get("defaults", {})
    sites = {name: SiteConfig(name, defaults, sc)
             for name, sc in cfg.get("sites", {}).items()}
    if not sites:
        die("config has no [sites.*] sections")
    return defaults, sites


def pick_site(sites, name):
    if name:
        if name not in sites:
            die(f"unknown site '{name}' (have: {', '.join(sorted(sites))})")
        return sites[name]
    if len(sites) == 1:
        return next(iter(sites.values()))
    die(f"--site required (have: {', '.join(sorted(sites))})")


# ---------------------------------------------------------------- manifest
def site_rel(path):
    """The one form of a path relative to the site root: '/'-separated and
    normalised, on every OS. Relative site paths pass through here once, where
    they enter (discovery, catalog specs, --files), so every key, comparison
    and printed line uses '/' whatever the platform (os.path calls on Windows
    accept '/' as well)."""
    return posixpath.normpath(str(path).replace("\\", "/"))


def manifest_key(rel_src, lang):
    """'<rel_src>|<lang>' with rel_src '/'-separated and normalised.

    The same key on every OS (site_rel). Before 0.2.0 a Windows run stored MIXED keys
    ('content/projects\\foo.md'). Keying on the native form made every entry
    of an older manifest -- or of one written on the other OS, e.g. a Windows
    manifest in the Linux container -- unmatched: the pages read UNTRACKED and
    the next status/plan/run PRUNED the entries (src_sha history included, so
    the documented `accept --all` remedy then accepted STALE siblings as
    current)."""
    return f"{site_rel(rel_src)}|{lang}"


def _canonical_key(key):
    rel, sep, lang = str(key).rpartition("|")
    return manifest_key(rel, lang) if sep else key


class Manifest:
    """entries key: manifest_key(rel_src, lang) -> {src_sha, out_sha, cfg,
    model, out, translated_at, duration_s, accepted}"""

    def __init__(self, site_name):
        os.makedirs(STATE_DIR, exist_ok=True)
        self.path = os.path.join(STATE_DIR, f"{site_name}-manifest.json")
        self.journal = os.path.join(STATE_DIR, f"{site_name}-inflight.json")
        self.lock = threading.Lock()
        self.migrated = 0
        if os.path.isfile(self.path):
            try:
                data = read_state(self.path)
            except OSError as e:
                die(f"cannot read the manifest {self.path}: {e.strerror or e}", 1)
            if data is None:
                die(f"manifest is corrupt and there is no previous good copy: {self.path}\n"
                    f"delete it and re-run `transforge accept --site {site_name} "
                    f"--all` to rebuild from the siblings on disk")
            raw = data.get("entries", {}) if isinstance(data, dict) else {}
            self.entries = {}
            # Re-key older / other-OS manifests in place (persisted by the next
            # save). Two spellings of one page: keep the newer entry.
            for k, entry in (raw.items() if isinstance(raw, dict) else ()):
                ck = _canonical_key(k)
                if ck != k:
                    self.migrated += 1
                prev = self.entries.get(ck)
                if prev is None or _entry_stamp(entry) >= _entry_stamp(prev):
                    self.entries[ck] = entry
        else:
            self.entries = {}

    def get(self, rel_src, lang):
        return self.entries.get(manifest_key(rel_src, lang))

    def set(self, rel_src, lang, entry):
        with self.lock:
            self.entries[manifest_key(rel_src, lang)] = entry

    def prune(self, valid_keys):
        """Drop entries whose source page or language no longer exists.
        *valid_keys* are '<rel_src>|<lang>' in any separator form.
        Returns the number removed."""
        valid_keys = {_canonical_key(k) for k in valid_keys}
        with self.lock:
            dead = [k for k in self.entries if k not in valid_keys]
            for k in dead:
                del self.entries[k]
            return len(dead)

    def save(self):
        with self.lock:
            write_state(self.path, {"version": 1, "saved_at": now_iso(),
                                    "entries": self.entries})
            pending = self._read_journal()
            if pending:
                self._write_journal({k: v for k, v in pending.items()
                                     if self.entries.get(k) != v})

    # ---- copies written but not yet recorded
    # A copy is written first and recorded after. A process killed in between
    # (a scheduler's hard timeout) would leave the tool's own text looking
    # like a person's edit: protected, and never updated again. So the record
    # is noted here BEFORE the copy is written, and taken over later only when
    # the file is byte for byte what was about to be written.
    def _read_journal(self):
        try:
            with open(self.journal, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            return {}
        return d if isinstance(d, dict) else {}

    def _write_journal(self, d):
        if d:
            write_atomic(self.journal, json.dumps(d, indent=1, sort_keys=True), mode=0o600)
        else:
            with contextlib.suppress(OSError):
                os.remove(self.journal)

    def intend(self, rel_src, lang, entry):
        """Call before writing the copy that `entry` describes."""
        with self.lock:
            d = self._read_journal()
            d[manifest_key(rel_src, lang)] = entry
            self._write_journal(d)

    def recover(self, site, writer=False):
        """Take over the records of copies a stopped run wrote. A file that
        was changed since is left alone. `writer`: the caller holds the site
        lock, so whatever cannot be taken over is dead and is dropped.
        -> number taken over."""
        n = 0
        with self.lock:
            d = self._read_journal()
            keep = {}
            for k, entry in d.items():
                if not isinstance(entry, dict) or self.entries.get(k) == entry:
                    continue
                rel, _, lang = k.rpartition("|")
                out = os.path.join(site.root, entry.get("out") or sibling_path(rel, lang))
                try:
                    same = sha256_text(read_text(out)) == entry.get("out_sha")
                except (OSError, UnicodeDecodeError):
                    same = False
                if same and _entry_stamp(entry) >= _entry_stamp(self.entries.get(k) or {}):
                    self.entries[k] = entry
                    keep[k] = entry
                    n += 1
            if writer and d:
                self._write_journal(keep)
        return n


def _entry_stamp(entry):
    return str(entry.get("translated_at") or "") if isinstance(entry, dict) else ""


def load_manifest(site, writer=False):
    """The site's manifest, including copies a stopped run wrote but never
    recorded. `writer`: under the site lock; the recovery is saved."""
    manifest = Manifest(site.name)
    n = manifest.recover(site, writer)
    if n and writer:
        print(f"recovered the record of {n} cop{'y' if n == 1 else 'ies'} a stopped "
              "run had written", file=sys.stderr)
        manifest.save()
    return manifest


# --------------------------------------------------------------- discovery
LANG_SUFFIX_RE = re.compile(r"\.([a-z]{2}(?:-[A-Za-z]{2})?)\.(md|html)$")


def discover_sources(site):
    """EN source files (relative to site root), skipping language siblings."""
    out = []
    for d in site.content_dirs:
        full = os.path.join(site.root, d)
        if not os.path.isdir(full):
            continue
        for fn in sorted(os.listdir(full)):
            if not fn.endswith((".md", ".html")) or LANG_SUFFIX_RE.search(fn):
                continue
            if _opts_out(os.path.join(full, fn)):
                continue
            out.append(site_rel(posixpath.join(d, fn)))
    return out


# Frontmatter opt-out. A page whose prose lives in a bespoke TEMPLATE rather
# than in its markdown body cannot be translated by translating the body: the
# sibling comes back with a translated title above an entirely English page,
# published under a foreign lang tag. Such a page declares `en_only: true`
# (the site generator reads the same key) and is skipped here.
_OPT_OUT_KEYS = ("en_only", "translate")

def _opts_out(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            if fh.readline().strip() != "---":
                return False
            for line in fh:
                if line.strip() == "---":
                    return False
                k, _, v = line.partition(":")
                k, v = k.strip(), v.strip().lower()
                if k == "en_only" and v in ("true", "yes"):
                    return True
                if k == "translate" and v in ("false", "no"):
                    return True
    except OSError:
        return False
    return False


def sibling_path(rel_src, lang):
    stem, ext = os.path.splitext(rel_src)
    return f"{stem}.{lang}{ext}"


def classify(site, manifest, rel_src, lang):
    """-> (state, detail). States: MISSING, STALE, EDITED, EDITED+STALE,
    UNTRACKED, CURRENT, DRIFT."""
    src_abs = os.path.join(site.root, rel_src)
    out_rel = sibling_path(rel_src, lang)
    out_abs = os.path.join(site.root, out_rel)
    src_text = read_text(src_abs)
    src_sha = sha256_text(src_text)
    entry = manifest.get(rel_src, lang)
    if not os.path.isfile(out_abs):
        return "MISSING", src_sha
    if entry is None:
        return "UNTRACKED", src_sha
    out_sha = sha256_text(read_text(out_abs))
    # `hand`: a sibling made by hand and recorded by `baseline --untracked-from`
    # -- protected like a hand edit from the first day.
    edited = out_sha != entry.get("out_sha") or bool(entry.get("hand"))
    # `attention`: this page was written with a number of its English still
    # missing (see _cmd_run). It is not current, whatever the hashes say.
    stale = src_sha != entry.get("src_sha") or bool(entry.get("attention"))
    # a copy that lacks a glossary term of its English (or the fixed form):
    # stale like an English edit. A copy that already carries the terms is not.
    if not stale and site.glossary and gl_lacks(
            site, glossary_view(site, src_text), glossary_view(site, read_text(out_abs)),
            lang):
        stale = True
    # Both at once is its own state: returning EDITED here first would mean
    # the STALE branch below is never reached, and `status` (and `report`)
    # would call pairs current that are hand-edited AND out of date.
    if edited and stale:
        return "EDITED+STALE", src_sha
    if edited:
        return "EDITED", src_sha          # human touched the sibling: protect it
    if stale:
        return "STALE", src_sha
    if entry.get("cfg") != site.cfg_hash():
        return "DRIFT", src_sha           # informational only
    return "CURRENT", src_sha


def scan_site(site, manifest):
    rows = {}
    for rel_src in discover_sources(site):
        for lang in site.languages:
            state, src_sha = classify(site, manifest, rel_src, lang)
            rows[(rel_src, lang)] = (state, src_sha)
    return rows


# --------------------------------------------------------------- rig client
# Holder name of the lease TransForge takes on its pinned cards. Its family
# (the text before the first "-" or ":") is "transforge": never "crucibleforge"
# or "benchmark", so no benchmark tool counts it as its own and none of its
# gates mistakes it for a benchmark lease.
TF_LEASE_HOLDER = "transforge-run"
TF_LEASE_TTL_S = 600
PINNED_AUTO_MAX_SLOTS = 8   # `concurrency = "auto"` on pinned cards: try this many slots, then fewer


def _install_sigterm_exit():
    """SIGTERM -> normal interpreter exit, so atexit releases the lease."""
    try:
        if signal.getsignal(signal.SIGTERM) == signal.SIG_DFL:
            signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    except ValueError:
        pass                          # not the main thread


def _holder_family(holder):
    return re.split(r"[-:]", str(holder or ""), maxsplit=1)[0].strip().lower()


def _lease_ident(lease):
    for k in ("lease_id", "id"):
        if isinstance(lease, dict) and lease.get(k):
            return str(lease[k])
    return None


class Rig:
    def __init__(self, site):
        self.base = site.endpoint.rstrip("/")
        self.site = site
        self._lease_id = None
        self._active = None           # the placement option this run settled on
        self.served = False           # a model call has been answered
        self.forbidden = 0            # 403 answers to model calls
        self.hold_until = None        # time.monotonic() at which a hold is no longer waited out
        self.waiting = set()          # threads whose last answer was "wait"
        self.held_s = 0.0             # time this run has spent waiting (overlaps count once)
        self._held_to = 0.0
        self._held_lock = threading.Lock()
        self._said_hold = None

    def _req(self, method, path, body=None, need_key=False, timeout=30):
        headers = {"Content-Type": "application/json"}
        if not self.site.openai:
            headers["X-SF-Client"] = SF_CLIENT
        key = self.api_key()
        if key:
            headers["Authorization"] = "Bearer " + key
        elif need_key:
            raise RuntimeError(
                f"no StudioForge API key — export ${API_KEY_ENV} in the "
                "environment (or set `api_key_env` / `api_key` in the config); "
                "model load/unload calls need one")
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data,
                                     headers=headers, method=method)
        with _urlopen(req, timeout=timeout) as r:
            data = r.read(MAX_REPLY_BYTES + 1)     # bounded
            if len(data) > MAX_REPLY_BYTES:
                raise ValueError("the server's reply is larger than 8 MB")
            raw = data.decode("utf-8")
            return json.loads(raw) if raw else {}

    def answered(self):
        """This thread's request got through: it is no longer held."""
        self.waiting.discard(threading.get_ident())

    def was_held(self):
        """Is a hold, not the work, what used up this run's time?"""
        return bool(self.waiting) or self.held_s > HOLD_GRACE_S

    def wait_out_hold(self, code, retry, since):
        """Sleep before the same request is sent again, or raise RigHeld when
        the time for waiting is used up: shortly after `hold_until` (the end of
        the run's --stop-after; one moment for the whole run, however many holds
        it meets), or without one HOLD_WAIT_S after `since`, when this request
        first met the hold."""
        said = f"the server is holding this work back for {HOLD_HOLDER} [{code}]"
        now = time.monotonic()
        limit = (since + HOLD_WAIT_S if self.hold_until is None
                 else self.hold_until + HOLD_GRACE_S)
        self.waiting.add(threading.get_ident())
        if code in MOVED_CODES or now >= limit:
            raise RigHeld(said, code, retry)
        if self._said_hold is None or now - self._said_hold >= HOLD_WAIT_S:
            self._said_hold = now
            print(f"waiting: {said}, for at most {max(1, round((limit - now) / 60))} min",
                  file=sys.stderr)
        self.touch_lease()            # a long wait must not let our own lease lapse
        time.sleep(min(max(float(retry or 10), 1.0), 60.0, max(limit - now, 1.0)))
        with self._held_lock:
            end = time.monotonic()
            self.held_s += max(0.0, end - max(now, self._held_to))
            self._held_to = max(self._held_to, end)

    def api_key(self):
        """The StudioForge bearer key, or "" (see API_KEY_ENV above)."""
        return self._resolve_key()[0]

    def api_key_source(self):
        """Where the key came from, for display ("env TRANSFORGE_LLM_API_KEY",
        "config", or "" when unset). Never the key itself."""
        return self._resolve_key()[1]

    def api_key_names(self):
        """The environment variable names tried for this site, in order."""
        # The rig's env keys are never offered to a cloud endpoint.
        names = [getattr(self.site, "api_key_env", "")]
        if not self.site.openai:
            names += [API_KEY_ENV, API_KEY_ENV_FALLBACK]
        return [n for n in names if n]

    def _resolve_key(self):
        names = self.api_key_names()
        for n in names:
            v = os.environ.get(n, "").strip()
            if v:
                return v, f"env {n}"
        for n in names:
            v, path = env_file_value(getattr(self.site, "env_files", None), n)
            if v:
                return v, f"{n} in {path}"
        v = str(getattr(self.site, "api_key", "") or "").strip()
        return (v, "config") if v else ("", "")

    def models(self):
        return self._req("GET", "/v1/models").get("data", [])

    def status(self):
        if self.site.openai:
            return {}                 # no rig, nothing loaded
        return self._req("GET", "/api/status")

    def leases(self):
        """The active lease list.

        FAILS CLOSED when StudioForge refuses the read (HTTP 401/403): the
        lease list is how a run learns a benchmark owns the GPUs, so an auth
        refusal must stop the run (RigAuthError), never read as "no lease".
        A redirect (3xx, not followed -- see _RefuseRedirect) fails closed
        too: it is how an auth proxy in front of StudioForge says "log in".

        Deliberately still fail-OPEN for everything else -- an unreachable
        StudioForge (connection refused, DNS, timeout), a server that has no
        /api/leases (404) or answers 5xx: there is then no gate to consult, and
        the very next call (models()/chat) fails with the real error (exit 4).

        A 200 that is not a lease list (non-JSON, not an object, or no list
        under `leases` -- LM Studio and other servers answer unknown routes
        with 200 and a JSON error object) also reads as "no lease", but is
        announced: ONE warning per process on stderr.
        """
        try:
            data = self._req("GET", "/api/leases", timeout=8)
            if isinstance(data, dict) and isinstance(data.get("leases"), list):
                return data["leases"]
            _warn_no_lease_list(self.base)
            return []
        except urllib.error.HTTPError as e:
            e.close()
            if e.code in (401, 403):
                raise RigAuthError(
                    f"StudioForge refused the lease list (HTTP {e.code}): "
                    "cannot tell whether a benchmark holds the GPUs, so not "
                    f"proceeding. Set ${API_KEY_ENV} (or `api_key_env` / "
                    "`api_key` in the config) to a valid StudioForge key.")
            if 300 <= e.code < 400:
                raise RigAuthError(
                    f"the lease list answered with a redirect (HTTP {e.code} "
                    f"{e.reason}): cannot tell whether a benchmark holds the "
                    "GPUs, so not proceeding.")
            return []
        except ValueError:     # 200 with a body that is not JSON
            _warn_no_lease_list(self.base)
            return []
        except Exception:
            return []      # unreachable / no such endpoint: documented above

    def bench_lease(self):
        if self.site.openai:
            return None               # a cloud API has no GPU lease book
        for l in self.leases():
            if _is_bench_lease(l):
                return l
        return None

    # ---- pinned devices (config `devices`) ---------------------------------
    @property
    def options(self):
        """The placement options in order, or None when unpinned."""
        if self.site.openai:
            return None
        return getattr(self.site, "device_options", None) or (
            [list(self.site.devices)] if self.site.devices else None)

    @property
    def pinned(self):
        """The cards this run is (or may be) on: the option it settled on,
        else every card any option names. None when unpinned."""
        if not self.options:
            return None
        return list(self._active) if self._active else self.site.devices

    @staticmethod
    def _covers(lease, cards):
        """True when a lease record touches one of `cards`. A record that does
        not say which cards it holds is assumed to cover them (fail closed)."""
        devs = lease.get("devices") if isinstance(lease, dict) else None
        if not isinstance(devs, list):
            return True
        try:
            return bool(set(int(d) for d in devs) & set(cards))
        except (TypeError, ValueError):
            return True

    def _covers_pinned(self, lease):
        return self._covers(lease, self.pinned)

    def blocking_lease(self):
        """The lease that makes this run stand down, or None.

        Without `devices`: any benchmark lease (bench_lease(), as always).
        With `devices`: once the run has settled on an option, any lease that
        is not its own on those cards. Before that: a lease only blocks when
        EVERY option is covered by one (then the first option's is returned).
        A lease on other cards never blocks."""
        if not self.options:
            return self.bench_lease()
        others = []
        for l in self.leases():
            if self._lease_id and _lease_ident(l) == self._lease_id:
                self.touch_lease()
            else:
                others.append(l)
        if self._active:
            return next((l for l in others if self._covers(l, self._active)), None)
        first = None
        for opt in self.options:
            cover = next((l for l in others if self._covers(l, opt)), None)
            if cover is None:
                return None
            first = first or cover
        return first

    def take_lease(self, skip=()):
        """Lease the first placement option that can be had (in config order,
        leaving out `skip`) under TF_LEASE_HOLDER so nobody plans onto those
        cards mid-run, and settle on it. Released by release_lease() (also at
        exit and on SIGTERM). Never forced. When no option can be leased the
        run stands down (exit 6); a key without lease rights runs on without
        a lease, on the first option no known lease covers."""
        if self._lease_id or not self.options:
            return
        todo = [o for o in self.options if o not in list(skip)]
        if not todo:
            raise RuntimeError("no placement option left to try")
        blocker = since = None
        queue = list(todo)
        busy = None                   # (code, retry) of an option on hold this round
        while queue or busy:
            if not queue:             # every option was tried: wait, then all again
                since = time.monotonic() if since is None else since
                self.wait_out_hold(*busy, since)
                queue, busy, blocker = list(todo), None, None
            opt = queue.pop(0)
            body = {"devices": list(opt), "model_ids": [self.site.model],
                    "holder": TF_LEASE_HOLDER, "reason": "transforge site translation",
                    "idle_ttl_s": TF_LEASE_TTL_S, "priority": self.site.priority,
                    "force": False}
            try:
                data = self._req("POST", "/api/leases", body=body, need_key=True,
                                 timeout=600)
            except urllib.error.HTTPError as e:
                if e.code in (403, 404, 405):
                    self.answered()
                    e.close()
                    print(f"warning: could not take a GPU lease (HTTP {e.code}); "
                          "running pinned without one", file=sys.stderr)
                    known = self.leases()
                    self._active = next(
                        (o for o in todo if not any(self._covers(l, o) for l in known)),
                        todo[0])
                    return
                if e.code == 401:
                    raise
                code, retry, lease, body_txt = sf_error(e)
                if code in HOLD_CODES + MOVED_CODES:
                    busy = busy or (code, retry)
                    continue              # not free now: another option may be
                if e.code == 409 or code in ("gpu_leased", "lease_conflict", "lease_vacating"):
                    blocker = blocker or (lease or {}).get("holder") or "another holder"
                    continue              # this option is taken: try the next one
                raise RuntimeError(f"lease failed: HTTP {e.code} [{code or '-'}]: {body_txt}")
            lid = _lease_ident(data) or _lease_ident((data or {}).get("lease"))
            if not lid:
                raise RuntimeError("lease created but the reply carries no lease id")
            self._lease_id = lid
            self._active = list(opt)
            self.answered()
            atexit.register(self.release_lease)
            _install_sigterm_exit()
            return
        print(f"rig leased by '{blocker}' — backing off", file=sys.stderr)
        sys.exit(6)

    def _past_holds(self, send):
        """send(), again after every hold; any other refusal is raised."""
        since = None
        while True:
            try:
                out = send()
                self.answered()
                return out
            except urllib.error.HTTPError as e:
                if e.code != 503:
                    raise
                code, retry, _, _ = sf_error(e)
                if code not in HOLD_CODES + MOVED_CODES:
                    raise
                since = time.monotonic() if since is None else since
                self.wait_out_hold(code, retry, since)

    def touch_lease(self):
        if not self._lease_id:
            return
        try:
            self._req("POST", f"/api/leases/{urllib.parse.quote(self._lease_id, safe='')}/touch",
                      body={}, need_key=True, timeout=15)
        except Exception:
            pass                      # best effort: the TTL is the backstop

    def release_lease(self):
        """Idempotent; never raises (runs from atexit and signal paths)."""
        lid, self._lease_id = self._lease_id, None
        if not lid:
            return
        try:
            self._req("DELETE", f"/api/leases/{urllib.parse.quote(lid, safe='')}",
                      need_key=True, timeout=30)
        except Exception as e:
            print(f"warning: could not release GPU lease {lid}: {e}", file=sys.stderr)

    def loaded_row(self, model_id):
        for row in self.status().get("loaded", []):
            if row.get("model_id") == model_id or row.get("id") == model_id:
                return row
        return None

    def live_parallel(self, model_id):
        row = self.loaded_row(model_id)
        if not row:
            return 0
        plan = row.get("plan") or {}
        return max(0, int(plan.get("parallel") or 0))

    def unload(self, model_id):
        self._past_holds(lambda: self._req(
            "POST", f"/api/models/{urllib.parse.quote(model_id, safe='')}/unload",
            body={}, need_key=True, timeout=120))

    def load_recommended(self, model_id, ctx_size, priority):
        return self._req(
            "POST",
            f"/api/models/{urllib.parse.quote(model_id, safe='')}/load-recommended",
            body={"ctx_size": ctx_size, "priority": priority}, need_key=True, timeout=600)

    def load_on_devices(self, model_id, ctx_size, priority, devices, max_slots):
        """Load onto EXACTLY `devices` (POST /api/models/{id}/load, `devices` =
        a one-shot placement) with the most slots that fit, `max_slots` down to
        1. A 507 means that slot count does not fit: try one fewer. Any other
        refusal is raised as is. Never places the model on another card
        (`allowed_devices` is not used: it can only narrow the model's saved
        setting, which may exclude the pinned card)."""
        path = f"/api/models/{urllib.parse.quote(model_id, safe='')}/load"
        last = None
        for n in range(max(1, int(max_slots)), 0, -1):
            body = {"ctx_size": int(ctx_size), "parallel": n, "priority": priority,
                    "devices": [int(d) for d in devices]}
            try:
                self._req("POST", path, body=body, need_key=True, timeout=600)
                return n
            except urllib.error.HTTPError as e:
                e.sf = sf_error(e)        # the body reads only once: kept for the caller
                code = e.sf[0]
                if e.code == 507 and code not in ("gpu_leased", "allowed_devices_unavailable"):
                    last = e
                    continue
                raise
        raise last

    def wait_ready(self, model_id, timeout_s=900):
        t0 = time.time()
        while time.time() - t0 < timeout_s:
            row = self.loaded_row(model_id)
            if row and row.get("state") == "ready":
                return row
            time.sleep(3)
        raise RuntimeError(f"model not ready after {timeout_s}s: {model_id}")

    def key_refused(self):
        """Does a harmless authenticated read refuse the key too? A 403 alone
        can be the service refusing one input."""
        path = "/v1/models" if self.site.openai else "/api/leases"
        status = _probe_key(self.base + path, self.api_key())[0]
        self.forbidden += 1
        # where the list is public it proves nothing: then a key that has
        # never had an answer and keeps getting 403 counts as refused
        return status == "refused" or (status == "unproven" and not self.served
                                       and self.forbidden >= 3)

    def chat(self, messages, max_tokens, temperature):
        payload = {"model": self.site.model, "messages": messages,
                   "max_tokens": max_tokens, "temperature": temperature}
        if self.site.openai:
            # Cloud API: only the standard fields plus whatever the site
            # config explicitly lists in extra_params.
            payload.update(self.site.extra_params or {})
        else:
            self._rig_params(payload)
        return self._chat(payload)

    def _rig_params(self, payload):
        # Admission tier for THIS request (D48: 1 chat / 2 agent / 3
        # background; anything else is a 400). The load was already tiered via
        # load-recommended; without this key every request competed at default
        # admission, which for the rig's largest background consumer defeated
        # the point of priority 3.
        if self.site.priority in (1, 2, 3):
            payload["priority"] = int(self.site.priority)
        if self.site.disable_thinking:
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        payload.update(self.site.extra_params or {})

    def _chat(self, payload):
        last_err, held_since, attempt = None, None, -1
        while attempt < 2:
            attempt += 1
            try:
                data = self._req("POST", "/v1/chat/completions", body=payload,
                                 timeout=self.site.api_timeout)
                served = data.get("model", "")
                if served and self.site.model not in (served,) and \
                        not served.endswith(self.site.model.split("/")[-1]):
                    raise RuntimeError(
                        f"wrong model served: asked {self.site.model!r}, got {served!r}")
                msg = data["choices"][0]["message"]
                self.served = True            # the key got a real answer
                self.answered()
                msg["content"] = re.sub(r"<think>.*?</think>", "",
                                        msg.get("content") or "", flags=re.DOTALL).strip()
                return data
            except urllib.error.HTTPError as e:
                if e.code == 402 and self.site.openai:
                    e.close()
                    raise QuotaExhausted(
                        f"HTTP 402 from {self.base}: the plan's usage window is "
                        "exhausted (5-hour/weekly limit). Not retrying; run again "
                        "after the window resets.")
                code, retry, lease, body = sf_error(e)
                if e.code == 401 or e.code == 403 and self.key_refused():
                    raise RigAuthError(f"HTTP {e.code} from {self.base}: "
                                       + key_problem(self.site))
                last_err = f"HTTP {e.code} [{code or '-'}]: {body[:300]!r}"
                if code == "gpu_leased":
                    # Somebody's lease covers the card: not a retry, a hand-off
                    # to the lease gate (benchmark => the run stands down).
                    raise RigLeased(last_err, lease, retry)
                if code in HOLD_CODES + MOVED_CODES and not self.site.openai:
                    # not a failed try: more urgent work is loading, or the
                    # model is busy. Wait as long as the run may, then defer.
                    held_since = time.monotonic() if held_since is None else held_since
                    self.wait_out_hold(code, retry, held_since)
                    attempt -= 1
                    continue
                self.answered()                  # something else than "wait"
                if code in ("insufficient_vram", "allowed_devices_unavailable",
                            "context_exceeded", "model_not_found"):
                    raise RuntimeError(last_err)     # retrying cannot change it
                if e.code in (429, 500, 502, 503, 504) and attempt < 2:
                    # overloaded: the server says how long, capped so a
                    # worker never sleeps through the whole run.
                    time.sleep(min(float(retry), 60.0) if retry else 6 * (attempt + 1))
                    continue
                if e.code in (429, 502, 503, 504):
                    raise ServerDown(last_err)
                raise RuntimeError(last_err)
            except RuntimeError:
                raise
            except Exception as e:
                last_err = f"{e.__class__.__name__}: {e}"[:300]
                if attempt < 2:
                    time.sleep(6 * (attempt + 1))
                    continue
                raise ServerDown(last_err)
        raise RuntimeError(last_err)


def _gate_lease(site, rig):
    """The lease that makes a run stand down. Unpinned: a benchmark lease on
    the rig. Pinned (`devices`): any lease on the pinned cards."""
    return rig.blocking_lease() if site.devices else rig.bench_lease()


def warmup(site, rig, quiet=False):
    """Ensure the configured model is resident on a sane plan. Returns worker
    count. Never displaces a busy/pinned resident; backs off for bench leases.
    On the `openai` backend: only check the model is offered, then return the
    configured integer concurrency (no lease, no load)."""
    if site.openai:
        ids = [m.get("id") for m in rig.models()]
        if ids and site.model not in ids:
            print(f"model not offered by {site.endpoint}: {site.model}",
                  file=sys.stderr)
            sys.exit(5)
        return max(1, int(site.concurrency))
    lease = _gate_lease(site, rig)
    if lease:
        print(f"rig leased by '{lease.get('holder')}' — backing off", file=sys.stderr)
        sys.exit(6)
    ids = [m.get("id") for m in rig.models()]
    if site.model not in ids:
        near = [i for i in ids if site.model.split("/")[-1].lower() in i.lower()] or \
               [i for i in ids if site.model.split("/")[0].lower() in i.lower()]
        hint = f" nearest: {near[:3]}" if near else ""
        print(f"model not on rig: {site.model}{hint}", file=sys.stderr)
        sys.exit(5)
    if site.devices:
        return _warmup_pinned(site, rig, quiet)
    par = rig.live_parallel(site.model)
    desired_min = 2 if site.concurrency == "auto" else 1
    if par >= desired_min:
        row = rig.loaded_row(site.model)
        if not row or row.get("state") != "ready":
            rig.wait_ready(site.model)
        if not quiet:
            plan = (rig.loaded_row(site.model) or {}).get("plan") or {}
            print(f"model resident: parallel={plan.get('parallel')} "
                  f"ctx/slot={plan.get('ctx_per_slot') or plan.get('ctx_size')}")
        return workers_for(site, rig)
    # not loaded, or resident on a degenerate plan (e.g. a leftover JIT load:
    # load-recommended would return the existing plan unchanged, so unload first)
    if not rig.api_key():
        if par > 0:
            print("warning: model resident with parallel=1 and no API key to "
                  "re-plan; running serial", file=sys.stderr)
            return 1
        print("warning: no API key available — first request will JIT-load "
              "(slow, planner-default plan)", file=sys.stderr)
        return 1
    if par > 0:
        if not quiet:
            print(f"re-planning: unloading degenerate resident (parallel={par})")
        rig.unload(site.model)
    if not quiet:
        print(f"loading {site.model} at ctx/slot={site.ctx_per_slot} (priority {site.priority})")
    _load_with_retries(rig, lambda: rig.load_recommended(
        site.model, site.ctx_per_slot, site.priority))
    rig.wait_ready(site.model)
    return workers_for(site, rig)


class LoadDoesNotFit(RuntimeError):
    """The model cannot be placed on the cards asked for (not a lease, not a
    hold): with several placement options the next one is tried."""


def _load_with_retries(rig, load):
    """Run `load()` (one load call), waiting out 503/507 refusals; a hold for
    more urgent work costs no try (Rig.wait_out_hold). A benchmark lease on the
    card = stand down (exit 6)."""
    held_since, attempt = None, -1
    while attempt < 5:
        attempt += 1
        try:
            load()
            if held_since is not None:
                rig.answered()
            break
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise     # credentials: the caller prints the hint, exit 2
            code, retry, lease, body = getattr(e, "sf", None) or sf_error(e)
            if code in HOLD_CODES + MOVED_CODES:
                held_since = time.monotonic() if held_since is None else held_since
                rig.wait_out_hold(code, retry, held_since)
                attempt -= 1
                continue
            if code == "gpu_leased":
                # A benchmark lease means stand down (exit 6, same as the
                # lease gate above); any other holder is waited for by
                # retry_after_s, never poked blindly.
                if _is_bench_lease(lease or {}) or getattr(rig, "pinned", None):
                    print(f"rig leased by '{(lease or {}).get('holder')}' "
                          f"[{(lease or {}).get('kind')}] — backing off", file=sys.stderr)
                    sys.exit(6)
                if attempt < 5:
                    time.sleep(max(2.0, min(float(retry or 60), 60.0)))
                    continue
                raise RuntimeError(f"load failed: HTTP {e.code} [{code}]: {body}")
            if code in ("insufficient_vram", "allowed_devices_unavailable"):
                raise LoadDoesNotFit(f"load failed: HTTP {e.code} [{code}]: {body}")
            if e.code in (503, 507) and retry and attempt < 5:
                time.sleep(max(2.0, min(float(retry), 60.0)))
                continue
            if e.code == 507:
                raise LoadDoesNotFit(f"load failed: HTTP {e.code} [{code or '-'}]: {body}")
            raise RuntimeError(f"load failed: HTTP {e.code} [{code or '-'}]: {body}")
    return


def _warmup_pinned(site, rig, quiet):
    """warmup() when `devices` is set: lease a placement option, then load the
    model onto exactly those cards. With several options (`devices = [2, 3]`)
    the first one that can be leased AND holds the model is used; an option
    whose card is taken or too small is passed over, never forced."""
    if not rig.api_key():
        raise RuntimeError("`devices` is set but there is no StudioForge API key "
                           "to place the model with")
    tried = []
    while True:
        rig.take_lease(skip=tried)        # exit 6 when no option can be leased
        try:
            return _warmup_on(site, rig, quiet)
        except LoadDoesNotFit as e:
            tried.append(list(rig._active or []))
            if all(o in tried for o in rig.options):
                raise
            print(f"model does not fit on GPU {tried[-1]} ({str(e)[:80]}); "
                  "trying the next placement option", file=sys.stderr)
            rig.release_lease()
            rig._active = None


def _warmup_on(site, rig, quiet):
    """Load onto the option the rig settled on (rig._active)."""
    pins = set(rig._active or site.devices)
    row = rig.loaded_row(site.model)
    plan = (row or {}).get("plan") or {}
    on = {int(d) for d in (plan.get("devices") or [])}
    ctx = int(plan.get("ctx_per_slot") or plan.get("ctx_size") or 0)
    if (row and on and on <= pins and int(plan.get("parallel") or 0) >= 1
            and (not ctx or ctx >= int(site.ctx_per_slot))):
        if row.get("state") != "ready":
            rig.wait_ready(site.model)
    else:
        if row:
            if not quiet:
                print(f"re-planning: {site.model} is resident on GPU {sorted(on) or '?'}, "
                      f"outside the pinned GPU {sorted(pins)}; unloading it")
            rig.unload(site.model)
        if not quiet:
            print(f"loading {site.model} on GPU {sorted(pins)} only at "
                  f"ctx/slot={site.ctx_per_slot} (priority {site.priority})")
        cap = PINNED_AUTO_MAX_SLOTS if site.concurrency == "auto" else int(site.concurrency)
        _load_with_retries(rig, lambda: rig.load_on_devices(
            site.model, site.ctx_per_slot, site.priority, sorted(pins), cap))
        rig.wait_ready(site.model)
    live = (rig.loaded_row(site.model) or {}).get("plan") or {}
    got = {int(d) for d in (live.get("devices") or [])}
    if got and not got <= pins:
        raise RuntimeError(f"{site.model} is serving on GPU {sorted(got)}, outside the "
                           f"pinned GPU {sorted(pins)}; refusing to run")
    workers = workers_for(site, rig)
    print(f"pinned to GPU {sorted(pins)}: {live.get('parallel') or workers} slot(s), "
          f"ctx/slot={live.get('ctx_per_slot') or live.get('ctx_size')}")
    return workers


def workers_for(site, rig):
    if site.openai:
        return max(1, int(site.concurrency))
    par = max(1, rig.live_parallel(site.model))
    if site.concurrency == "auto":
        return par
    return max(1, min(int(site.concurrency), par))


# -------------------------------------------------------------- translation
class Translator:
    def __init__(self, site, rig):
        self.site = site
        self.rig = rig
        # per document (reset by translate_document_checked):
        self.number_losses = []   # [{"src": English part, "lost": [...], "kept_previous": bool}]
        self.fm_behind = {}       # {pointer: hash}: own frontmatter text whose English changed
        self.new_parts = []       # [(English part, its fresh translation)]
        self.new_fields = []      # [(English field text, its fresh translation)]

    # ---- prompts
    # Terms the recovery ladder has taken away from this page's prompts: a
    # glossary entry the model INJECTED (0 -> n) although the source never
    # mentions it. Set per-Translator, never per-site: the glossary itself is
    # config and is not rewritten by a failing page.
    exclude_terms = ()

    def _terms_for(self, text):
        """Glossary terms to hand the model for THIS segment only -- scoped to
        the ones that actually occur in `text` (same word-boundary matcher
        verify_structure uses to police the output, see _term_re below).
        Sending the WHOLE no_translate list on every call, regardless of
        whether a term appears on the page, is what let Hy-MT2 (a pure-MT
        model that treats every context token as material) invent "AcmeBot"
        in German prose for a page that never mentions it -- confirmed 2026-09-07
        via glossary_deltas() on the failing run (0 -> 1). Scoping to
        page-actual terms removes the temptation and shrinks the prompt."""
        if not self.site.no_translate or not text:
            return ""
        terms = [t for t in self.site.no_translate
                 if t not in self.exclude_terms and _term_re(t).search(text)]
        return ", ".join(terms) if terms else ""

    def _style(self, lang):
        return self.site.style.get(lang, "")

    def fm_prompt(self, keys, lang, source_text):
        s = self.site
        p = (f"You translate the YAML frontmatter of a web page from English into "
             f"{s.lang_name(lang)}.\n")
        if s.site_description:
            p += f"Site context: {s.site_description}\n"
        p += ("Translate ONLY these fields, keeping their exact names: "
              + ", ".join(keys) + ".\nRules:\n"
              "- Scalar fields: natural, fluent translation.\n"
              "- Array fields: translate every string, keep the SAME number of "
              "items in the SAME order.\n")
        terms = self._terms_for(source_text)
        if terms:
            p += (f"- Keep these brand/technical terms exactly as written: "
                  f"{terms}. Also keep code fragments, file paths and "
                  "commands as-is.\n")
        if self._style(lang):
            p += f"- Language conventions: {self._style(lang)}\n"
        p += ("- Do NOT add any keys.\n"
              "Respond with ONLY a valid JSON object containing exactly those "
              "keys. No markdown fences, no commentary.")
        return p

    @staticmethod
    def _numbers_rule(numbers):
        """One sentence naming the exact numbers a segment must carry (the
        repair rung of the number check), or ""."""
        if not numbers:
            return ""
        return ("Every number of the source must appear in the translation with "
                "the same value, and no unit may be converted. The numbers are: "
                + ", ".join(list(numbers)[:40]) + ".")

    def body_prompt(self, lang, source_text, numbers=None):
        s = self.site
        name = s.lang_name(lang)
        if s.prompt_template == "hunyuan-mt":
            p = (f"Translate the following segment into {name}, without additional "
                 "explanation. The segment is HTML: translate only human-readable "
                 "text; copy every tag, attribute, URL, path and all code inside "
                 "<code>/<pre> exactly as-is.")
            terms = self._terms_for(source_text)
            if terms:
                p += f" Keep these terms in English: {terms}."
            if numbers:
                p += " " + self._numbers_rule(numbers)
            if self._style(lang):
                p += f" {self._style(lang)}"
            return p
        p = (f"You are a professional translator localizing a web page from English "
             f"into {name}.\n")
        if s.site_description:
            p += f"Site context: {s.site_description}\n"
        p += (
            "The input is HTML. Translate ALL human-readable text into natural, "
            f"fluent {name} while preserving the exact HTML structure.\n\n"
            "STRICT RULES:\n"
            "1. Translate visible text: paragraphs, headings, list items, table "
            "text, <strong>/<em> content, figure aria-label attributes, img alt "
            "attributes, and text inside SVG <text> elements.\n"
            "2. NEVER change tag names or attribute names. Copy every attribute "
            "value that is a URL, path, class, id, or coordinate EXACTLY (href, "
            "src, class, id, width, height, viewBox, x, y, fill, stroke, "
            "font-size, d, etc.).\n"
            "3. Copy ALL content inside <code>...</code> and <pre><code>...</code>"
            "</pre> byte-for-byte, untranslated.\n")
        terms = self._terms_for(source_text)
        if terms:
            p += (f"4. Keep brand names, product names, commands, file paths and "
                  f"identifiers in English: {terms}.\n")
        p += (
            "5. Preserve blank lines between blocks and the section order. Keep "
            "the same number of headings, SVG blocks, tables, figures, images and "
            "code blocks as the source.\n"
            "6. Do NOT rewrite, add or remove any URL. EVERY <a> link and <img> "
            "in the source must appear in your output exactly once — never omit, "
            "merge, split, or reword any link.\n"
            "7. Output ONLY the translated HTML. No markdown fences, no "
            "commentary, no trailing notes.\n"
            f"8. Use natural {name} typography.")
        if self._style(lang):
            p += f"\n9. Language conventions: {self._style(lang)}"
        if numbers:
            p += "\n10. " + self._numbers_rule(numbers)
        return p

    # ---- frontmatter
    def _mt_text(self, text, lang, numbers=None):
        """Plain-text translation of one string via a pure-MT prompt (no JSON
        round-trip — MT specialists emit unescaped CJK quotes inside JSON)."""
        s = self.site
        prompt = (f"Translate the following segment into {s.lang_name(lang)}, "
                  "without additional explanation.")
        terms = self._terms_for(text)
        if terms:
            prompt += (f" Keep these terms exactly as written: {terms}. "
                       "Keep code fragments, file paths and commands as-is.")
        if numbers:
            prompt += " " + self._numbers_rule(numbers)
        if self._style(lang):
            prompt += f" {self._style(lang)}"
        prompt += "\n\n" + text
        messages = [{"role": "user", "content": prompt}]
        data = self.rig.chat(messages, s.max_tokens_fm, s.temperature)
        choice = data["choices"][0]
        out = choice["message"]["content"].strip()
        if choice.get("finish_reason") == "length" or not out:
            data = self.rig.chat(messages, s.max_tokens_fm_retry, s.temperature)
            out = data["choices"][0]["message"]["content"].strip()
        if not out:
            raise RuntimeError("empty frontmatter field translation")
        return out

    def _fm_field_text(self, value, lang):
        """One frontmatter field as plain text, numbers checked: a translation
        that lost a number gets one more request that names the numbers; the
        better of the two is returned and a remaining loss is recorded in
        number_losses (the caller decides what the page does about it)."""
        out = restore_link_targets(value, self._fm_field_once(value, lang))
        lost = number_deltas(value, out, lang)
        links_ok = sorted(attr_targets(value)) == sorted(attr_targets(out))
        if lost or not links_ok:
            need = [shown for shown, _ in number_requirements(value)]
            again = restore_link_targets(value, self._fm_field_once(value, lang, numbers=need))
            lost2 = number_deltas(value, again, lang)
            again_ok = sorted(attr_targets(value)) == sorted(attr_targets(again))
            if (again_ok and not links_ok) or (again_ok == links_ok and len(lost2) < len(lost)):
                out, lost, links_ok = again, lost2, again_ok
        if not links_ok:
            raise RuntimeError("frontmatter field lost or changed a link address: "
                               + value[:60])
        if lost:
            self.number_losses.append({"src": value, "lost": lost, "field": True,
                                       "kept_previous": False})
        else:
            self.new_fields.append((value, out))
        return out

    def _fm_field_once(self, value, lang, numbers=None):
        """One frontmatter field, glossary terms and comments protected: they
        are swapped for tokens before the model sees the text and put back
        after (see mask_glossary_text)."""
        masked, spans = mask_glossary_text(value, self.site.glossary, lang)
        out = self._fm_field_call(masked, lang, numbers)
        return restore_glossary_text(out, spans) if spans else out

    def _fm_field_call(self, value, lang, numbers=None):
        """One frontmatter field as plain text -- no JSON anywhere.

        The hunyuan-mt path has always translated frontmatter this way; the
        instruct template used a single JSON round-trip for the whole block.
        A chat model that emits one unescaped quote inside a long translated
        string then breaks json.loads() for EVERY field at once, so this is
        the recovery path that cannot fail that way."""
        s = self.site
        if s.prompt_template == "hunyuan-mt":
            return self._mt_text(value, lang, numbers) if numbers \
                else self._mt_text(value, lang)
        prompt = self.text_prompt(lang, value)
        if numbers:
            prompt += "\n" + self._numbers_rule(numbers)
        prompt += "\n\n" + value
        data = self.rig.chat([{"role": "user", "content": prompt}],
                              s.max_tokens_fm, s.temperature)
        choice = data["choices"][0]
        out = choice["message"]["content"].strip()
        if choice.get("finish_reason") == "length" or not out:
            data = self.rig.chat([{"role": "user", "content": prompt}],
                                  s.max_tokens_fm_retry, s.temperature)
            out = data["choices"][0]["message"]["content"].strip()
        if not out:
            raise RuntimeError("empty frontmatter field translation")
        return out

    def _fm_fieldwise(self, orig, keys, lang, prev=None, own=None):
        """Frontmatter translated one field (one list item) at a time.

        Item counts hold by construction, and no reply can be malformed.
        `orig` may carry kept (already translated) values for fields not in
        `keys`; they are merged through untouched."""
        translated = {}
        for k in keys:
            translated[k] = self._field_value(k, orig[k], lang, prev)
        merged = dict(orig)
        merged.update(translated)
        return yaml.safe_dump(self._keep_own(orig, merged, own), allow_unicode=True,
                              sort_keys=False, default_flow_style=False).strip()

    def _keep_own(self, en, merged, own):
        """`merged` with the copy's own frontmatter text kept (see
        merge_own_frontmatter). `own`: {"fm", "base", "flagged"} or None."""
        if not own or not isinstance(own.get("fm"), dict):
            return merged
        out, behind = merge_own_frontmatter(
            en, merged, own["fm"], own.get("base") or {},
            set(self.site.translate_fields), own.get("flagged"))
        self.fm_behind = behind
        return out

    def _field_value(self, key, v, lang, prev=None):
        """One field (a string or a list of strings) translated item by item.
        When a number is still missing after the corrective request and the
        sibling has a previous value for the field (`prev`), that value stays."""
        n0 = len(self.number_losses)
        if isinstance(v, str) and v.strip():
            out = self._fm_field_text(v, lang)
        elif isinstance(v, list):
            out = [self._fm_field_text(x, lang) if isinstance(x, str) and x.strip() else x
                   for x in v]
        else:
            return v
        if len(self.number_losses) > n0:
            lost = [d for e in self.number_losses[n0:] for d in e["lost"]]
            del self.number_losses[n0:]
            keep_old = bool(prev) and key in prev
            self.number_losses.append({"src": _field_text(v), "lost": lost, "field": key,
                                       "kept_previous": keep_old})
            if keep_old:
                return prev[key]
        return out

    def translate_frontmatter(self, fm_text, lang, keep=None, prev=None, own=None):
        """`keep`: {field: translated value} reused as-is (their English is
        unchanged since that translation); only the other fields are sent.
        `prev`: {field: the sibling's current value}, kept when the new
        translation of that field still loses a number (see _field_value).
        `own`: the copy's current frontmatter and what the English said when
        it was made; text in fields the tool does not translate is the copy's
        own and is kept (see merge_own_frontmatter). Without `own` (a new
        page) untranslated fields are the English page's."""
        s = self.site
        en = yaml.safe_load(fm_text)
        if not isinstance(en, dict):
            raise ValueError("frontmatter is not a mapping")
        keep = {k: v for k, v in (keep or {}).items() if k in en}
        keys = [k for k in s.translate_fields if k in en and k not in keep]
        orig = dict(en)
        orig.update(keep)
        if not keys:
            if not keep and not own:
                return fm_text.strip()
            return yaml.safe_dump(self._keep_own(orig, orig, own), allow_unicode=True,
                                  sort_keys=False, default_flow_style=False).strip()
        if s.prompt_template == "hunyuan-mt":
            # field-by-field plain text: item counts hold by construction
            return self._fm_fieldwise(orig, keys, lang, prev, own)
        sys_prompt = self.fm_prompt(keys, lang, fm_text)
        fm_text, gspans = mask_glossary_text(fm_text, s.glossary, lang)
        messages = [{"role": "system", "content": sys_prompt},
                    {"role": "user", "content": fm_text}]
        data = self.rig.chat(messages, s.max_tokens_fm, s.temperature)
        choice = data["choices"][0]
        raw = choice["message"]["content"].strip()
        if choice.get("finish_reason") == "length" or not raw:
            messages = messages + [
                {"role": "assistant", "content": raw or "(empty)"},
                {"role": "user", "content":
                 "Your previous output was cut off before any JSON was produced. "
                 "Re-translate the WHOLE frontmatter and respond with ONLY a valid "
                 "JSON object containing exactly the requested keys."}]
            data = self.rig.chat(messages, s.max_tokens_fm_retry, s.temperature)
            raw = data["choices"][0]["message"]["content"].strip()
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw).strip()
        try:
            translated = json.loads(raw)
        except json.JSONDecodeError as e:
            # CORRECTIVE retry: hand the model back its OWN broken reply AND
            # the exact spot that failed to parse. The old retry only said
            # "that was not valid JSON", which is the one thing a translation
            # model cannot act on -- so the page died on the second identical
            # failure.
            window = raw[max(0, e.pos - 200):e.pos + 200]
            data = self.rig.chat(
                [{"role": "system", "content": sys_prompt},
                 {"role": "user", "content": fm_text},
                 {"role": "assistant", "content": raw or "(empty)"},
                 {"role": "user", "content":
                  "That JSON was invalid: " + str(e) + ". The text around the "
                  "error was:\n" + window + "\nReply with the WHOLE JSON "
                  "object again, every value properly quoted and every inner "
                  "double quote escaped with a backslash."}],
                s.max_tokens_fm_retry, s.temperature)
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "",
                         data["choices"][0]["message"]["content"].strip()).strip()
            try:
                translated = json.loads(raw)
            except json.JSONDecodeError as e2:
                # The JSON envelope is an OPTIMISATION, not a contract: one
                # unescaped quote inside a long translated string must not take
                # the whole page down. Recover field by field -- the SAME
                # mechanism the hunyuan-mt path uses for every page -- which
                # cannot emit malformed JSON and still holds every item count.
                print(f"WARN frontmatter JSON unusable ({e2}); recovering "
                      f"field-by-field", file=sys.stderr)
                return self._fm_fieldwise(orig, keys, lang, prev, own)
        if gspans:
            translated = _restore_in(translated, gspans)
        missing = [k for k in keys if k not in translated]
        if missing:
            raise RuntimeError(f"frontmatter JSON missing keys: {missing}")
        for k in self.site.list_fields & set(keys):
            if isinstance(orig.get(k), list) and \
                    len(translated.get(k) or []) != len(orig.get(k) or []):
                raise RuntimeError(
                    f"frontmatter field '{k}' item count changed "
                    f"({len(orig.get(k) or [])} -> {len(translated.get(k) or [])})")
        for k in keys:
            # a field of the JSON reply that lost a number is redone alone, by
            # the plain-text path that names the numbers
            if number_deltas(_field_text(orig[k]), _field_text(translated[k]), lang):
                translated[k] = self._field_value(k, orig[k], lang, prev)
            else:
                self.new_fields.append((_field_text(orig[k]), _field_text(translated[k])))
        merged = dict(orig)
        merged.update({k: translated[k] for k in keys})
        return yaml.safe_dump(self._keep_own(orig, merged, own), allow_unicode=True,
                              sort_keys=False, default_flow_style=False).strip()

    # ---- plain text (`transforge text`: a pasted paragraph or chat export,
    # not a site page -- no frontmatter, no HTML/structure contract)
    def text_prompt(self, to_lang, source_text, from_lang=None):
        """Prompt for translate_text(), branching on prompt_template exactly
        like body_prompt()/translate_frontmatter() do: a pure-MT model (Hy-MT2)
        wants one terse instruction line (same style as _mt_text's frontmatter
        prompt), while an instruct model takes a fuller translator framing.
        Neither branch mentions HTML/JSON -- this path never carries either."""
        s = self.site
        to_name = s.lang_name(to_lang)
        # "en"/"english" (the CLI's own --from default) is the implicit source
        # every other prompt in this file already assumes -- only an EXPLICIT
        # non-English source earns its own "from X" clause.
        explicit_from = bool(from_lang) and from_lang.strip().lower() not in (
            "en", "english")
        from_name = s.lang_name(from_lang) if explicit_from else None
        if s.prompt_template == "hunyuan-mt":
            p = (f"Translate the following segment from {from_name} into "
                 f"{to_name}, without additional explanation." if from_name
                 else f"Translate the following segment into {to_name}, "
                      "without additional explanation.")
            terms = self._terms_for(source_text)
            if terms:
                p += f" Keep these terms in English: {terms}."
            if self._style(to_lang):
                p += f" {self._style(to_lang)}"
            return p
        p = ("You are a professional translator. Translate the following "
             f"plain text from {from_name} into {to_name}, naturally and "
             "fluently.\n" if from_name else
             "You are a professional translator. Translate the following "
             f"plain text into {to_name}, naturally and fluently.\n")
        if s.site_description:
            p += f"Context: {s.site_description}\n"
        terms = self._terms_for(source_text)
        if terms:
            p += (f"Keep these brand names, product names, commands, file "
                  f"paths and identifiers in English: {terms}.\n")
        if self._style(to_lang):
            p += f"Language conventions: {self._style(to_lang)}\n"
        p += ("Output ONLY the translation, preserving paragraph breaks. No "
              "markdown fences, no commentary, no notes.")
        return p

    def translate_text(self, text, to_lang, from_lang=None):
        """Plain-text translation for `transforge text`: the SAME
        request-building path as everywhere else in this class (rig.chat, so
        config temperature/extra_params/disable_thinking all apply; the
        prompt_template branch above; the length-then-retry pattern used by
        _mt_text/translate_frontmatter) sized for arbitrary pasted text rather
        than a short frontmatter field, so it spends the BODY token budget."""
        s = self.site
        prompt = self.text_prompt(to_lang, text, from_lang) + "\n\n" + text
        messages = [{"role": "user", "content": prompt}]
        data = self.rig.chat(messages, s.max_tokens_body, s.temperature)
        choice = data["choices"][0]
        out = choice["message"]["content"].strip()
        if choice.get("finish_reason") == "length" or not out:
            data = self.rig.chat(messages, s.max_tokens_body_retry, s.temperature)
            out = data["choices"][0]["message"]["content"].strip()
        if not out:
            raise RuntimeError("empty text translation")
        return out

    # ---- body
    def split_chunks(self, body):
        """Split at <h2 line starts; oversized chunks split again at <h3, then
        at blank lines, so no single call can truncate."""
        def split_at(text, tag):
            lines, chunks, cur, pos = text.split("\n"), [], [], 0
            ranges = _comment_ranges(text)
            for line in lines:
                if line.lstrip().startswith(tag) and cur and not _in_comment(ranges, pos):
                    chunks.append("\n".join(cur))
                    cur = [line]
                else:
                    cur.append(line)
                pos += len(line) + 1
            if cur:
                chunks.append("\n".join(cur))
            return chunks

        out = []
        for c in split_at(body, "<h2"):
            if len(c) <= self.site.max_chunk_chars:
                out.append(c)
                continue
            for c2 in split_at(c, "<h3"):
                if len(c2) <= self.site.max_chunk_chars:
                    out.append(c2)
                    continue
                # last resort: pack whole blocks. (Packing bare blank-line
                # paragraphs can cut a <figure><pre> in two: both halves reach
                # the model unbalanced and it "closes" them.)
                cur, size = [], 0
                for para in text_blocks(c2):
                    if size + len(para) > self.site.max_chunk_chars and cur:
                        out.append("\n\n".join(cur))
                        cur, size = [], 0
                    cur.append(para)
                    size += len(para) + 2
                if cur:
                    out.append("\n\n".join(cur))
        return [c.strip() for c in out if c.strip()]

    def translate_chunk(self, chunk, lang, _depth=0, _numbers=False):
        """Translate one body chunk under the FULL structural contract.

        The contract used to cover only <a href> and src= counts, while the
        whole-document gate (verify_structure) rejected on all fifteen
        STRUCTURE_CHECKS markers. Anything else the model dropped or invented --
        inline <code> spans above all -- therefore had no retry at all: the
        first bad sample propagated straight to a hard document failure. That is
        how a code-dense article can fail run after run with a DIFFERENT count
        each time (46->49, then 46->48) -- i.e. recoverable model
        nondeterminism reported as a permanent error. Retrying on the same
        markers the document is judged by closes that gap; a chunk that still
        will not come back faithful after three attempts is still a hard error.
        """
        s = self.site
        budget = s.max_tokens_body
        masked, spans = mask_code_spans(chunk, s.glossary, lang)
        # what goes back in place of each placeholder: the original span, a
        # glossary term's fixed form, or for an inline SVG the same drawing
        # with its labels translated
        done = [self.translate_svg(sp, lang) if sp.startswith("<svg") else form
                for sp, form in zip(spans, final_spans(spans))]
        need = [shown for shown, _ in number_requirements(chunk)]

        def request(named):
            system = (self.body_prompt(lang, chunk, need) if named and need
                      else self.body_prompt(lang, chunk))
            return [{"role": "system", "content": system},
                    {"role": "user", "content": masked}]

        messages = request(_numbers)
        deltas = []
        # Numbers. A structurally faithful sample that lost a number is not
        # accepted: (1) one FRESH request that names the exact numbers the
        # segment must carry; (2) if that still loses some, the segment is
        # translated by its parts, each with its numbers named (a short
        # segment keeps its numbers far better than a long one). The best
        # sample is returned either way; a loss that survives both rungs is
        # recorded in number_losses and the caller decides what the page
        # does about it (see translate_body / _fresh_part).
        best = None               # (text, lost) of the best faithful sample
        named = bool(_numbers)
        echoed = False
        for attempt in range(3):
            # First pass at the configured temperature (Hunyuan-MT's card asks
            # for 0.7, and that is what makes the prose read naturally). A retry
            # only ever happens because the output was UNfaithful, and at that
            # point fidelity beats fluency: sampling down makes the model far
            # more literal, which is exactly the failure being fixed.
            temp = s.temperature if attempt == 0 and not _numbers \
                else min(s.temperature, 0.2)
            data = self.rig.chat(messages, budget, temp)
            choice = data["choices"][0]
            text = choice["message"]["content"].strip()
            if choice.get("finish_reason") == "length":
                budget = s.max_tokens_body_retry     # reasoning ate the budget
                messages = messages + [
                    {"role": "assistant", "content": text},
                    {"role": "user", "content":
                     "Your previous output was cut off mid-way. Re-translate the "
                     "WHOLE chunk, complete."}]
                continue
            doubled = duplicated_glossary_marks(text, spans, GLOSS_MARK_RE)
            text = restore_code_spans(text, done)
            # link/image targets are copied back from the English chunk here,
            # on the model's own output only: text kept from the sibling never
            # passes through this (see restore_link_targets)
            text = restore_link_targets(chunk, text)
            deltas = structure_deltas(chunk, text)
            deltas += [(f"glossary term {t}", a, b)
                       for t, a, b in glossary_lost(s, chunk, text, lang)]
            deltas += [(f"glossary term {t} (placeholder repeated)", 1, 2) for t in doubled]
            if not deltas and not echoed and attempt < 2 and mostly_english(chunk, text):
                # The chunk came back in English: ask once more (sampled
                # lower). A second English answer is accepted -- some blocks
                # are meant to stay English (a prompt to copy, a licence
                # sentence), and failing the page for one would leave the
                # whole page stale.
                echoed = True
                messages = request(named)
                continue
            if not deltas:
                lost = number_deltas(chunk, text, lang)
                if not lost:
                    return text
                if best is None or len(lost) < len(best[1]):
                    best = (text, lost)
                if named:
                    break
                named = True
                messages = request(True)
                continue
            if attempt < 2:
                budget = s.max_tokens_body_retry
                detail = "; ".join(f"{name} {a} -> {b}" for name, a, b in deltas)
                messages = messages + [
                    {"role": "assistant", "content": text},
                    {"role": "user", "content":
                     f"ERROR: your output changed the markup. Expected vs got: "
                     f"{detail}. Re-translate the WHOLE chunk from scratch. Every "
                     "HTML tag, link, image and <tfspan> placeholder must appear "
                     "exactly once, byte-for-byte, in the same position. Translate "
                     "only the human-readable prose between the tags; never omit, "
                     "merge, add, reword or translate a tag, a URL or a "
                     "placeholder."}]
                continue
            break
        if best is not None:
            if _depth < 2:
                parts, joiner = subdivide_block(masked)
                if parts:
                    try:
                        joined = joiner.join(
                            self.translate_chunk(restore_code_spans(part, spans),
                                                 lang, _depth + 1, True)
                            for part in parts)
                    except (RigLeased, RigAuthError, ServerDown):
                        raise
                    except RuntimeError:
                        joined = None     # a part would not come back faithful
                    if joined is not None and not structure_deltas(chunk, joined):
                        lost = number_deltas(chunk, joined, lang)
                        if len(lost) < len(best[1]):
                            best = (joined, lost)
            if best[1] and _depth == 0:
                self.number_losses.append({"src": chunk, "lost": best[1],
                                           "kept_previous": False})
            return best[0]
        # Retries exhausted at this granularity. A pure-MT model has no real
        # instruction surface -- a corrective conversation is close to a no-op
        # for it -- but it IS reliably more faithful on a short segment: what it
        # does to a 2 kB block of dense prose is paraphrase, and paraphrasing is
        # where a placeholder gets dissolved. So escalate on SIZE rather than
        # repeat the same failing request a fourth time: translate the block by
        # its parts (see subdivide_block) and rejoin. Splitting is safe here
        # because it happens on the MASKED text -- a <pre> block with blank
        # lines inside it is a single placeholder by now and cannot be cut in
        # half. Bounded depth, and a part that still fails raises for real.
        if _depth < 2:
            parts, joiner = subdivide_block(masked)
            if parts:
                return joiner.join(
                    self.translate_chunk(restore_code_spans(part, spans),
                                         lang, _depth + 1, _numbers)
                    for part in parts)
        if deltas:
            raise RuntimeError(
                "body chunk structure mismatch after retries ("
                + "; ".join(f"{name} {a}->{b}" for name, a, b in deltas) + ")")
        raise RuntimeError("body chunk still truncated after retries")

    _SVG_TEXT_RE = re.compile(r"(<text\b[^>]*>)(.*?)(</text>)", re.S)

    def translate_svg(self, svg, lang):
        """An inline SVG with the words of its <text> elements translated, one
        label at a time; every tag, attribute and coordinate is the original
        (so the drawing's structure cannot change). A label the model returns
        with markup, a line break or a missing number stays English."""
        def element(m):
            inner = re.sub(r"(^|>)([^<>]+)(?=<|$)",
                           lambda n: n.group(1) + self._label(n.group(2), lang), m.group(2))
            return m.group(1) + inner + m.group(3)
        return self._SVG_TEXT_RE.sub(element, svg)

    def _label(self, text, lang):
        core = text.strip()
        if not re.search(r"[A-Za-z]{2}", core) or core in self.site.no_translate:
            return text
        cache = self.__dict__.setdefault("_labels", {})
        if (lang, core) not in cache:
            out = self._fm_field_once(core, lang).strip()
            bad = (not out or "<" in out or ">" in out or "\n" in out
                   or len(out) > 4 * len(core) + 20 or number_deltas(core, out, lang)
                   or nsfw_introduced(core, out))
            cache[(lang, core)] = core if bad else out
        return text.replace(core, cache[(lang, core)])

    def translate_body(self, body, lang, sections=None, blocks=None, prev=None,
                       named=False):
        """`sections` / `blocks`: {English sha: translated text} kept as-is
        (see reuse_plan); everything else is translated. A changed section
        with kept blocks is translated block by block (only the changed
        blocks go to the model); one with none is translated whole, as
        before. `prev`: {English sha: the sibling's previous text for that
        part}, put back when the new translation still loses a number.
        `named` (a repair): the numbers are named in the first request already.
        Without any of them the result is exactly the whole-body translation
        it always was: split_chunks() cuts at the same <h2> lines first."""
        sections = sections or {}
        blocks = blocks or {}
        prev = prev or {}
        self._name_numbers = bool(named)
        if not sections and not blocks and not prev:
            parts = [self.translate_chunk(c, lang) for c in self.split_chunks(body)]
            return "\n\n".join(p for p in parts if p)
        parts = []
        for sec in h2_sections(body):
            kept = sections.get(section_sha(sec))
            if kept is not None:
                parts.append(kept)
                continue
            tb = text_blocks(sec)
            if any(section_sha(b) in blocks or section_sha(b) in prev for b in tb):
                for b in tb:
                    k = blocks.get(section_sha(b))
                    parts.append(k if k is not None else self._fresh_part(b, lang, prev))
            else:
                parts.append(self._fresh_part(sec, lang, prev))
        return "\n\n".join(p for p in parts if p)

    def _fresh_part(self, part, lang, prev):
        """Translate one English part (a section or a block) of a page that
        keeps the rest of its sibling. If a number is still missing after the
        repair rungs and the sibling had a text for this part, that previous
        text stays (and the loss is recorded as kept_previous): an older but
        complete paragraph beats a new one with a fact missing."""
        n0 = len(self.number_losses)
        named = bool(getattr(self, "_name_numbers", False))
        old = prev.get(section_sha(part))
        if named and old is not None:
            pieces = self._repair_by_pieces(part, old, lang)
            if pieces is not None:
                return pieces
        out = "\n\n".join(p for p in (self.translate_chunk(c, lang, 0, named)
                                      for c in self.split_chunks(part)) if p)
        if len(self.number_losses) > n0:
            lost = [d for e in self.number_losses[n0:] for d in e["lost"]]
            del self.number_losses[n0:]
            self.number_losses.append({"src": part, "lost": lost,
                                       "kept_previous": old is not None})
            if old is not None:
                return old
        self.new_parts.append((part, out))
        return out

    def _repair_by_pieces(self, part, old, lang):
        """Number repair below the block: when a block is a list, a table or
        several paragraphs and its previous text cuts into the same pieces
        (same items, same markup), only the items that lack a number are
        translated again; every other item keeps its text. A list of twenty
        items is not re-translated -- and its nineteen good items put at risk
        -- for the one that lost "1.25 kg". -> the block's text, or None when
        the pieces do not line up (then the block is redone whole)."""
        m_en, sp_en = mask_code_spans(part)
        m_old, sp_old = mask_code_spans(old)
        en_p, joiner = subdivide_block(m_en)
        old_p, joiner_old = subdivide_block(m_old)
        if (not en_p or not old_p or joiner != joiner_old or len(en_p) != len(old_p)
                or (joiner != "\n" and "<pre" in part)):
            return None
        # (stripped: the pieces are rejoined on `joiner`, and a blank line
        # inside a raw <ul> or <table> would end the HTML block for the site)
        en_p = [restore_code_spans(x, sp_en).strip() for x in en_p]
        old_p = [restore_code_spans(x, sp_old).strip() for x in old_p]
        if any(structure_deltas(a, b) for a, b in zip(en_p, old_p)):
            return None
        out, lost, fresh = [], [], []
        for a, b in zip(en_p, old_p):
            if not number_deltas(a, b, lang):
                out.append(b)
                continue
            n0 = len(self.number_losses)
            try:
                text = self.translate_chunk(a, lang, 0, True)
            except (RigLeased, RigAuthError, ServerDown):
                raise
            except RuntimeError:
                text = None               # the item would not come back faithful
                lost += number_deltas(a, b, lang)
            if len(self.number_losses) > n0:
                lost += [d for e in self.number_losses[n0:] for d in e["lost"]]
                del self.number_losses[n0:]
                text = None
            if text is None:
                out.append(b)             # the item's previous text stays
            else:
                out.append(text)
                fresh.append((a, text))
        if lost:
            self.number_losses.append({"src": part, "lost": list(dict.fromkeys(lost)),
                                       "kept_previous": True})
        self.new_parts += fresh
        return joiner.join(out)

    # ---- whole documents
    def translate_document_checked(self, source_text, lang, reuse=None, own=None):
        """-> (out_text, problems). Same work as translate_document() but it
        hands the caller the verification verdict instead of raising, so a
        recovery ladder can inspect WHY a page failed. `reuse` (reuse_plan())
        keeps the sections and fields whose English did not change; then only
        what this call translated is verified (verify_new_parts)."""
        reuse = reuse or {}
        self.number_losses, self.new_parts, self.new_fields = [], [], []
        self.fm_behind = {}
        fm_text, body = split_frontmatter(source_text)
        # (the reuse arguments are passed only when there is something to
        # reuse, so a stand-in for either method need not know about them)
        sections, fields = reuse.get("sections"), reuse.get("fields")
        blocks, prev = reuse.get("blocks"), reuse.get("prev")
        prev_fields = reuse.get("prev_fields")
        partial = bool(sections or blocks or prev)
        body_out = (self.translate_body(body, lang, sections, blocks, prev,
                                        bool(reuse.get("repair")))
                    if partial
                    else restore_link_targets(body, self.translate_body(body, lang)))
        if fm_text is None:
            out = body_out
        else:
            if own:
                fm_out = self.translate_frontmatter(fm_text, lang, fields, prev_fields, own)
            elif fields or prev_fields:
                fm_out = self.translate_frontmatter(fm_text, lang, fields, prev_fields)
            else:
                fm_out = self.translate_frontmatter(fm_text, lang)
            out = "---\n" + fm_out + "\n---\n\n" + body_out + "\n"
        out = rewrite_internal_links(out, lang, self.site)
        if partial:
            return out, verify_new_parts(self.new_parts, self.new_fields,
                                         source_text, lang, self.site, out)
        return out, verify_structure(source_text, out, lang, self.site)

    def translate_document(self, source_text, lang):
        out, problems = self.translate_document_checked(source_text, lang)
        if problems:
            raise RuntimeError("structural verification failed: " + "; ".join(problems))
        return out


# ------------------------------------------------------- structure helpers
def split_frontmatter(text):
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None, text
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return "\n".join(lines[1:i]), "\n".join(lines[i + 1:])
    return None, text


def count(text, pat):
    return len(re.findall(pat, text))


# --------------------------------------------------------- code-span masking
# Inline <code> and <pre><code> blocks are never translated, so they are never
# SHOWN to the model: each is swapped for an opaque numbered placeholder and
# pasted back verbatim afterwards.
#
# Asking the model to "copy code byte-for-byte" was not enough. Hy-MT2 treats
# <code> as a semantic hint and PROPAGATES it: give it a chunk containing
# <code>md-split</code> once plus the bare word md-split three more times in
# prose, and it marks up the prose repeats too (inline code 3 -> 5). That is a
# stable bias, not sampling noise -- it survives every retry. It cannot
# be prompted away on a pure-MT model whose instruction surface is one line.
# A placeholder the model cannot interpret removes the temptation entirely and
# makes the code-span count structurally guaranteed instead of merely checked.
#
# The placeholder is tag-shaped because tags and attributes are the one thing
# this model already copies reliably (link and src counts never drift), and is
# deliberately spelled so it matches none of the STRUCTURE_CHECKS patterns.
#
# Markdown backtick spans are masked the same way, and on a Markdown site they
# are the majority of the code: the page this was found on carries 54 of them
# against 4 HTML <code> elements. Left visible they were handed straight to the
# model, which translated their contents (`Win (Left)` -> `Win (Links)`) and
# sometimes dropped them into prose (`config.toml` -> config.toml), and neither
# this masker nor STRUCTURE_CHECKS could see it. ONE pass, left to right, with
# the HTML alternatives first: a region is masked exactly once, so a backtick
# inside a <code> element cannot be masked a second time inside its
# placeholder's body (which would nest placeholders and break the restore).
#
# Also opaque, because the model must not see them:
#   * <style> and <script> blocks: a model may "localise" the numbers of a
#     style block (margin:1,5rem), which is invalid CSS;
#   * fenced code (``` ... ```): commands and config are code whatever the
#     markup, and a fence the model reflows or drops leaves its "# comment"
#     lines standing as headings;
#   * an inline <svg>: a diagram with many <text> labels sent as one piece can
#     come back with some missing. Its labels are translated one by one instead
#     (Translator.translate_svg) and the drawing is put back whole.
#   * HTML comments (<!-- ... -->): never sent to the model and put back
#     byte for byte. A comment is a note to the page's editor, not text for a
#     visitor, and a translated one is a change nobody asked for.
CODE_SPAN_RE = re.compile(
    r"<!--.*?-->"                            # opaque block: HTML comment
    r"|<(?:style|script)\b[^>]*>.*?</(?:style|script)>"   # opaque block
    r"|<svg[\s>].*?</svg>"                   # opaque block (labels: translate_svg)
    r"|(?m:^```[^\n]*\n.*?^```[ \t]*$)"       # opaque block: fenced code
    r"|<pre><code[^>]*>.*?</code></pre>"     # opaque block
    r"|<code[^>]*>(.*?)</code>"              # inline HTML: body stays readable
    r"|(?<!`)`([^`\n]+)`(?!`)",              # inline Markdown: body stays readable
    re.S)
# Tolerant on the way back in: accept a dropped slash, extra whitespace, a
# paired close, or a body the model rewrote (the body is discarded either way --
# the ORIGINAL span is what gets pasted back).
# Paired form first: with the bare-open alternative tried first, a real
# <tfspan i="0">body</tfspan> would match only its opening tag and leave the
# body and close tag stranded in the output.
CODE_PLACEHOLDER_RE = re.compile(
    # Paired form first, and its body may hold anything EXCEPT another
    # placeholder: a body that ran into the next <tfspan> would eat a
    # whole span (and the count check would then blame the wrong thing).
    r'<tfspan\s+i="(\d+)"\s*>((?:(?!<tfspan).)*?)</tfspan>'
    r'|<tfspan\s+i="(\d+)"\s*/>'
    # An open tag carrying OUR OWN "iN:" body but no close tag: the body
    # has to be consumed too, or the index prefix would leak into the page
    # as stray text beside a pasted-back code span.
    r'|<tfspan\s+i="(\d+)"\s*>i\d+:[^<]*'
    r'|<tfspan\s+i="(\d+)"\s*>', re.S)


def subdivide_block(text):
    """(parts, joiner) for a block that would not translate faithfully whole,
    or (None, None) when it genuinely cannot be cut.

    Blank lines first, which is how the body is normally structured. But a
    <ul> is ONE blank-line block no matter how long, and that is often
    exactly where the code spans cluster -- for example a six-item list
    carrying six <code> spans and no blank line anywhere inside it, which
    blank-line splitting alone leaves indivisible. So fall back to item/row/paragraph boundaries, splitting
    AFTER the closing tag so every part stays a whole item. Those parts rejoin
    on a single newline, never a blank line: a blank line inside a raw <ul>
    ends the HTML block for the site's markdown renderer.
    """
    parts = [p for p in re.split(r"\n\s*\n", text) if p.strip()]
    if len(parts) > 1:
        return parts, "\n\n"
    for tag in ("</li>", "</tr>", "</p>"):
        if text.count(tag) > 1:
            pieces = [p for p in re.split(rf"(?<={re.escape(tag)})", text) if p.strip()]
            pieces = _merge_textless(pieces)
            if len(pieces) > 1:
                return pieces, "\n"
    return None, None


def _merge_textless(pieces):
    """Fold parts with nothing to translate into their neighbour.

    Splitting after </li> leaves the closing </ul> as its own part. Sending a
    part that is pure markup to a translator is a silent hole rather than a
    waste: it carries none of the counted markers, so structure_deltas has
    nothing to compare and whatever the model echoes back would be accepted.
    Every part must contain real text."""
    out = []
    for piece in pieces:
        has_text = re.search(r"[^\W_]", re.sub(r"<[^>]*>", "", piece), re.UNICODE)
        if not has_text and out:
            out[-1] += piece
        else:
            out.append(piece)
    return out


def mask_code_spans(text, glossary=None, lang=None):
    """(masked_text, spans) — every code span replaced by a <tfspan i="N">
    placeholder, keyed by index.

    An INLINE span (HTML <code> or a Markdown `backtick` span) keeps its literal
    text inside the placeholder; a <pre> block does not. That asymmetry is
    deliberate. A purely opaque token is semantically empty, and an MT model
    paraphrasing a sentence simply drops it: "The parser is 900 lines of Python
    called <code>md-split</code>" can come back as "consta de 900 lineas de
    codigo Python", losing the name and the span with it (inline code 1 -> 0),
    while opaque placeholders next to content the model cares about survive.
    Leaving the text
    visible gives the model something it will not throw away, and because
    restore pastes the ORIGINAL span back by index, anything it does to that
    visible copy is discarded. <pre> blocks stay opaque: they were never the
    ones being dropped, and inlining them would put blank lines back inside a
    placeholder, which the subdivision fallback relies on not happening.

    With a glossary, each term of it found in prose is masked the same way, in
    the same single pass (so a term inside code, a comment, a tag or an address
    is left to that span): its text stays visible in the placeholder and the
    fixed form for `lang` is what gets pasted back (GlossSpan.form).
    """
    spans = []
    rx = (glossary.regex(lang, True, "src")
          if glossary and glossary.terms(lang) else CODE_SPAN_RE)
    named = rx.groupindex

    def _span(m):
        if "skip" in named and m.group("skip") is not None:
            return m.group(0)
        if "g" in named and m.group("g") is not None:
            sp = GlossSpan(m.group(0))
            sp.form = glossary.terms(lang)[m.group(0)]
            spans.append(sp)
            return f'<tfspan i="{len(spans) - 1}">i{len(spans) - 1}:{m.group(0)}</tfspan>'
        spans.append(m.group(0))
        i = len(spans) - 1
        if m.group(1) is None and m.group(2) is None:
            return f'<tfspan i="{i}"/>'
        body = m.group(1) if m.group(1) is not None else m.group(2)
        return f'<tfspan i="{i}">i{i}:{body}</tfspan>'

    return rx.sub(_span, text), spans


def final_spans(spans):
    """What each masked span becomes in the output: a glossary hit its fixed
    form, anything else itself."""
    return [sp.form if isinstance(sp, GlossSpan) else sp for sp in spans]


# The same protection for PLAIN text (frontmatter fields, catalog strings):
# no HTML to keep intact, so the stand-in is a brace token the model leaves
# alone, `{G0:AcmeBench}` (the term stays visible); a comment is `{G1}`.
GLOSS_TOKEN_RE = re.compile(r"\{G(\d+)(?::[^{}]*)?\}")


def _restore_in(value, spans):
    """restore_glossary_text over every string of a decoded JSON value."""
    if isinstance(value, str):
        return restore_glossary_text(value, spans)
    if isinstance(value, list):
        return [_restore_in(v, spans) for v in value]
    if isinstance(value, dict):
        return {k: _restore_in(v, spans) for k, v in value.items()}
    return value


def mask_glossary_text(text, glossary, lang):
    """(masked, spans) for a plain-text string: glossary hits and HTML
    comments are swapped for tokens (see GLOSS_TOKEN_RE)."""
    spans = []
    if not text:
        return text, spans
    rx = (glossary.regex(lang, False, "src")
          if glossary and glossary.terms(lang) else re.compile(COMMENT_PATTERN, re.S))
    named = rx.groupindex

    def _tok(m):
        if "skip" in named and m.group("skip") is not None:
            return m.group(0)
        if "g" in named and m.group("g") is not None:
            sp = GlossSpan(m.group(0))
            sp.form = glossary.terms(lang)[m.group(0)]
            spans.append(sp)
            return "{G%d:%s}" % (len(spans) - 1, m.group(0))
        spans.append(m.group(0))
        return "{G%d}" % (len(spans) - 1)

    return rx.sub(_tok, text), spans


def restore_glossary_text(text, spans):
    """Put the originals back: comments verbatim, glossary hits as their fixed
    form. A token the model invented or mangled stays visible, so the output
    check sees the term missing and fails the string."""
    forms = final_spans(spans)

    def _repl(m):
        i = int(m.group(1))
        return forms[i] if 0 <= i < len(forms) else m.group(0)

    return GLOSS_TOKEN_RE.sub(_repl, text)


def restore_code_spans(text, spans):
    """Paste the original code spans back. An index the model invented or a
    placeholder it mangled is left as-is, so the structural check still sees a
    count mismatch and retries rather than silently shipping damaged markup."""
    def _repl(m):
        i = int(next(g for g in m.groups() if g is not None))
        return spans[i] if 0 <= i < len(spans) else m.group(0)

    return CODE_PLACEHOLDER_RE.sub(_repl, text)


# --------------------------------------------------------------------- links
# A URL is not prose. The model is told never to touch one, but a COUNT cannot
# tell `guide` from `guise`: a model can emit "a-4-step-guise-..." or
# "how-to-set-up-an-llM-..." while every href count still matches, and the
# copy then links to a 404. So targets are COPIED from the source by position.
# Reordering two links would pair the wrong target, but a reorder keeps the
# count and the model has no reason to reorder anchors; a mangled target is
# the failure that happens.
# Markdown links are addresses too: `[text](address)` is counted, restored and
# compared like href/src, or a Markdown page could publish
# "/projects/managing-my-wewebsites-…" (English: "…my-websites-…").
ATTR_TARGET_RE = re.compile(r'\b(href|src)="([^"]*)"|(\]\()([^()\s]+)')
LINK_OPEN = r'(href="|\]\()'          # an HTML or a Markdown link, up to its address
# (a host with a dot in it: "http://-Adressen" and "http://&lt;host&gt;" in a
# sentence are prose, not addresses)
BARE_URL_RE = re.compile(r"https?://(?:[A-Za-z0-9-]+\.)+[A-Za-z0-9-]+"
                         r"(?:[:/?#][A-Za-z0-9._~:/?#\[\]@!$&'*+,;=%-]*)?")


def page_addresses(text):
    """Every link and image address a page text carries: href/src values,
    Markdown link targets, and URLs written out in the text."""
    found = {m.group(2) if m.group(1) else m.group(4) for m in ATTR_TARGET_RE.finditer(text)}
    found |= {u.rstrip(".,;:!?'") for u in BARE_URL_RE.findall(text)}
    return {a for a in found if a}


def foreign_addresses(src, out, lang):
    """Addresses of the copy `out` that its English `src` does not have (a
    /<lang>/ prefix on an address the English has is fine). Whatever put one
    there -- a model that mangled a URL, a placeholder nobody filled in -- the
    visitor gets a dead link, so this is checked on the WHOLE page, kept
    parts and frontmatter included."""
    have = {same_address(a) for a in page_addresses(src)}
    pre = f"/{lang}/"
    return sorted(a for a in page_addresses(out)
                  if same_address(a) not in have
                  and not (a.startswith(pre) and same_address(a[len(pre) - 1:]) in have))


_BARE_HOST_RE = re.compile(r"^(https?://[^/?#]+)/$")


def same_address(url):
    return _BARE_HOST_RE.sub(r"\1", url)


def attr_targets(text):
    """Every href/src VALUE in document order."""
    return [m.group(2) if m.group(1) else m.group(4) for m in ATTR_TARGET_RE.finditer(text)]


def restore_link_targets(src, out):
    """Paste the href/src values of the source onto the model's output when
    the model MANGLED one (same count, a different set of targets), pairing by
    position. Output that carries every target intact is returned untouched,
    reordered links included: a translation may legitimately move two links
    past each other (verb-final languages do), and pairing by position would
    then put each URL under the other link's text.

    A count mismatch returns the output untouched too: that is the count
    gate's case, and pairing the wrong target with the wrong attribute would
    hide it. Called on fresh model output only, never on text kept from a
    sibling (a hand translation may point a link at a localised page).
    """
    want, got = attr_targets(src), attr_targets(out)
    if len(want) != len(got) or sorted(want) == sorted(got):
        return out
    i = -1

    def _repl(m):
        nonlocal i
        i += 1
        return f'{m.group(1)}="{want[i]}"' if m.group(1) else f"]({want[i]}"

    return ATTR_TARGET_RE.sub(_repl, out)


def link_target_problems(src_body, out_body, lang, site):
    """Source targets the output does not carry (a /<lang>/ prefix on an
    internal link is the one sanctioned difference; the ORDER of the links is
    not compared, see restore_link_targets)."""
    want, got = attr_targets(src_body), attr_targets(out_body)
    if len(want) != len(got):
        return []                    # the count check reports this case
    dirs = link_dirs_pattern(site) if site.link_dirs else None
    pre = f"/{lang}"
    if dirs:
        got = [b[len(pre):] if b.startswith(pre + "/")
               and re.match(rf"^/(?:{dirs})/", b[len(pre):]) else b for b in got]
    missing = _multiset([same_address(x) for x in want])
    extra = _multiset([same_address(x) for x in got])
    for t in list(missing):
        n = min(missing[t], extra.get(t, 0))
        missing[t] -= n
        if t in extra:
            extra[t] -= n
    lost = [t for t, n in missing.items() for _ in range(n)]
    new = [t for t, n in extra.items() for _ in range(n)]
    return [f"link target changed: {a} -> {b}" for a, b in zip(lost, new)][:5]


def _translation_file(site, link_dir, slug, lang):
    """The language copy behind an internal address, or None."""
    slug = slug.split("#")[0]
    for p in (os.path.join(site.root, "content", link_dir, f"{slug}.{lang}.md"),
              os.path.join(site.root, site.pages_dir, f"{slug}.{lang}.md")):
        if os.path.isfile(p):
            return p
    return None


def _translation_exists(site, link_dir, slug, lang, as_written=False):
    """True when a link to /<link_dir>/<slug>/ may carry the /<lang>/ prefix.

    In the BODY the copy decides, as always: the page exists in that language,
    and a site generator post-processes body links (it is the generator that
    knows an article moved and points the link at its new address).

    `as_written` (links inside FRONTMATTER text): such a string reaches a
    template raw, so the address must exist exactly as written. A site can
    build an article somewhere else than its file suggests (filed under a
    section and built at /<lang>/<section>/docs/<slug>/, with a redirect at
    the old address only in the languages that ever had one): then the copy
    exists in every language and the address in some, and a language
    prefix written into such a page's frontmatter is a dead link. So there
    the built tree decides when it knows the page:

      * the page is in the built tree at that address -> yes;
      * it is not, although the English address has been built since the
        copy was written -> no: the site does not put it there;
      * nothing built for the address yet, or the copy is newer than the
        last build (a fresh translation) -> the copy decides.

    `built_root` (config, default the site root) is where the built pages
    are: <built_root>/<lang>/<link_dir>/<slug>/index.html."""
    copy = _translation_file(site, link_dir, slug, lang)
    if copy is None:
        return False
    if not as_written:
        return True
    slug = slug.split("#")[0]
    tail = [link_dir] if slug == link_dir else [link_dir, slug]
    built_root = getattr(site, "built_root", None) or site.root
    if os.path.isfile(os.path.join(built_root, lang, *tail, "index.html")):
        return True
    en_built = os.path.join(built_root, *tail, "index.html")
    try:
        return os.path.getmtime(copy) > os.path.getmtime(en_built)
    except OSError:
        return True                   # no built page for this address: the copy decides


def frontmatter_end(text):
    """Offset where the body starts (0 when the text has no frontmatter)."""
    if not text.startswith("---"):
        return 0
    m = re.search(r"\n---[ \t]*(?:\n|$)", text[3:])
    return 3 + m.end() if m else 0


def link_dirs_pattern(site):
    """Alternation of the configured link dirs, each escaped — a dir name may
    legitimately contain regex metacharacters (e.g. 'privacy-policy', 'c++')."""
    return "|".join(re.escape(d) for d in site.link_dirs)


def rewrite_internal_links(text, lang, site):
    """Prefix internal links with /<lang>/ ONLY when that translation exists
    on disk (deterministic, after the model runs — never asked of the model)."""
    if not site.link_dirs:
        return text
    dirs = link_dirs_pattern(site)

    body_at = frontmatter_end(text)

    def _repl(m):
        link_dir, slug, trailing = m.group(2), m.group(3), m.group(4)
        if not slug:
            slug = link_dir
        if _translation_exists(site, link_dir, slug, lang, as_written=m.start() < body_at):
            if slug == link_dir and not m.group(3):
                return f'{m.group(1)}/{lang}/{link_dir}/{trailing}'
            return f'{m.group(1)}/{lang}/{link_dir}/{slug}{trailing}'
        return m.group(0)

    return re.sub(rf'{LINK_OPEN}/({dirs})/([^"/)\s]*)(/?)', _repl, text)


def _term_re(term):
    # ASCII word-ish boundaries so "dsh" can't match inside another word while
    # CJK/Arabic context (non-ASCII) never suppresses a match. Inside a
    # multi-word term, hyphens/dashes count as the space ("Claude-Code-style"
    # in EN must satisfy "Claude Code" in the output).
    body = r"[\s\-‐-―]+".join(re.escape(w) for w in term.split())
    return re.compile(r"(?<![A-Za-z0-9])" + body + r"(?![A-Za-z0-9])")


def term_on_page(term, text):
    """True when `text` carries the term in ANY spelling: other case, joined
    or hyphenated ("acmetools", "AcmeTools" for "Acme Tools"). A search
    keyword "widget acmetools" that comes back as "Widget Acme Tools" is the
    model writing the name properly, not inventing it -- read as an injection
    it failed two pages on every run, fallback model included."""
    words = [re.escape(w) for w in re.split(r"[\s\-]+", term) if w]
    return bool(re.search(r"(?i)(?<![A-Za-z0-9])" + r"[\s\-_]*".join(words)
                          + r"(?![A-Za-z0-9])", text))


def glossary_deltas(src, out, site):
    """(injected, increased): no_translate terms the model INJECTED (present in
    the output, absent from the source — the Hy-MT2 'AcmeBot' bleed class) vs
    merely used more often (usually legit: CJK swaps a pronoun for the noun)."""
    injected, increased = [], []
    for term in site.no_translate:
        a = len(_term_re(term).findall(src))
        b = len(_term_re(term).findall(out))
        if b and not a and not term_on_page(term, src):
            injected.append(f"{term} (0 -> {b})")
        elif b > a:
            increased.append(f"{term} ({a} -> {b})")
    return injected, increased


# ------------------------------------------------------------------- numbers
# A number is a fact, and on a results page it is THE fact: "21.7 at $0.32"
# must read 21.7 and 0.32 in every language. A model can drop "51 explicit
# requests", turn "93 of 100" into "93% accuracy", change "4,181 lines" to
# "4.188" or convert "96 °F" into "35 °C" while every structure check stays
# green.
#
# The check asks one question per number of the English PROSE: does the
# translation carry the same VALUE somewhere? Values, not digit strings, so a
# local way of writing a number is never a loss:
#   * Arabic-Indic and full-width digits are read as ASCII digits;
#   * 1,915 = 1.915 = 1 915 = 1915 (a separator before exactly three digits);
#   * 21.7 = 21,7 and 0.60 = 0,6 (a decimal is one value, so a score such as
#     5.9 is checked although each of its digits alone would be ignored);
#   * 128k = 128,000 = 12万8千, 49.8M = 49,8 Mio. = 4980万, 120B = 1200億;
#   * an ISO date's month may become a word ("2026-11-26" -> "26 ноября 2026"),
#     11pm may become 23.
# Not required: a bare single digit (small counts are legitimately written as
# words), digits glued to a name (i18n, K3, v0.1.0), and anything in code, URLs
# or tag attributes. A number that occurs twice in the English and once in the
# translation is not a loss ("93/93 checks" -> "all 93 checks"). A unit must
# not be converted: "96 °F" needs 96 in the output, and a page whose English
# says Fahrenheit must still say Fahrenheit.
_NUM_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹０１２３４５６７８９٫٬",
                            "012345678901234567890123456789.,")
_NUM_STRIP_RES = (
    re.compile(r"<pre[\s>].*?</pre>", re.S),
    re.compile(r"<code[^>]*>.*?</code>", re.S),
    re.compile(r"<(script|style)\b.*?</\1>", re.S | re.I),
    re.compile(r"\]\([^)]*\)"),                  # markdown link targets
    re.compile(r"<[^>]*>"),                      # tags and their attributes
    re.compile(r"(?:https?://|www\.)\S+"),
    re.compile(r"&#x?[0-9a-fA-F]+;"),            # numeric entities
    re.compile(r"(?<![\d/])24/7(?![\d/])"),       # an idiom, not a quantity
)
_NUM_NBSP_RE = re.compile(r"&nbsp;|&thinsp;|&#160;|&#8239;|&#8201;|&#x(?:a0|202f|2009);", re.I)
_NUM_SEP = " ; "


def _number_prose(text):
    text = _NUM_NBSP_RE.sub(" ", text)
    text = MD_FENCE_RE.sub(_NUM_SEP, text)
    text = MD_INLINE_CODE_RE.sub(_NUM_SEP, text)
    for rx in _NUM_STRIP_RES:
        text = rx.sub(_NUM_SEP, text)
    return text.translate(_NUM_DIGITS)


# An ISO date's month is very often written as a word in the translation:
# only its year and day are compared.
_NUM_ISO_DATE_RE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_NUM_TOKEN_RE = re.compile(r"\d+(?:[.,]\d+)*")
_NUM_SPACED_RE = re.compile(r"(?<![\d.,])\d{1,3}(?:[    '’]\d{3})+(?!\d)")
_NUM_AMPM_RE = re.compile(r"\s?([ap])(?:\.m\.|m)(?![A-Za-z])", re.I)
# Magnitude after a number. The ENGLISH side is read strictly (128k, 16.3M,
# 120B, 2 million); the translation side loosely, every language of the table
# at once and with any ending ("120 milyarlık", "5,8 bine", "70-Milliarden-"):
# an expanded value is only ever ADDED to what the translation is taken to say.
_NUM_SUFFIX = {"k": 3, "K": 3, "M": 6, "B": 9}                 # glued: 128k, 16.3M, 120B
_NUM_EN_WORD_RE = re.compile(
    r"[ \u00a0-]?(?:(?P<e3>thousand)|(?P<e6>million)|(?P<e9>billion|bn))(?![A-Za-z])", re.I)
_NUM_WORDS = {
    3: "thousand|tsd|tausend|mille|mil|тыс|ألف|الف|آلاف|ribu|nghìn|ngàn|bin|千|천",   # тыс = тысяч too
    4: "万|萬|만",
    6: "milli?on|mio|mill?ón|milhão|milhões|млн|миллион|مليون|ملايين|juta|triệu|milyon",
    8: "億|亿|억",
    9: "billion|bn|mrd|milliard|mil millones|mil milhões|bilhão|bilhões|млрд|миллиард|مليار|"
       "بليون|miliar|tỷ|tỉ|milyar",
}
_NUM_WORD_RE = re.compile(
    r"[ \u00a0\u202f-]?(?:" + "|".join(
        f"(?P<e{e}>{alts})" for e, alts in sorted(_NUM_WORDS.items(), reverse=True))
    + r")", re.I)
_NUM_CJK_RE = re.compile(r"((?:\d+(?:\.\d+)?\s?[億亿억万萬만千천]\s?)+)(\d{1,4})?")
_NUM_CJK_UNIT = {"千": 3, "천": 3, "万": 4, "萬": 4, "만": 4, "億": 8, "亿": 8, "억": 8}
_NUM_TEMP = (
    ("°F", re.compile(r"°\s?F(?![A-Za-z])|℉|fahrenheit|華氏|华氏|화씨|фаренгейт|فهرنهايت|فارنهايت|độ F(?![A-Za-z])", re.I)),
    ("°C", re.compile(r"°\s?C(?![A-Za-z])|℃|celsius|摂氏|摄氏|攝氏|섭씨|цельси|مئوية|سيلزيوس|سلزيوس|"
                      r"santigrat|độ C(?![A-Za-z])", re.I)),
)


def _canon(d):
    """A Decimal as a plain string: 1915, 21.7, 0.6."""
    s = format(d, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def _num_values(tok, loose=False):
    """The value(s) one digit run stands for: [Decimal]. More than one for a
    dotted version or date (4.0.1, 09.10.2026): each part is its own value.
    `loose` (the translation side): "1,543" is returned both as 1543 and as
    1.543, because a decimal comma and a thousands comma look the same."""
    from decimal import Decimal
    parts = re.split(r"[.,]", tok)
    seps = re.findall(r"[.,]", tok)
    if len(parts) == 1:
        return [Decimal(parts[0])]
    head, tail = parts[0], parts[1:]
    groups_ok = 1 <= len(head) <= 3 and not head.startswith("0")
    if len(parts) == 2:
        decimal = Decimal(head + "." + tail[0])               # 21.7 / 21,7 / 0.125
        if groups_ok and len(tail[0]) == 3:                   # 1,915 / 1.915
            return [Decimal(head + tail[0])] + ([decimal] if loose else [])
        return [decimal]
    if groups_ok and len(set(seps)) == 1 and all(len(p) == 3 for p in tail):
        return [Decimal("".join(parts))]                      # 1,234,567
    if (groups_ok and len(set(seps[:-1])) == 1 and seps[-1] != seps[0]
            and all(len(p) == 3 for p in tail[:-1])):
        return [Decimal("".join(parts[:-1]) + "." + parts[-1])]   # 1,234.56 / 1.234,56
    return [Decimal(p) for p in parts]                        # 4.0.1, 09.10.2026


def _num_scan(prose, loose=False):
    """[(shown, values, glued_to_name, magnitude_exponent, pm, digits, ordinal)]
    for every digit run of `prose`, in order. `loose`: read as a translation."""
    out = []
    for m in _NUM_TOKEN_RE.finditer(prose):
        before = prose[m.start() - 1] if m.start() else " "
        glued = before.isascii() and (before.isalpha() or before == "_")
        rest = prose[m.end():m.end() + 24]
        exp, shown = 0, m.group(0)
        if loose or not glued:
            if rest[:1] in _NUM_SUFFIX and not re.match(r"[A-Za-z0-9]", rest[1:2] or " "):
                exp, shown = _NUM_SUFFIX[rest[0]], shown + rest[0]
            else:
                w = (_NUM_WORD_RE if loose else _NUM_EN_WORD_RE).match(rest)
                if w:
                    exp = next(int(k[1:]) for k, v in w.groupdict().items() if v)
                    shown += w.group(0).rstrip()
        pm = None
        ap = None if exp else _NUM_AMPM_RE.match(rest)
        if ap and "." not in m.group(0) and "," not in m.group(0):
            pm = ap.group(1).lower()
            shown += ap.group(0).rstrip()
        ordinal = bool(re.match(r"(?:st|nd|rd|th)(?![A-Za-z])", rest))
        out.append((shown, _num_values(m.group(0), loose), glued, exp, pm, m.group(0),
                    ordinal))
    return out


def number_values(text):
    """Every value the prose of a TRANSLATION can be read as saying, with how
    often: {canonical string: count}. Plain values, magnitude-expanded ones,
    digit groups joined across a space, and CJK compounds (12万8千); one digit
    run counts once for each way it can be read."""
    from decimal import Decimal
    prose = _NUM_ISO_DATE_RE.sub(r"\1 ; \3", _number_prose(text))
    have = {}

    def add(readings):
        for r in set(readings):
            have[r] = have.get(r, 0) + 1

    for _shown, values, _glued, exp, _pm, raw, _ord in _num_scan(prose, loose=True):
        dotted = len(re.split(r"[.,]", raw)) > 2 and len(values) > 1
        readings = []
        for v in values:
            readings.append(_canon(v))
            if exp and not dotted:
                readings.append(_canon(v * (Decimal(10) ** exp)))
        add(readings)
    for m in _NUM_SPACED_RE.finditer(prose):
        add([_canon(Decimal(re.sub(r"\D", "", m.group(0))))])
    for m in _NUM_CJK_RE.finditer(prose):
        total = Decimal(0)
        for num, unit in re.findall(r"(\d+(?:\.\d+)?)([億亿억万萬만千천])", m.group(1)):
            total += Decimal(num) * (Decimal(10) ** _NUM_CJK_UNIT[unit])
        if m.group(2):
            total += Decimal(m.group(2))
        add([_canon(total)])
    return have


# "93/93 checks pass" is one fact, and "all 93 checks pass" carries it.
_NUM_SAME_OVER_RE = re.compile(r"(?<![\d.,/])(\d+(?:[.,]\d+)?)/\1(?![\d.,/])")


def _number_needs(text):
    """[(shown, {acceptable canonical values}, times)] for the numbers of the
    ENGLISH prose that its translation must carry, in order, one entry per
    value. `times`: how often the value must be there. A value written with a
    decimal part or a magnitude, or of 100 and more (a year aside), must be
    there as often as the English has it -- a table that drops "$15.62" from
    one row is not saved by the same price standing in the next row. Smaller
    whole numbers and years repeat in prose and get folded together by a
    good translation ("12 … the 12" -> "12 … them"): those are needed once."""
    from decimal import Decimal
    prose = _NUM_ISO_DATE_RE.sub(r"\1 ; \3", _number_prose(text))
    prose = _NUM_SAME_OVER_RE.sub(r"\1 of as many", prose)
    need, index = [], {}
    for shown, values, glued, exp, pm, raw, ordinal in _num_scan(prose):
        if glued:
            continue
        whole = len(values) > 1 or not re.search(r"[.,]", raw)
        if ordinal:
            continue                          # "the 200th time", "a 48th": idiom
        for v in values:
            integral = v == v.to_integral_value()
            if whole and integral and v < 10:
                continue                      # 5, 1M, the parts of 4.0.1: may be a word
            alts = {_canon(v * (Decimal(10) ** exp)) if exp and len(values) == 1
                    else _canon(v)}
            if pm and integral and 1 <= v <= 12:
                alts.add(str(int(v) % 12 + (12 if pm == "p" else 0)))
            key = min(alts)
            counted = len(values) == 1 and not pm and (
                bool(exp) or not integral or (v >= 100 and not 1900 <= v <= 2100))
            if key in index:
                if counted:
                    need[index[key]][2] += 1
                continue
            index[key] = len(need)
            need.append([shown if len(values) == 1 else _canon(v), alts, 1])
    return [tuple(n) for n in need]


def number_requirements(text):
    """[(shown, {acceptable canonical values})]: _number_needs() without the
    counts (the numbers to name to the model)."""
    return [(shown, alts) for shown, alts, _n in _number_needs(text)]


def number_deltas(src, out, lang):
    """The numbers of the English `src` that the translation `out` does not
    carry (or carries fewer times than it must), as written in the English,
    in order (see the block comment and _number_needs)."""
    have = number_values(out)
    lost = [shown for shown, alts, times in _number_needs(src)
            if max(have.get(a, 0) for a in alts) < times]
    sp, op = _number_prose(src), _number_prose(out)
    for name, rx in _NUM_TEMP:
        if rx.search(sp) and not rx.search(op):
            lost.append(name)
    return lost


def _fm_prose(fm_text, site):
    """The translated frontmatter fields of a page as one prose string."""
    if not fm_text:
        return ""
    try:
        fm = yaml.safe_load(fm_text)
    except yaml.YAMLError:
        return ""
    if not isinstance(fm, dict):
        return ""
    parts = []
    for k in site.translate_fields:
        v = fm.get(k)
        if isinstance(v, str):
            parts.append(v)
        elif isinstance(v, list):
            parts += [x for x in v if isinstance(x, str)]
    return "\n".join(parts)


def _field_text(value):
    """A frontmatter field value (a string or a list of strings) as prose."""
    if isinstance(value, list):
        return "\n".join(x for x in value if isinstance(x, str))
    return value if isinstance(value, str) else ""


def number_problems(src_text, out_text, lang, site):
    """Numbers of a whole page (body + translated frontmatter fields) that its
    translation does not carry ANYWHERE. The coarse page-level view; the run
    and `repair` judge block by block (number_repair_plan)."""
    sfm, sbody = split_frontmatter(src_text)
    ofm, obody = split_frontmatter(out_text)
    return number_deltas(sbody + "\n" + _fm_prose(sfm, site),
                         obody + "\n" + _fm_prose(ofm, site), lang)


# --------------------------------------------------------- section baseline
# The unit of reuse is an <h2> section: the same top-level cut split_chunks()
# makes, and the one a translation keeps (the h2 count is verified). Each
# manifest entry records, for the sibling it describes, the hash of the
# ENGLISH section every sibling section was made from (`src_sections`) and of
# every translated frontmatter field (`src_fields`). When the English changes,
# a section whose English hash is unchanged keeps the sibling's text -- hand
# corrections included -- and only the changed sections go to the model.
def _comment_ranges(text):
    """[(start, end)] of the complete HTML comments of `text`, found the way
    mask_code_spans finds them: one pass over CODE_SPAN_RE, so a `<!--` inside
    a code span or a fence is code, and one that never closes is no comment."""
    return [(m.start(), m.end()) for m in CODE_SPAN_RE.finditer(text)
            if m.group(0).startswith("<!--")]


def _in_comment(ranges, pos):
    """True when a cut at offset `pos` would fall inside a comment."""
    return any(a < pos < b for a, b in ranges)


def h2_sections(body):
    """Body text cut before every line that starts with <h2 (stripped, empty
    pieces dropped). Text before the first <h2> is the first section."""
    out, cur, pos = [], [], 0
    ranges = _comment_ranges(body)
    for line in body.split("\n"):
        if line.lstrip().startswith("<h2") and cur and not _in_comment(ranges, pos):
            out.append("\n".join(cur))
            cur = [line]
        else:
            cur.append(line)
        pos += len(line) + 1
    if cur:
        out.append("\n".join(cur))
    return [x.strip() for x in out if x.strip()]


def section_sha(text):
    return sha256_text(text.strip())[:16]


# Inside a section whose English changed, the unit is a BLOCK: blank-line
# separated text, merged while a <pre>, a fence, a table, a list, a figure, an
# <svg> or a <div> is still open (so a block is never half a code listing).
# Blocks align between English and sibling in nearly every pair, and many
# pages have no <h2> at all -- for those the section is the whole page, so the
# block is what keeps a hand fix.
_BLOCK_TAGS = ("pre", "table", "ul", "ol", "figure", "svg", "div",
               "blockquote", "details", "dl", "style", "script")


def text_blocks(text):
    out, cur = [], []
    ranges = _comment_ranges(text)
    end = 0
    for part in re.split(r"(\n\s*\n)", text):
        end += len(part)
        if not part.strip():
            continue
        cur.append(part)
        joined = "\n\n".join(cur)
        if md_fence_count(joined) % 2 == 0 and not _in_comment(ranges, end) and all(
                len(re.findall(rf"<{t}[\s>]", joined, re.I))
                <= len(re.findall(rf"</{t}>", joined, re.I)) for t in _BLOCK_TAGS):
            out.append(joined.strip())
            cur = []
    if cur:
        out.append("\n\n".join(cur).strip())
    return out


def field_sha(value):
    return sha256_text(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                  default=str))[:16]


def _fm_dict(fm_text):
    if not fm_text:
        return {}
    try:
        d = yaml.safe_load(fm_text)
    except yaml.YAMLError:
        return {}
    return d if isinstance(d, dict) else {}


# ---------------------------------------------- frontmatter the tool keeps
# A page's frontmatter can hold text the tool does not translate: only the
# fields named in `translate_fields` are sent to the model, and only plain
# strings or lists of strings. A page whose template is driven by its
# frontmatter (headline, lede, intro, seat lists: nested text) is translated
# by a person, in the copy. Building the copy's frontmatter from the English
# page (which is what a translation does) would put ENGLISH back over that
# text in every such copy. The rule: text the tool cannot translate
# is the copy's own. It is kept; when its English changes, the copy keeps its
# text and the pair is flagged for a person (never English over a translation,
# never silently stale).
_FM_ADDRESS_RE = re.compile(r"^(?:https?:|mailto:|/|#)\S*$|^\S+\.[A-Za-z0-9]{2,5}$")


def fm_leaf_shas(fm):
    """{pointer: hash} of every leaf AND every list of a frontmatter mapping:
    what the English said when a copy was made (manifest `src_fm`)."""
    out = {}

    def walk(node, path):
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, path + [k])
            return
        out[make_pointer(path)] = field_sha(node)
        if isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, path + [i])

    walk(fm if isinstance(fm, dict) else {}, [])
    return out


def fm_get(fm, pointer):
    """The node a pointer names, or None."""
    node = fm
    try:
        for part in split_pointer(pointer):
            node = node[int(part)] if isinstance(node, list) else node[part]
    except (KeyError, IndexError, ValueError, TypeError, CatalogError):
        return None
    return node


def merge_own_frontmatter(en, merged, own, base, translated, flagged=None):
    """-> (frontmatter, behind). `merged` is the new frontmatter (the English
    page's, with the translated fields in place); `own` is the copy's current
    frontmatter; `base` the copy's `src_fm` (may be empty: nothing recorded).

    For every field outside `translated`:
      * a string of the copy that differs from the English is the copy's own
        text and stays -- unless `base` shows it was simply the older English
        (then the new English replaces it), or it is an address or file name;
      * if the English behind an own string changed since `base`, the string
        still stays and its pointer goes to `behind` ({pointer: hash of the
        copy's text}) for a person; a pointer in `flagged` whose copy text
        has changed since it was flagged counts as dealt with;
      * lists pair item by item; when the lengths differ the copy's list
        stays (flagged if its English changed);
      * anything else (dates, numbers, flags, addresses) is the English value;
      * a key only the copy has stays, unless `base` says the English had it
        (then the English removed it)."""
    flagged = flagged or {}
    behind = {}

    def own_text(o, e):
        return (isinstance(o, str) and isinstance(e, str) and o.strip() and o != e
                and not _FM_ADDRESS_RE.match(o.strip()))

    def changed(ptr, e, o):
        """The English at `ptr` moved on since the copy's text was written."""
        b = base.get(ptr)
        if b is None or b == field_sha(e):
            return False
        if ptr in flagged and flagged[ptr] != field_sha(o):
            return False                  # a person has edited it since the flag
        behind[ptr] = field_sha(o)
        return True

    def node(e, o, path):
        ptr = make_pointer(path)
        if isinstance(e, dict) and isinstance(o, dict):
            d = {k: (node(v, o[k], path + [k]) if k in o else v) for k, v in e.items()}
            for k, v in o.items():
                if k not in e and make_pointer(path + [k]) not in base:
                    d[k] = v
            return d
        if isinstance(e, list) and isinstance(o, list):
            if len(e) == len(o):
                return [node(a, b, path + [i]) for i, (a, b) in enumerate(zip(e, o))]
            if base.get(ptr) == field_sha(o):
                return e                  # the copy held the older English list
            changed(ptr, e, o)
            return o
        if own_text(o, e):
            if base.get(ptr) == field_sha(o):
                return e                  # the copy held the older English text
            changed(ptr, e, o)
            return o
        return e

    out = dict(merged)
    for k, v in en.items():
        if k in translated or k not in own:
            continue
        out[k] = node(v, own[k], [k])
    for k, v in own.items():
        if k not in en and k not in out and make_pointer([k]) not in base:
            out[k] = v
    return out, behind


def section_baseline(site, source_text, out_text):
    """{src_sections, src_fields} tying `out_text` to the English `source_text`
    it translates, or {} when the two do not cut into the same number of
    sections (then no section of it can be reused safely)."""
    sfm, sbody = split_frontmatter(source_text)
    _, obody = split_frontmatter(out_text)
    secs = h2_sections(sbody)
    if len(secs) != len(h2_sections(obody)):
        return {}
    efm = _fm_dict(sfm)
    blocks = []
    for en, tr in zip(secs, h2_sections(obody)):
        eb = text_blocks(en)
        blocks.append([section_sha(b) for b in eb]
                      if len(eb) == len(text_blocks(tr)) else None)
    return {"src_sections": [section_sha(x) for x in secs],
            "src_blocks": blocks,
            "src_fields": {k: field_sha(efm[k]) for k in site.translate_fields
                           if k in efm},
            "src_fm": fm_leaf_shas(efm)}


def strip_lang_prefix(text, lang, site):
    """Undo rewrite_internal_links() on a reused section, so the link pass
    after assembly decides every /<lang>/ prefix afresh."""
    if not site.link_dirs:
        return text
    return re.sub(rf'{LINK_OPEN}/{re.escape(lang)}/((?:{link_dirs_pattern(site)})/)',
                  r'\1/\2', text)


def _replaced_pairs(old_shas, new_shas):
    """[(old index, new index)] for the entries a one-for-one edit replaced:
    a run of n old entries that became n new ones between unchanged
    neighbours. Inserted and deleted entries have no partner."""
    import difflib
    pairs = []
    sm = difflib.SequenceMatcher(a=old_shas, b=new_shas, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "replace" and i2 - i1 == j2 - j1:
            pairs += list(zip(range(i1, i2), range(j1, j2)))
    return pairs


def reuse_plan(site, entry, source_text, sibling_text, lang):
    """-> (reuse, reason). reuse = {"sections": {en_sha: text}, "blocks":
    {en_block_sha: text}, "fields": {key: value}, "prev": {en_sha: text},
    "prev_fields": {key: value}, "total": n_sections, "blocks_changed": n,
    "blocks_kept": n}.

    sections / blocks / fields: the parts of the current sibling whose English
    is unchanged since the sibling was made. They are kept exactly as they
    are, hand corrections and hand-made markup included: their English did
    not change, so nothing about them is this run's to redo. Blocks are
    offered only inside sections that changed.

    prev / prev_fields: the sibling's current text for a part whose English
    DID change (matched one for one, see _replaced_pairs). It is re-translated;
    the old text is only put back if the new translation loses a number.

    (None, reason) when the entry has no usable baseline."""
    ref = (entry or {}).get("src_sections")
    if not isinstance(ref, list) or not ref:
        return None, "no section baseline"
    sfm, sbody = split_frontmatter(sibling_text)
    sib = [strip_lang_prefix(t, lang, site) for t in h2_sections(sbody)]
    if len(sib) != len(ref):
        return None, (f"sibling has {len(sib)} section(s), its baseline "
                      f"{len(ref)}")
    by_sha = {}
    for sha, text in zip(ref, sib):
        by_sha.setdefault(sha, text)
    efm_text, ebody = split_frontmatter(source_text)
    en = h2_sections(ebody)
    en_shas = [section_sha(t) for t in en]
    # A part whose copy lacks a glossary term (or its fixed form) is not kept:
    # it is translated again. A part that already carries every term stays.
    sections = {sha: by_sha[sha] for sha, t in zip(en_shas, en)
                if sha in by_sha and not gl_lacks(site, t, by_sha[sha], lang)}
    ref_blocks = entry.get("src_blocks")
    if not (isinstance(ref_blocks, list) and len(ref_blocks) == len(ref)):
        ref_blocks = [None] * len(ref)
    sib_blocks = []           # per old section: its blocks, or None (not aligned)
    pool = {}
    for shas, text in zip(ref_blocks, sib):
        tb = text_blocks(text) if isinstance(shas, list) else None
        if tb is None or len(tb) != len(shas):
            sib_blocks.append(None)
            continue
        sib_blocks.append(tb)
        for bsha, btext in zip(shas, tb):
            pool.setdefault(bsha, btext)
    blocks, prev, changed = {}, {}, 0
    for text in en:
        if section_sha(text) in sections:
            continue
        for b in text_blocks(text):
            changed += 1
            if section_sha(b) in pool and not gl_lacks(site, b, pool[section_sha(b)], lang):
                blocks[section_sha(b)] = pool[section_sha(b)]
    for i, j in _replaced_pairs(list(ref), en_shas):
        if en_shas[j] in sections:
            continue
        prev.setdefault(en_shas[j], sib[i])
        if sib_blocks[i] is None:
            continue
        new_b = [section_sha(b) for b in text_blocks(en[j])]
        for bi, bj in _replaced_pairs(list(ref_blocks[i]), new_b):
            if new_b[bj] not in blocks:
                prev.setdefault(new_b[bj], sib_blocks[i][bi])
    fields, prev_fields = {}, {}
    ref_fields = entry.get("src_fields") or {}
    efm, sfm_d = _fm_dict(efm_text), _fm_dict(sfm)
    for k in site.translate_fields:
        if k not in efm or k not in sfm_d:
            continue
        if isinstance(efm[k], list) and (not isinstance(sfm_d[k], list)
                                         or len(sfm_d[k]) != len(efm[k])):
            continue
        if (ref_fields.get(k) or (entry.get("src_fm") or {}).get(make_pointer([k]))) \
                == field_sha(efm[k]) and not gl_lacks(
                    site, _field_text(efm[k]), _field_text(sfm_d[k]), lang):
            fields[k] = sfm_d[k]
        elif type(sfm_d[k]) is type(efm[k]):
            prev_fields[k] = sfm_d[k]
    return {"sections": sections, "blocks": blocks, "fields": fields,
            "prev": prev, "prev_fields": prev_fields,
            "total": len(en), "blocks_changed": changed,
            "blocks_kept": sum(1 for t in en if section_sha(t) not in sections
                               for b in text_blocks(t) if section_sha(b) in blocks)
            }, None


def number_repair_plan(site, source_text, sibling_text, lang):
    """-> (plan, reason) for a sibling that follows the CURRENT English but
    does not carry all of its numbers. plan is a reuse_plan()-shaped dict that
    keeps everything except the affected parts (a block; the whole section
    when its blocks do not line up with the English; a frontmatter field),
    whose current text is in `prev` / `prev_fields`, plus "lost": the numbers
    in question and "parts": how many parts are affected. (None, None) when
    nothing is missing; (None, reason) when the page cannot be cut the same
    way as its English.

    A number counts as missing from a block when the block does not carry it
    as often as its English does (see _number_needs) AND the block with its
    two neighbours does not either: a translation may move a sentence to the
    paragraph before or after, and that is not a loss. (The whole
    section is too wide a net: two pages in five have no <h2>, so their one
    section is the page, and "51" somewhere on the page says nothing about
    the paragraph that dropped "51 requests".)"""
    efm_text, ebody = split_frontmatter(source_text)
    sfm_text, sbody = split_frontmatter(sibling_text)
    en = h2_sections(ebody)
    sib = [strip_lang_prefix(t, lang, site) for t in h2_sections(sbody)]
    efm, sfm_d = _fm_dict(efm_text), _fm_dict(sfm_text)
    fields, prev_fields, lost_all, parts = {}, {}, [], 0
    for k in site.translate_fields:
        if k not in efm or k not in sfm_d or type(sfm_d[k]) is not type(efm[k]):
            continue
        if isinstance(efm[k], list) and len(sfm_d[k]) != len(efm[k]):
            continue
        fl = number_deltas(_field_text(efm[k]), _field_text(sfm_d[k]), lang)
        if fl:
            prev_fields[k] = sfm_d[k]
            lost_all += fl
            parts += 1
        else:
            fields[k] = sfm_d[k]
    if len(en) != len(sib):
        if number_deltas(ebody, sbody, lang) or prev_fields:
            return None, (f"the page has {len(sib)} section(s), its English "
                          f"{len(en)}")
        return None, None
    sections, blocks, prev = {}, {}, {}
    for e, t in zip(en, sib):
        eb, tb = text_blocks(e), text_blocks(t)
        if len(eb) != len(tb):
            sec_lost = number_deltas(e, t, lang)
            if sec_lost:                   # blocks do not line up: the section is the unit
                prev[section_sha(e)] = t
                lost_all += sec_lost
                parts += 1
            else:
                sections.setdefault(section_sha(e), t)
            continue
        hit = False
        for j, (be, bt) in enumerate(zip(eb, tb)):
            bl = number_deltas(be, bt, lang)
            if bl:
                # ...unless the sentence only moved next door: then the three
                # blocks together still carry everything the English three do
                moved = number_deltas("\n\n".join(eb[max(0, j - 1):j + 2]),
                                      "\n\n".join(tb[max(0, j - 1):j + 2]), lang)
                bl = [d for d in bl if d in moved]
            if bl:
                prev[section_sha(be)] = bt
                lost_all += bl
                parts += 1
                hit = True
            else:
                blocks.setdefault(section_sha(be), bt)
        if not hit:
            sections.setdefault(section_sha(e), t)
    if not prev and not prev_fields:
        return None, None
    for sha in prev:                       # an affected part is never also "kept"
        blocks.pop(sha, None)
        sections.pop(sha, None)
    changed = sum(1 for t in en if section_sha(t) not in sections for _ in text_blocks(t))
    lost_all = list(dict.fromkeys(lost_all))
    return {"sections": sections, "blocks": blocks, "fields": fields,
            "prev": prev, "prev_fields": prev_fields, "total": len(en),
            "blocks_changed": changed,
            "blocks_kept": sum(1 for t in en if section_sha(t) not in sections
                               for b in text_blocks(t) if section_sha(b) in blocks),
            "lost": lost_all, "parts": parts}, None


# Structural markers whose count must survive translation byte-for-byte.
# Shared by the per-chunk retry contract (translate_chunk) and the whole-document
# gate (verify_structure) so the two can never drift apart: every invariant the
# document is REJECTED for is an invariant a chunk gets RETRIED for first.
STRUCTURE_CHECKS = [
    ("headings h2/h3", r"<h[23][\s>]"),
    ("svg open", r"<svg[\s>]"), ("svg close", r"</svg>"),
    ("code blocks open", r"<pre><code>"), ("code blocks close", r"</code></pre>"),
    ("inline code", r"<code[\s>]"),
    ("tables open", r"<table[\s>]"), ("tables close", r"</table>"),
    ("figures open", r"<figure[\s>]"), ("figures close", r"</figure>"),
    ("images", r"<img[\s>]"),
    ("links", r'href="'), ("src attrs", r'src="'),
    ("markdown links", r"\]\([^()\s]+"),
    ("style blocks", r"<style[\s>]"), ("script blocks", r"<script[\s>]"),
    ("svg path d=", r'd="'), ("svg text elements", r"<text[\s>]"),
]


# Markdown inline code is protected structure too, and on a Markdown site it
# outnumbers HTML <code> by an order of magnitude. mask_code_spans() hides it
# from the model, so a span can only go missing when the model dissolves its
# placeholder -- which is exactly what this contract catches.
#
# It is a LOSSLESSNESS check, not a count equality: every source span's text
# must still appear inside a span of the output, with the same multiplicity. A
# span whose text is gone was translated or dropped (for example
# `Ctrl (Left) + Shift (Left) + F9` -> `Strg (Links) + Shift (Links) + F9`, or
# `config.toml` -> prose). An ADDED span is not a loss -- models wrap
# translated terms in backticks on their own, and failing a page
# for that would report damage that is not damage.
MD_INLINE_CODE_RE = re.compile(r"(?<!`)`([^`\n]+)`(?!`)")
# Fenced blocks are excluded from the count: a fence's contents are code the
# model may reflow (and a fence with a blank line inside can straddle two
# chunks, where a per-chunk count would otherwise see two half-fences).
MD_FENCE_RE = re.compile(r"(?ms)^```[^\n]*\n.*?(?:^```[ \t]*$|\Z)")
MD_STRUCTURE_CHECK = ("markdown inline code", MD_INLINE_CODE_RE)

# Fence DELIMITERS are structure too: a copy can pass every other check while
# an English ```text block has been dissolved into prose (fence 14 -> 12).
# Counted on the whole body only -- never per chunk, for the same reason
# MD_FENCE_RE exists: a block can straddle a chunk boundary, where a per-chunk
# count would see two half-fences and burn rig time on a false retry.
MD_FENCE_COUNT_RE = re.compile(r"(?m)^```[^`\n]*$")


def md_fence_count(text):
    """Number of fenced-block delimiter lines (open + close) in a body."""
    return len(MD_FENCE_COUNT_RE.findall(text))


def md_inline_spans(text):
    """The inner text of every Markdown inline code span, fences excluded."""
    return MD_INLINE_CODE_RE.findall(MD_FENCE_RE.sub("", text))


def md_code_deltas(src, out):
    """[(name, expected, preserved)] for source Markdown spans that did not
    survive translation verbatim. Empty list == nothing protected was lost."""
    want, got = {}, {}
    for t in md_inline_spans(src):
        want[t] = want.get(t, 0) + 1
    for t in md_inline_spans(out):
        got[t] = got.get(t, 0) + 1
    total = sum(want.values())
    lost = sum(max(0, n - got.get(t, 0)) for t, n in want.items())
    if not lost:
        return []
    return [("markdown inline code", total, total - lost)]


# HTML start-tag SHAPES are structure too. The count checks above cannot see a
# tag that is still present but mangled -- an MT model may glue prose onto a
# tag name (`<td无需...`), dropping `=` or a closing quote
# in an attribute (`<strong class-step-title">`), escaping quotes (`class=\"x\"`),
# closing an attribute with a curly quote, turning `&lt;id&gt;` into a raw
# `<id>`, and leaking its own `<tfspan i="N">` placeholders. All of those change
# a start tag's (name, attribute-names) pair, so the invariant is: the multiset
# of those pairs in the output is accounted for by the source's. Attribute VALUES are prose
# (alt, title) and are deliberately not compared.
HTML_START_TAG_RE = re.compile(r"<([A-Za-z][^\s>/]*)([^<>]*)>")
HTML_UNTERMINATED_RE = re.compile(r"<[A-Za-z][^<>]*(?=<|\Z)")
HTML_ATTR_RE = re.compile(r"""\s*([^\s=]+)(?:\s*=\s*("[^"]*"|'[^']*'|[^\s"'>]+))?""")


def _without_code(text):
    text = MD_FENCE_RE.sub("", text)
    return MD_INLINE_CODE_RE.sub("", text)


def html_tag_shapes(text):
    """Counter of (tag, sorted attribute names) for every start tag outside
    Markdown code. A broken quote leaves junk attribute names, so it shows."""
    shapes = {}
    body = _without_code(text)
    # A `<` + letter that never reaches its `>` before the next `<` (or the
    # end) is a tag the model ate: `<p<prose>...`. It matches no start tag
    # above, so it would otherwise be invisible.
    for _ in HTML_UNTERMINATED_RE.finditer(body):
        shapes[("<unterminated>", ())] = shapes.get(("<unterminated>", ()), 0) + 1
    for m in HTML_START_TAG_RE.finditer(body):
        attrs = sorted(a.group(1).lower() for a in HTML_ATTR_RE.finditer(m.group(2))
                       if a.group(1) not in ("/",))
        key = (m.group(1).lower(), tuple(attrs))
        shapes[key] = shapes.get(key, 0) + 1
    return shapes


def html_shape_deltas(src, out):
    """[(name, tags_in_output, well_formed)] when the output has a start tag
    the source cannot account for: an unknown tag name, or attribute names that
    are not a subset of some source tag of that name. Dropping an attribute
    (older translations lost width/height, th scope) is tolerated; inventing or
    corrupting one is not. Missing tags are the count checks' job."""
    want, got = html_tag_shapes(src), html_tag_shapes(out)
    allowed = {}
    for (tag, attrs) in want:
        allowed.setdefault(tag, []).append(set(attrs))
    layout = {"dir", "lang", "text-anchor"}
    bad = sum(n for (tag, attrs), n in got.items()
              if not any(set(attrs) - layout <= a for a in allowed.get(tag, [])))
    if not bad:
        return []
    total = sum(got.values())
    return [("html tag/attribute shapes", total - bad, total)]


# Open/close balance per tag: a stray `</ul>`, a `<td></tr>`, a `</pre></p>` or a
# `<a>` never closed leave every COUNT above intact. What matters is that the
# output's (opens - closes) per tag equals the source's, so a source chunk that
# legitimately ends mid-list is not rejected.
BALANCE_TAGS = ("ul", "ol", "li", "p", "span", "strong", "em", "a", "td", "th",
                "tr", "table", "figure", "figcaption", "div", "pre", "code")


def html_balance_deltas(src, out):
    s_, o_ = _without_code(src), _without_code(out)
    deltas = []
    for t in BALANCE_TAGS:
        a = len(re.findall(rf"<{t}[\s>]", s_)) - len(re.findall(rf"</{t}>", s_))
        b = len(re.findall(rf"<{t}[\s>]", o_)) - len(re.findall(rf"</{t}>", o_))
        if a != b:
            deltas.append((f"unbalanced <{t}>", a, b))
    return deltas


# Block-level tags must come back one for one. The counts above only knew
# headings, tables, figures, code and links, and the balance check compares
# opens minus closes -- so a chunk returned with EVERY <p>, <ul> and <li>
# stripped (0 - 0 = 0) passed all of it. Inline emphasis (<em>, <strong>) is
# deliberately not counted: the model merges and drops it in one page in five
# and that is not damage.
BLOCK_TAGS_COUNTED = ("p", "ul", "ol", "li", "thead", "tbody", "tr", "td", "th",
                      "blockquote", "div", "figcaption", "details", "summary",
                      "dl", "dt", "dd", "h1", "h4", "h5", "h6")
MD_HEADING_RE = re.compile(r"(?m)^#{1,6} ")

# English function words that none of the target languages uses. A real
# translation carries almost none of them (a quoted title, a prompt to copy);
# an echo carries as many as its source.
_EN_STOP_RE = re.compile(
    r"\b(?:the|and|of|that|this|with|which|from|have|are|is|you|your|it|they|their|"
    r"there|when|what|would|could|should|about|into|than|these|those|been|were|its|"
    r"because|while|where)\b", re.I)
ECHO_MIN_STOPWORDS = 10       # below this a segment is too short to judge
ECHO_RATIO = 0.8              # share of the source's function words still there


def mostly_english(src, out):
    """True when `out` still reads as the English `src`: for the Latin-script
    targets (es pt fr de ...) there is no script to test, and the id/vi/tr
    evidence guard passes as soon as one word of the language shows up."""
    a = len(_EN_STOP_RE.findall(_number_prose(src)))
    if a < ECHO_MIN_STOPWORDS:
        return False
    return len(_EN_STOP_RE.findall(_number_prose(out))) >= ECHO_RATIO * a


NSFW_RE = re.compile(r"nsfw", re.I)


def nsfw_introduced(src, out):
    """The site's content rule: a translation never says "NSFW" unless its
    English does (an article says "the adult test")."""
    return bool(NSFW_RE.search(out)) and not NSFW_RE.search(src)


RAW_BLOCK_RE = re.compile(r"<(style|script)\b[^>]*>.*?</\1>", re.S | re.I)


def raw_block_deltas(src, out):
    """The <style>/<script> blocks of `out` that are not, whitespace aside, a
    block of `src`. Such a block is code: it is never translated, so a copy's
    must be its English's."""
    def blocks(text):
        return [re.sub(r"\s+", " ", m.group(0)).strip() for m in RAW_BLOCK_RE.finditer(text)]
    have = _multiset(blocks(src))
    bad = []
    for b in blocks(out):
        if have.get(b, 0) > 0:
            have[b] -= 1
        else:
            bad.append(b[:60])
    return bad


ACTIVE_CONTENT_PATTERNS = (
    ("inline event handler", r"<[a-zA-Z][^>]*\son[a-z]+\s*="),
    ("javascript: URL", r"""\b(?:href|src|action|formaction)\s*=\s*["']?\s*javascript:"""),
    ("srcdoc attribute", r"<[a-zA-Z][^>]*\ssrcdoc\s*="),
    ("<iframe>", r"<iframe\b"),
    ("<object>", r"<object\b"),
    ("<embed>", r"<embed\b"),
)


def active_content_deltas(src, out):
    """[(name, in the English, in the translation)] for active content the
    translation has more of than its English: inline event handlers,
    javascript: URLs, srcdoc, <iframe>, <object>, <embed>. Tag counts can
    match while a model adds an `onclick`, so these are counted on their own;
    Markdown passes raw HTML through, so the build would publish them."""
    deltas = []
    for name, pat in ACTIVE_CONTENT_PATTERNS:
        rx = re.compile(pat, re.I)
        a, b = len(rx.findall(src)), len(rx.findall(out))
        if b > a:
            deltas.append((f"active content: {name} not in the English", a, b))
    return deltas


def structure_deltas(src, out):
    """[(name, expected, got)] for every marker whose count changed, HTML and
    Markdown both. Empty list == structurally faithful.

    Callers pass BODY text: the frontmatter is translated field-by-field
    through its own pipeline and is never masked, so judging a body marker
    there would reject a page for drift nothing protects."""
    deltas = []
    for name, pat in STRUCTURE_CHECKS:
        a, b = count(src, pat), count(out, pat)
        if a != b:
            deltas.append((name, a, b))
    s_, o_ = _without_code(src), _without_code(out)
    for t in BLOCK_TAGS_COUNTED:
        a, b = count(s_, rf"<{t}[\s>]"), count(o_, rf"<{t}[\s>]")
        if a != b:
            deltas.append((f"<{t}> tags", a, b))
    a, b = len(MD_HEADING_RE.findall(s_)), len(MD_HEADING_RE.findall(o_))
    if a != b:
        deltas.append(("markdown headings", a, b))
    a, b = md_fence_count(src), md_fence_count(out)
    if a % 2 == 0 and a != b:        # (an odd count is a chunk that ends inside a fence)
        deltas.append(("markdown fences", a, b))
    if raw_block_deltas(src, out):
        deltas.append(("style/script blocks that differ from the English", 0,
                       len(raw_block_deltas(src, out))))
    if nsfw_introduced(src, out):
        deltas.append(("the word NSFW (not in the English)", 0,
                       len(NSFW_RE.findall(out))))
    deltas += active_content_deltas(src, out)
    deltas += md_code_deltas(src, out)
    deltas += html_shape_deltas(src, out)
    deltas += html_balance_deltas(src, out)
    return deltas


# ------------------------------------------------------------ the prose itself
# The checks above judge markup, links and numbers. These judge what a reader
# meets between the tags: a paragraph left in English inside a translated page,
# a paragraph cut off or emptied, the model stuck repeating itself, or the
# model talking about its job. Each is narrow on purpose: a false alarm keeps
# a good page from being published.
_NOT_PROSE_RE = re.compile(r"(?ms)^```.*?(?:^```[ \t]*$|\Z)|<(pre|code|style|script|svg|blockquote)\b"
                           r"[^>]*>.*?</\1>|<!--.*?-->")
_BLOCK_EDGE_RE = re.compile(r"(?i)</?(?:p|li|h[1-6]|ul|ol|table|tr|td|th|div|figure|"
                            r"figcaption|summary|details|dt|dd)\b[^>]*>|<br\s*/?>|\n[ \t]*\n|\||"
                            r"\n(?=[ \t]*(?:[-*+] |\d+\. |#{1,6} |\|))")
_EMPTY_BLOCK_RE = re.compile(r"(?i)<(p|li|h[2-6]|figcaption)\b[^>]*>(?:\s|&nbsp;)*</\1>")
CHATTER_RE = re.compile(
    r"(?im)^(?:[>*_# \t]|<p>)*(?:(?:sure|certainly|okay)[,!.:] *)?(?:"
    r"here(?: is|'s| are) (?:the |your |my )?(?:translation|translated)|"
    r"translat(?:ion|ed text) *:|i(?: have|'ve) translated|as an ai\b|"
    r"note: i(?: have|'ve)? (?:kept|preserved|translated|left)|"
    r"hier ist die übersetzung|以下(?:は|が)(?:、)?(?:翻訳|日本語訳)|翻訳結果[:：]|"
    r"以下是(?:翻译|译文)(?=[:：]|[ \t]*(?:</p>)?$)|翻译如下|إليك الترجمة|فيما يلي الترجمة|"
    r"aquí (?:está|tienes) la traducción|voici la traduction|aqui está a tradução|"
    r"다음은 번역|번역 결과[:：]|вот перевод|berikut (?:adalah )?terjemahan|"
    r"dưới đây là bản dịch|işte çeviri)")


# Text a page quotes on purpose -- an image prompt, a line to paste, somebody's
# words -- stays English in every language: <em>/<q> spans, Markdown quotes.
_QUOTED_RE = re.compile(r"(?s)<(em|q)\b[^>]*>.*?</\1>|(?m:^[ \t]*>[^\n]*$)")
_QUOTE_STARTS = ('"', "\u201c", "&quot;", "(", "Prompt:", "- \"")


@functools.lru_cache(maxsize=512)       # one English page is judged once per language
def prose_blocks(text):
    """The visible text of every paragraph, list item, heading or cell."""
    out = []
    for piece in _BLOCK_EDGE_RE.split(_NOT_PROSE_RE.sub(" ", text)):
        piece = " ".join(re.sub(r"<[^>]*>", "", piece or "").split())
        if piece:
            out.append(piece)
    return tuple(out)


def _is_english_prose(block):
    return (len(re.findall(r"[A-Za-z]{2,}", block)) >= 10
            and len(_EN_STOP_RE.findall(block)) >= 4)


_SHORT_LOOP_RE = re.compile(r"(.{2,11}?)\1{7,}", re.S)
SHORT_LOOP_CHARS = 100        # a short unit must also fill this much


def repeated_run(text):
    """The unit of a stretch a model stuck in a loop writes inside one block:
    12 to 200 characters four times in a row, or a shorter one at least eight
    times over a hundred characters. Else ""."""
    if len(text) < 47:            # too short to hold either kind of loop
        return ""
    text = " ".join(re.sub(r"<[^>]*>", " ", text).split()) + " "
    # four copies of a unit repeat most of its 12-character windows: without
    # that many repeats there is nothing to look for (the fast way out)
    n_windows = len(text) - 11
    if n_windows - len({text[i:i + 12] for i in range(n_windows)}) < 20:
        return ""
    for m in _SHORT_LOOP_RE.finditer(text):
        if len(m.group(0)) >= SHORT_LOOP_CHARS and sum(c.isalpha() for c in m.group(1)) >= 2:
            return m.group(1).strip()
    seen = {}
    for i in range(len(text) - 11):
        at = seen.setdefault(text[i:i + 12], [])
        at.append(i)
        if len(at) < 4:
            continue
        a, b, c, d = at[-4:]
        n = b - a
        # rules and number rows repeat by nature: ask for words
        if (n == c - b == d - c and 12 <= n <= 200 and text[a:c + n] == text[b:d + n]
                and sum(ch.isalpha() for ch in text[a:b]) >= 6):
            return text[a:b].strip()
    return ""


def _runs(blocks):
    """(start, length) of every stretch of identical neighbouring blocks."""
    start = 0
    for i in range(1, len(blocks) + 1):
        if i == len(blocks) or blocks[i] != blocks[start]:
            yield start, i - start
            start = i


def loop_in(src, out):
    """What the translation repeats that the English does not, else "".
    Judged block by block: equal table cells and list items are content. A run
    of equal blocks is a loop only where the English at those places is
    different long prose, or where the copy has blocks the English has not and
    its run is longer than any of the English."""
    a, b = prose_blocks(src), prose_blocks(out)
    longest = max((n for _, n in _runs(a)), default=0)
    for i, n in _runs(b):
        if n < 4 or sum(c.isalpha() for c in b[i]) < 4:
            continue
        if len(b) > len(a) and n > longest:
            return b[i]
        if len(a) == len(b):
            here = a[i:i + n]
            if len(set(here)) > 1 and any(len(x) >= 40 for x in here):
                return b[i]
    unit = next((u for u in map(repeated_run, b) if u), "")
    return "" if unit and any(map(repeated_run, a)) else unit


def chatter_and_loops(src, out):
    """Problems any translated text can have, however short."""
    problems = []
    m = CHATTER_RE.search(out)
    if m and not CHATTER_RE.search(src):
        problems.append("model commentary in the translation: "
                        + repr(m.group(0).strip()[:40]))
    unit = loop_in(src, out)
    if unit:
        problems.append("the model repeated itself: " + repr(unit[:40]))
    return problems


def prose_problems(src, out):
    """chatter_and_loops plus what only a whole body shows. -> [problem]."""
    problems = chatter_and_loops(src, out)
    a, b = prose_blocks(src), prose_blocks(out)
    english = {x for x in prose_blocks(_QUOTED_RE.sub(" ", src))
               if _is_english_prose(x) and not x.startswith(_QUOTE_STARTS)}
    left = [x for x in prose_blocks(_QUOTED_RE.sub(" ", out)) if x in english]
    if left:
        problems.append(f"{len(left)} paragraph(s) left in English: {left[0][:50]!r}")
    empty = len(_EMPTY_BLOCK_RE.findall(out)) - len(_EMPTY_BLOCK_RE.findall(src))
    if empty > 0:
        problems.append(f"{empty} paragraph(s) or list item(s) came back empty")
    if len(a) == len(b):
        for x, y in zip(a, b):
            # a translation is rarely under a third of its English (Chinese,
            # the most compact, stays near 0.3); under a seventh is a cut-off
            if len(x) >= 80 and _is_english_prose(x) and len(y) < len(x) * 0.15:
                problems.append(f"paragraph cut off: {x[:40]!r} -> {y[:40]!r}")
                break
    return problems


def verify_structure(src, out, lang, site):
    problems = []
    injected, _ = glossary_deltas(src, out, site)
    if injected:
        problems.append("glossary term injected by model: " + ", ".join(injected))
    problems += glossary_problem(site, glossary_view(site, src),
                                 glossary_view(site, out), lang)
    # Both gates judge BODY text, so the two can never drift apart: every
    # invariant this document is rejected for is one a chunk was retried for
    # first. The frontmatter has its own field-by-field pipeline (and its own
    # span drift), so it is not judged by the body contract.
    _, src_body = split_frontmatter(src)
    _, out_body = split_frontmatter(out)
    for name, a, b in structure_deltas(src_body, out_body):
        problems.append(f"{name}: {a} -> {b}")
    # Fenced-block count, document level only (see MD_FENCE_COUNT_RE).
    fences_src = md_fence_count(src_body)
    fences_out = md_fence_count(out_body)
    if fences_src != fences_out and fences_src % 2:     # (even: structure_deltas has it)
        problems.append(f"markdown fences: {fences_src} -> {fences_out}")
    problems += link_target_problems(src_body, out_body, lang, site)
    problems += prose_problems(src_body, out_body)
    problems += ["address not in the English page: " + a
                 for a in foreign_addresses(src, out, lang)[:5]]
    if site.link_dirs:
        dirs = link_dirs_pattern(site)
        bare_src = count(src, rf'{LINK_OPEN}/(?:{dirs})/')
        bare_out = count(out, rf'{LINK_OPEN}/(?:{dirs})/')
        pref_out = count(out, rf'{LINK_OPEN}/{re.escape(lang)}/(?:{dirs})/')
        if pref_out + bare_out != bare_src:
            problems.append(
                f"internal links: source={bare_src}, output bare={bare_out}, "
                f"prefixed /{lang}/={pref_out}")
        body_at = frontmatter_end(out)
        for m in re.finditer(rf'{LINK_OPEN}/({dirs})/([^"/)\s]*)(/?)', out):
            link_dir, slug = m.group(2), m.group(3) or m.group(2)
            if _translation_exists(site, link_dir, slug, lang, m.start() < body_at):
                problems.append(f"link should be /{lang}/-prefixed: /{link_dir}/{slug}/")
        for m in re.finditer(rf'{LINK_OPEN}/{re.escape(lang)}/({dirs})/([^"/)\s]*)(/?)', out):
            link_dir, slug = m.group(2), m.group(3) or m.group(2)
            if not _translation_exists(site, link_dir, slug, lang, m.start() < body_at):
                problems.append(
                    f"link /{lang}/-prefixed but no translation: /{lang}/{link_dir}/{slug}/"
                    + (" (the copy exists, but the site builds no page at that address)"
                       if _translation_file(site, link_dir, slug, lang) else ""))
    if nsfw_introduced(src, out) and not nsfw_introduced(src_body, out_body):
        problems.append("the word NSFW (not in the English): 0 -> "
                        + str(len(NSFW_RE.findall(out))))     # in the frontmatter
    script_re = SCRIPT_CHECKS.get(lang)
    if script_re and not script_re.search(out):
        problems.append(f"output contains no {lang} script characters (echoed EN?)")
    elif echo_guard_failed(lang, len(re.findall(r"[A-Za-z]{3,}", src)), out):
        problems.append(f"output shows no sign of {lang} (echoed EN?)")
    elif mostly_english(src_body, out_body):
        problems.append("output is still mostly English (echoed EN?)")
    # size-ratio floor (from the proven wave-script gate)
    if len(out) < max(200, int(len(src) * 0.35)):
        problems.append(f"output suspiciously small ({len(out)} vs source {len(src)} chars)")
    return problems


def verify_new_parts(parts, fields, source_text, lang, site, out_text=None):
    """verify_structure() for a page that kept part of its sibling: only what
    this run translated is judged (`parts`: [(English, translation)] of the
    body, `fields`: the same for frontmatter fields).

    A kept part is the sibling's own text and its English did not change, so
    a deviation in it (a hand translation that dropped a code span, added
    emphasis or pointed a link at a localised page) is not this run's to
    undo: judging the whole page by it would re-translate the hand text or
    fail the page for good."""
    src = "\n\n".join(a for a, _ in parts)
    out = "\n\n".join(b for _, b in parts)
    fresh = out + "\n" + "\n".join(b for _, b in fields)
    problems = []
    injected = []
    for term in site.no_translate:
        n = len(_term_re(term).findall(fresh))
        if n and not term_on_page(term, source_text):
            injected.append(f"{term} (0 -> {n})")
    if injected:
        problems.append(GLOSSARY_PROBLEM_PREFIX + ", ".join(injected))
    problems += glossary_problem(site, src + "\n\n" + "\n\n".join(a for a, _ in fields),
                                 fresh, lang)
    for name, a, b in structure_deltas(src, out):
        problems.append(f"{name}: {a} -> {b}")
    problems += link_target_problems(src, out, lang, site)
    problems += prose_problems(src, out)
    problems += [p for p in chatter_and_loops(
        "\n".join(a for a, _ in fields), "\n".join(b for _, b in fields))
        if p not in problems]
    if out_text is not None and raw_block_deltas(source_text, out_text):
        problems.append("style/script blocks that differ from the English: "
                        + "; ".join(raw_block_deltas(source_text, out_text)[:3]))
    if out_text is not None:
        # the one check that looks at the kept parts too: an address the
        # English does not have is a dead link whoever wrote it
        problems += ["address not in the English page: " + a
                     for a in foreign_addresses(source_text, out_text, lang)[:5]]
    if nsfw_introduced(source_text, fresh):
        problems.append("the word NSFW (not in the English): 0 -> "
                        + str(len(NSFW_RE.findall(fresh))))
    if mostly_english(src, out):
        problems.append("output is still mostly English (echoed EN?)")
    words = len(re.findall(r"[A-Za-z]{3,}", re.sub(r"<[^>]*>", " ", _without_code(src))))
    if words >= 12:
        script_re = SCRIPT_CHECKS.get(lang)
        if script_re and not script_re.search(out):
            problems.append(f"output contains no {lang} script characters (echoed EN?)")
        elif echo_guard_failed(lang, words, out):
            problems.append(f"output shows no sign of {lang} (echoed EN?)")
        if len(out) < int(len(src) * 0.35):
            problems.append(f"output suspiciously small ({len(out)} vs source {len(src)} chars)")
    return problems


# ------------------------------------------------------ recovery from bleed
GLOSSARY_PROBLEM_PREFIX = "glossary term injected by model: "


# translate_chunk's own hard errors: the chunk already had three same-model
# attempts plus subdivision, so the only rung left is a DIFFERENT model.
CHUNK_STRUCTURE_ERRORS = ("body chunk structure mismatch", "body chunk still truncated")


def is_chunk_structure_error(exc):
    return isinstance(exc, RuntimeError) and str(exc).startswith(CHUNK_STRUCTURE_ERRORS)


def glossary_problems(problems):
    """The injected-glossary entries in a verify_structure() problem list."""
    return [p for p in problems if p.startswith(GLOSSARY_PROBLEM_PREFIX)]


# ------------------------------------------------------------ away fallback
# A second path for the days the local model cannot be used. Off unless the
# owner switches it on in the config ([defaults.away] or [sites.<name>.away],
# `enabled = true`), it only starts once something has waited `after_hours`,
# it is capped per run, and it prints what it is about to cost.
AWAY_AFTER_HOURS = 48
AWAY_MAX_CHARS = 200_000


def away_cost(away, chars):
    """"about N characters, about X USD", from the price in the config."""
    price = away.get("usd_per_million_tokens")
    text = f"about {chars:,} characters of English"
    if price is None:
        return text + " (set usd_per_million_tokens to see a price)"
    # about four characters to a token, read once and written once
    return text + f", about {chars / 4 * 2 * float(price) / 1e6:.2f} USD"


def waiting_hours(site, jobs, langs=(), files=None, cat_pending=0):
    """How long the oldest thing THIS run would translate has waited. What waits
    for a person (a protected or untracked copy) is no reason to use a cloud."""
    d = load_behind(site)
    since = [d["pairs"].get(manifest_key(j[0], j[1])) for j in jobs]
    if cat_pending:
        since += [d["catalogs"].get(f"{spec['out']}|{lang}")
                  for spec in catalog_specs(site) if _catalog_selected(spec, files)
                  for lang in langs if catalog_state(site, spec, lang)["pending"]]
    since = [t for t in since if isinstance(t, (int, float))]
    return (time.time() - min(since)) / 3600 if since else 0.0


def away_variant(site, jobs, langs=(), files=None, cat_pending=0):
    """The site pointed at the fallback service, or None (off, not configured
    properly, or nothing has waited long enough)."""
    away = site.away
    if not away:
        return None
    if not away.get("enabled"):
        print(f"a fallback to {away.get('model', '?')} is configured but off "
              "([away] enabled = false)", file=sys.stderr)
        return None
    need = [k for k in ("endpoint", "model", "api_key_env") if not away.get(k)]
    if need:
        print("the [away] fallback is missing: " + ", ".join(need), file=sys.stderr)
        return None
    hours = waiting_hours(site, jobs, langs, files, cat_pending)
    after = float(away.get("after_hours", AWAY_AFTER_HOURS))
    if hours < after:
        print(f"the fallback starts once something has waited {after:.0f} h "
              f"(oldest now: {hours:.0f} h)", file=sys.stderr)
        return None
    return site_variant(
        site, backend="openai", endpoint=away["endpoint"], model=away["model"],
        api_key_env=away["api_key_env"], api_key="", devices=None, device_options=None,
        prompt_template=away.get("prompt_template", "instruct"), fallback_model="",
        extra_params=dict(away.get("extra_params") or {}),
        temperature=away.get("temperature", 0.3),
        concurrency=int(away.get("concurrency", 4)))


def away_cap(site, jobs, langs, files, cat_pending):
    """Keep what fits under max_chars, oldest first, and say what it costs."""
    limit = int(site.away.get("max_chars", AWAY_MAX_CHARS))
    kept, used = [], 0
    for job in jobs:
        n = len(read_text(os.path.join(site.root, job[0])))
        if used + n > limit:
            continue
        kept.append(job)
        used += n
    if cat_pending:
        n = sum(len(t) for spec in catalog_specs(site) if _catalog_selected(spec, files)
                for lang in langs for _, t in catalog_state(site, spec, lang)["pending"])
        if used + n > limit:
            cat_pending = 0
        else:
            used += n
    print(f"AWAY: the local model cannot be used; sending {len(kept)} page job(s)"
          + (f" and {cat_pending} catalog text(s)" if cat_pending else "")
          + f" to {site.model} at {site.endpoint}: {away_cost(site.away, used)} "
          "(switch off with [away] enabled = false)", file=sys.stderr)
    return kept, cat_pending


def site_variant(site, **overrides):
    """A shallow copy of a SiteConfig with a few knobs changed, for a
    single page's recovery attempt. Never mutates the configured site."""
    v = copy.copy(site)
    for k, val in overrides.items():
        setattr(v, k, val)
    return v


def _checked(tr, source_text, lang, reuse, info=None, own=None):
    """translate_document_checked, passing `reuse` only when there is one (a
    translator stand-in need not know about reuse). `info["numbers"]` gets the
    number losses of this attempt (see Translator.number_losses)."""
    kw = {}
    if reuse:
        kw["reuse"] = reuse
    if own:
        kw["own"] = own
    res = tr.translate_document_checked(source_text, lang, **kw)
    if info is not None:
        info["numbers"] = list(getattr(tr, "number_losses", None) or [])
        info["fm_behind"] = dict(getattr(tr, "fm_behind", None) or {})
    return res


ADDRESS_PROBLEM_PREFIX = "address not in the English page: "


def own_text_address_problem(problems, own):
    """-> a message for a person when EVERY problem is an address that the
    copy's own frontmatter text already carries (text the tool never
    rewrites, see merge_own_frontmatter), else None. A second model cannot fix
    such a page: on 2026-12-16 the English About page moved a link inside
    `specialists[].text` and twelve copies went to the fallback model every
    hour, failing the same way, with no word on where the address was."""
    if not problems or not own or not isinstance(own.get("fm"), dict):
        return None
    where = {}

    def walk(node, path):
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, path + [k])
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, path + [i])
        elif isinstance(node, str):
            for a in page_addresses(node):
                where.setdefault(a, make_pointer(path))

    walk(own["fm"], [])
    found = []
    for p in problems:
        if not p.startswith(ADDRESS_PROBLEM_PREFIX):
            return None
        a = p[len(ADDRESS_PROBLEM_PREFIX):]
        if a not in where:
            return None
        found.append(f"{a} in {where[a]}")
    return ("the copy's own frontmatter text links to an address the English page "
            "no longer has (" + "; ".join(found) + "); this tool never rewrites that "
            "text, so no model can fix it: change the link in the copy by hand")


def translate_with_recovery(site, rig, source_text, lang, make_translator=None,
                            log=None, reuse=None, info=None, own=None):
    """Translate one document, recovering by itself from a glossary bleed.

    -> (out_text, recovered_via) where recovered_via is None, "glossary-strip"
    or "fallback-model". Raises RuntimeError if every rung fails.

    Why this exists: on 2026-09-18 the zh sibling failed structural
    verification with `glossary term injected by model: DeepSeek (0 -> 1)` —
    Hy-MT2 inventing a no_translate term the source never used. TransForge was
    right to refuse the sibling, but it then stopped and a human had to type
    "retry". Injection is a sampling accident, so a retry is exactly the right
    move and the tool can make it itself.

    The ladder, glossary failures only (a link-prefix or code-span delta is
    deterministic — retrying it just burns rig time):
      1. up to `retry_on_verify_fail` retries at a lower temperature, with the
         injected terms dropped from this page's prompts when they do not occur
         in the source at all (removing the temptation; a term the source DOES
         use is kept, or the model would translate a brand name away).
      2. `fallback_model` + `fallback_prompt_template` for this page only.

    Structure failures (2026-10-09): a chunk that translate_chunk could not
    get back faithful (e.g. ar "inline code 29->28" three nights running) or a
    non-glossary verify_structure problem is NOT retried on the same model —
    that model already had its retries — but it DOES get the fallback-model
    rung when one is configured: a different model is a different sample, not
    the same dice. Without a fallback model it raises exactly as before.
    """
    make_translator = make_translator or (lambda s: Translator(s, rig))

    def say(msg):
        if log:
            log(msg)

    excluded = set()

    def fallback_or_raise(reason):
        if not site.fallback_model:
            raise RuntimeError(reason)
        variant = site_variant(site, model=site.fallback_model,
                               prompt_template=site.fallback_prompt_template)
        tr2 = make_translator(variant)
        tr2.exclude_terms = tuple(sorted(excluded))
        say(f"recovering (fallback-model after structure failure): "
            f"{site.fallback_model} [{site.fallback_prompt_template}] — {reason}")
        try:
            out2, problems2 = _checked(tr2, source_text, lang, reuse, info, own)
        except RuntimeError as exc:
            if not is_chunk_structure_error(exc):
                raise
            raise RuntimeError(f"{reason}; fallback model also failed: {exc}") from exc
        if not problems2:
            return out2, "fallback-model"
        raise RuntimeError(f"{reason}; fallback model also failed: "
                           + "; ".join(problems2))

    tr = make_translator(site)
    try:
        out, problems = _checked(tr, source_text, lang, reuse, info, own)
    except RuntimeError as exc:
        if not is_chunk_structure_error(exc):
            raise
        return fallback_or_raise(str(exc))
    if not problems:
        return out, None
    if not glossary_problems(problems):
        kept = own_text_address_problem(problems, own)
        if kept:
            raise RuntimeError(kept)      # no model can fix kept text: no fallback call
        return fallback_or_raise("structural verification failed: " + "; ".join(problems))

    attempts = max(0, int(site.retry_on_verify_fail or 0))
    for i in range(attempts):
        injected, _ = glossary_deltas(source_text, out, site)
        # Only terms the SOURCE never uses may be taken out of the prompt.
        for entry in injected:
            term = entry.rsplit(" (", 1)[0]
            if term in site.no_translate and not _term_re(term).search(source_text):
                excluded.add(term)
        # Sample down and re-roll: the previous sample was unfaithful, so
        # repeating it at the same temperature asks the same dice to land
        # differently (the same doctrine translate_chunk's retry already uses).
        extra = dict(site.extra_params or {})
        extra.setdefault("seed", 1000 + i)
        variant = site_variant(site, temperature=min(site.temperature, 0.2),
                               extra_params=extra)
        tr = make_translator(variant)
        tr.exclude_terms = tuple(sorted(excluded))
        say(f"recovering (glossary-strip {i + 1}/{attempts}): dropped "
            + (", ".join(sorted(excluded)) or "nothing")
            + " from this page's prompt, resampling at "
            f"temperature {variant.temperature}")
        try:
            out, problems = _checked(tr, source_text, lang, reuse, info, own)
        except RuntimeError as exc:
            if not is_chunk_structure_error(exc):
                raise
            return fallback_or_raise(str(exc))
        if not problems:
            return out, "glossary-strip"
        if not glossary_problems(problems):
            return fallback_or_raise("structural verification failed: "
                                     + "; ".join(problems))

    if site.fallback_model:
        variant = site_variant(site, model=site.fallback_model,
                               prompt_template=site.fallback_prompt_template)
        tr = make_translator(variant)
        tr.exclude_terms = tuple(sorted(excluded))
        say(f"recovering (fallback-model): {site.fallback_model} "
            f"[{site.fallback_prompt_template}]")
        try:
            out, problems = _checked(tr, source_text, lang, reuse, info, own)
        except RuntimeError as exc:
            if not is_chunk_structure_error(exc):
                raise
            problems = [str(exc)]
        else:
            if not problems:
                return out, "fallback-model"

    raise RuntimeError("structural verification failed after recovery "
                       f"({attempts} retr(ies)"
                       + (" + fallback model" if site.fallback_model else "")
                       + "): " + "; ".join(problems))


# ------------------------------------------------------------ string catalogs
# A page is translated whole; a STRING CATALOG is a
# YAML/JSON file whose selected string leaves are translated one by one into a
# per-language catalog file. That is what a site needs for UI strings, column
# names, explainer texts and banners that live in data files and templates, not
# in Markdown pages -- and for files that also hold data the translator must
# never see (a score board): only the selected leaves are ever sent.
#
# Declared inline (`[[sites.X.catalogs]]`) and/or in a TOML file the SITE owns
# (`catalog_index = "path/under/root.toml"`, entries `[[catalog]]`):
#   source  = "content/x/explainers.yaml"            (.yaml/.yml/.json)
#   out     = "content/x/i18n/explainers.{lang}.yaml"
#   select  = ["/*/title", "/*/short"]   JSON Pointer; "*" = any one key/index
#   skip_if = {class = "legal"}          optional: skip a leaf whose parent
#                                        mapping has that field = that value
# Out file: {source, lang, strings: {pointer: {src: sha16(EN), text, [lock]}}}.
# A string whose EN hash is unchanged is never re-sent; a changed one is re-sent
# alone; a removed one is dropped; `lock: true` (a hand fix) is never replaced.
class CatalogError(ValueError):
    pass


def make_pointer(parts):
    return "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in parts)


def split_pointer(ptr):
    if not ptr.startswith("/"):
        raise CatalogError(f"pointer must start with '/': {ptr!r}")
    return [p.replace("~1", "/").replace("~0", "~") for p in ptr[1:].split("/")]


def select_strings(doc, patterns, skip_if=None):
    """[(pointer, text)] for every non-empty string leaf matched by any pattern,
    in document order (first pattern match wins; no duplicates)."""
    skip_if = skip_if or {}
    found = {}

    def walk(node, pat, path, parent):
        if not pat:
            if isinstance(node, str) and node.strip():
                if skip_if and isinstance(parent, dict) and any(
                        parent.get(k) == v for k, v in skip_if.items()):
                    return
                found.setdefault(make_pointer(path), node)
            return
        head, rest = pat[0], pat[1:]
        if isinstance(node, dict):
            items = list(node.items()) if head == "*" else (
                [(head, node[head])] if head in node else [])
            for k, v in items:
                walk(v, rest, path + [k], node)
        elif isinstance(node, list):
            if head == "*":
                for i, v in enumerate(node):
                    walk(v, rest, path + [i], node)
            elif head.isdigit() and int(head) < len(node):
                walk(node[int(head)], rest, path + [int(head)], node)

    order = []
    for pat in patterns:
        before = set(found)
        walk(doc, split_pointer(pat), [], None)
        order += [p for p in found if p not in before]
    # document order: re-walk the whole document once and sort by first visit
    pos = {}

    def number(node, path):
        pos.setdefault(make_pointer(path), len(pos))
        if isinstance(node, dict):
            for k, v in node.items():
                number(v, path + [k])
        elif isinstance(node, list):
            for i, v in enumerate(node):
                number(v, path + [i])

    number(doc, [])
    return [(p, found[p]) for p in sorted(order, key=lambda p: pos.get(p, 0))]


def string_sha(text):
    return sha256_text(text)[:16]


def _load_data(path):
    with open(path, encoding="utf-8") as f:
        if path.endswith(".json"):
            return json.load(f)
        # the C parser when PyYAML has it: the same safe loader, ten times
        # faster, and `status`/`pending` read every catalog in every language
        return yaml.load(f, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))


def _check_spec(site, raw, where):
    if not isinstance(raw, dict):
        raise CatalogError(f"{where}: not a table")
    src, out, sel = raw.get("source"), raw.get("out"), raw.get("select")
    if not (isinstance(src, str) and src and isinstance(out, str) and out):
        raise CatalogError(f"{where}: needs source and out")
    if "{lang}" not in out:
        raise CatalogError(f"{where}: out must contain {{lang}}")
    if not (isinstance(sel, list) and sel and all(isinstance(s, str) for s in sel)):
        raise CatalogError(f"{where}: select must be a non-empty list of pointers")
    for s in sel:
        split_pointer(s)
    for rel in (src, out.replace("{lang}", "xx")):
        if os.path.isabs(rel) or not under_root(os.path.join(site.root, rel), site.root):
            raise CatalogError(f"{where}: {rel!r} must be a path under the site root")
    if not src.endswith((".yaml", ".yml", ".json")):
        raise CatalogError(f"{where}: source must be .yaml, .yml or .json")
    skip = raw.get("skip_if") or {}
    if not isinstance(skip, dict):
        raise CatalogError(f"{where}: skip_if must be a table")
    return {"source": site_rel(src), "out": site_rel(out),
            "select": list(sel), "skip_if": dict(skip)}


def catalog_specs(site):
    """Every valid catalog of the site (inline + catalog_index). A bad entry is
    reported on stderr and skipped: it must never stop the page translations."""
    raws = [(c, f"site {site.name} catalogs[{i}]")
            for i, c in enumerate(site.catalogs or [])]
    idx = site.catalog_index
    for rel in ([idx] if isinstance(idx, str) else list(idx or [])):
        if not rel:
            continue
        path = os.path.join(site.root, rel)
        try:
            with open(path, "rb") as f:
                doc = tomllib.load(f)
        except (OSError, tomllib.TOMLDecodeError) as e:
            print(f"catalog index {rel} unreadable ({type(e).__name__}) - skipped",
                  file=sys.stderr)
            continue
        raws += [(c, f"{rel} catalog[{i}]") for i, c in enumerate(doc.get("catalog") or [])]
    out, seen = [], set()
    for raw, where in raws:
        try:
            spec = _check_spec(site, raw, where)
        except CatalogError as e:
            print(f"catalog skipped: {e}", file=sys.stderr)
            continue
        key = (spec["source"], spec["out"])
        if key not in seen:
            seen.add(key)
            out.append(spec)
    return out


def catalog_out_rel(spec, lang):
    return spec["out"].replace("{lang}", lang)


def read_catalog_out(path):
    """{pointer: entry}; a missing or unreadable file is an empty catalog."""
    try:
        doc = _load_data(path) if os.path.isfile(path) else None
    except (OSError, ValueError, yaml.YAMLError):
        print(f"catalog {path} unreadable - rebuilding it", file=sys.stderr)
        doc = None
    strings = (doc or {}).get("strings") if isinstance(doc, dict) else None
    if not isinstance(strings, dict):
        return {}
    return {k: v for k, v in strings.items()
            if isinstance(k, str) and isinstance(v, dict)
            and (isinstance(v.get("text"), str) or (v.get("failed") and isinstance(v.get("src"), str)))}


def write_catalog_out(site, spec, lang, order, entries, sync=True):
    path = os.path.join(site.root, catalog_out_rel(spec, lang))
    os.makedirs(os.path.dirname(path) or site.root, exist_ok=True)
    strings = {p: entries[p] for p in order if p in entries}
    head = (f"# Written by TransForge from {spec['source']} ({lang}). Machine file: a string\n"
            "# is re-translated when its English text changes (src = hash of that text).\n"
            "# To fix one by hand, edit its text AND add `lock: true` (then TransForge never\n"
            "# replaces it; `transforge status` reports it when the English moves on).\n")
    body = yaml.safe_dump({"source": spec["source"], "lang": lang, "strings": strings},
                          allow_unicode=True, sort_keys=False, width=100000)
    write_atomic(path, head + body, sync=sync)


def catalog_state(site, spec, lang, force=False, follow=False, retry_failed=False):
    """-> {state, total, pending [(ptr, text)], keep {ptr: entry}, locked_stale,
    dirty, error}. state: MISSING / STALE / CURRENT / ERROR.

    `follow` (follow_english): a hand-locked string whose English changed is
    pending too. The site shows English for it anyway (its hash no longer
    matches), so re-translating it costs the visitor nothing; the hand text
    is kept in the entry as `hand_prev` for a human to compare."""
    src_abs = os.path.join(site.root, spec["source"])
    try:
        doc = _load_data(src_abs)
    except (OSError, ValueError, yaml.YAMLError) as e:
        return {"state": "ERROR", "error": f"{spec['source']}: {type(e).__name__}",
                "total": 0, "pending": [], "keep": {}, "locked_stale": [], "failed": [],
                "order": [], "dirty": False}
    strings = select_strings(doc, spec["select"], spec["skip_if"])
    out_abs = os.path.join(site.root, catalog_out_rel(spec, lang))
    have = read_catalog_out(out_abs)
    if not strings and have:
        # emptied or caught half-saved: writing this out would wipe every text
        return {"state": "ERROR", "error": f"{spec['source']}: no text found in it, but the "
                f"language file has {len(have)}; left alone (if that is meant, delete the "
                "language file)", "total": 0, "pending": [], "keep": {}, "locked_stale": [],
                "failed": [], "order": [], "dirty": False}
    pending, keep, locked_stale, failed = [], {}, [], []
    for ptr, text in strings:
        e = have.get(ptr)
        # a failed string waits for a change of the English or of the glossary
        # terms it carries; a kept one is re-sent only if it lacks a term
        gl_ok = bool(e) and (e.get("gl") or {}) == site.glossary_for(text, lang, False)
        if e and e.get("failed") and not isinstance(e.get("text"), str):
            # this exact English failed verification before: it stays English until the
            # English changes or a --force run retries it (never re-sent on every run)
            # (a different model is a different attempt: try it once)
            if e.get("src") == string_sha(text) and gl_ok and not (force or retry_failed) \
                    and e.get("model") in (None, site.model):
                keep[ptr] = e
                failed.append(ptr)
            else:
                pending.append((ptr, text))
        elif e and e.get("lock"):
            keep[ptr] = e
            if e.get("src") != string_sha(text):
                # follow_failed: this exact English already failed verification
                # under `follow`; the hand text stays (reported) until the
                # English changes again or a --force --files run retries it
                if follow and (force or e.get("follow_failed") != string_sha(text)):
                    pending.append((ptr, text))
                else:
                    locked_stale.append(ptr)
        elif (e and e.get("src") == string_sha(text) and not force
              and not (site.glossary and gl_lacks(site, text, str(e.get("text") or ""),
                                                  lang, False))):
            keep[ptr] = e
        else:
            pending.append((ptr, text))
    order = [p for p, _ in strings]
    dirty = set(have) != set(keep) or not os.path.isfile(out_abs)
    state = ("MISSING" if not os.path.isfile(out_abs) and pending
             else "STALE" if pending else "CURRENT")
    return {"state": state, "total": len(strings), "pending": pending, "keep": keep,
            "locked_stale": locked_stale, "failed": failed, "order": order, "dirty": dirty,
            "error": None, "have": have}


def _catalog_selected(spec, files):
    return not files or spec["source"] in files


def catalog_pending(site, langs, files=None, follow=False, retry_failed=False):
    return sum(len(catalog_state(site, s, l, follow=follow,
                                 retry_failed=retry_failed)["pending"])
               for s in catalog_specs(site) if _catalog_selected(s, files) for l in langs)


def print_catalog_plan(site, langs, files, force, follow=False, retry_failed=False):
    n = 0
    for spec in catalog_specs(site):
        if not _catalog_selected(spec, files):
            continue
        for lang in langs:
            st = catalog_state(site, spec, lang, force=force and bool(files),
                               follow=follow, retry_failed=retry_failed)
            if st["pending"]:
                n += 1
                print(f"{st['state'] + '(' + str(len(st['pending'])) + ')':>18} {lang} "
                      f"{spec['source']} -> {catalog_out_rel(spec, lang)}")
    return n


# --- one string: prompt, verify, retry
PLACEHOLDER_RE = re.compile(r"\{[A-Za-z_][A-Za-z0-9_]*\}")
MD_LINK_TARGET_RE = re.compile(r"\]\(([^()\s]+)\)")
URL_RE = re.compile(r"https?://[^\s)\"'<>]+")
TAG_NAME_RE = re.compile(r"</?([A-Za-z][A-Za-z0-9]*)\b[^<>]*>")
DIGITS_RE = re.compile(r"\d+")
_DIGIT_MAP = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹０１２３４５６７８９",
                           "012345678901234567890123456789")


def _multiset(items):
    d = {}
    for x in items:
        d[x] = d.get(x, 0) + 1
    return d


def string_targets(text):
    return MD_LINK_TARGET_RE.findall(text) + [t for _, t in attr_targets(text)]


def restore_string_targets(src, out):
    """Markdown link targets and href/src values are copied from the source by
    position (same doctrine as restore_link_targets); a count mismatch is left
    for string_problems to report."""
    want = MD_LINK_TARGET_RE.findall(src)
    if want and len(MD_LINK_TARGET_RE.findall(out)) == len(want):
        it = iter(want)
        out = MD_LINK_TARGET_RE.sub(lambda m: f"]({next(it)})", out)
    return restore_link_targets(src, out)


def gl_field(site, text, lang, code=True):
    """{"gl": {term: form}} for a record of what `text` was translated under,
    or {} when no glossary term applies (records stay as they were)."""
    gl = site.glossary_for(text, lang, code)
    return {"gl": gl} if gl else {}


def string_problems(src, out, lang):
    problems = []
    if not out.strip():
        return ["empty translation"]
    for name, rx in (("placeholders", PLACEHOLDER_RE), ("link targets", MD_LINK_TARGET_RE),
                     ("urls", URL_RE), ("tags", TAG_NAME_RE)):
        a, b = _multiset(rx.findall(src)), _multiset(rx.findall(out))
        if a != b:
            problems.append(f"{name}: {sorted(a)} -> {sorted(b)}")
    want = _multiset(DIGITS_RE.findall(src))
    got = _multiset(DIGITS_RE.findall(out.translate(_DIGIT_MAP)))
    lost = [d for d, n in want.items() if got.get(d, 0) < n]
    if lost:
        problems.append("numbers lost: " + ", ".join(sorted(lost)))
    if "\n" not in src and "\n" in out.strip():
        problems.append("added lines (commentary?)")
    if len(out) > 4 * len(src) + 40:
        problems.append(f"output too long ({len(out)} vs {len(src)})")
    problems += chatter_and_loops(src, out)
    if "tfspan" in out and "tfspan" not in src:
        problems.append("placeholder markup leaked")
    if nsfw_introduced(src, out):
        problems.append("the word NSFW is not in the English")
    words = re.findall(r"[A-Za-z]{3,}", PLACEHOLDER_RE.sub("", src))
    script_re = SCRIPT_CHECKS.get(lang)
    if script_re and len(words) >= 3 and not script_re.search(out):
        problems.append(f"no {lang} script characters (echoed?)")
    elif echo_guard_failed(lang, len(words), out):
        problems.append(f"no sign of {lang} (echoed?)")
    return problems


_NUM_SLOT_RE = re.compile(r"\{\d+\}")


def mask_placeholders(text):
    """'{funded} so far' -> ('{0} so far', ['funded']). The translation model renames
    placeholder words ({funded} -> {Financiado}) or drops them; numbered stand-ins survive far
    better and carry no meaning to translate. A source that already uses numbered braces is
    left alone (no way to tell them apart)."""
    if _NUM_SLOT_RE.search(text):
        return text, []
    names = []

    def one(m):
        name = m.group(0)[1:-1]
        if name not in names:
            names.append(name)
        return "{" + str(names.index(name)) + "}"
    return PLACEHOLDER_RE.sub(one, text), names


def unmask_placeholders(text, names):
    if not names:
        return text
    return _NUM_SLOT_RE.sub(lambda m: ("{" + names[int(m.group(0)[1:-1])] + "}"
                                       if int(m.group(0)[1:-1]) < len(names) else m.group(0)), text)


class StringVerifyFailed(RuntimeError):
    """A catalog string whose every translation attempt failed verification."""


def translate_string(site, rig, text, lang):
    """-> translated text (verified). Raises RuntimeError after the retries."""
    masked, names = mask_placeholders(text)
    masked, gspans = mask_glossary_text(masked, site.glossary, lang)
    tr = Translator(site, rig)

    doubled = []

    def once(translator):
        raw = translator.translate_text(masked, lang)
        doubled[:] = duplicated_glossary_marks(raw, gspans, GLOSS_TOKEN_RE)
        return restore_string_targets(text, unmask_placeholders(
            restore_glossary_text(raw, gspans), names))

    def check(out):
        return (string_problems(text, out, lang)
                + glossary_problem(site, text, out, lang, code=False)
                + ([f"glossary term repeated: {', '.join(doubled)}"] if doubled else []))

    out = once(tr)
    problems = check(out)
    for i in range(max(0, int(site.retry_on_verify_fail or 0))):
        if not problems:
            break
        extra = dict(site.extra_params or {})
        extra["seed"] = 2000 + i
        variant = site_variant(site, temperature=min(site.temperature, 0.2),
                               extra_params=extra)
        out = once(Translator(variant, rig))
        problems = check(out)
    if problems:
        raise StringVerifyFailed("; ".join(problems))
    return out


def run_catalogs(site, rig, langs, files=None, force=False, workers=1,
                 gate=None, stamp=None, follow=False, retry_failed=False):
    """Translate every pending catalog string. Saves after every string, so a
    budget cut keeps what finished. -> {ok, fail, leased, locked_stale}."""
    res = {"ok": 0, "fail": 0, "leased": 0, "locked_stale": 0}
    lock = threading.Lock()
    tasks, books = [], {}
    for spec in catalog_specs(site):
        if not _catalog_selected(spec, files):
            continue
        for lang in langs:
            st = catalog_state(site, spec, lang, force=force and bool(files),
                               follow=follow, retry_failed=retry_failed)
            if st["error"]:
                print(f"FAIL [   CATALOG] {lang} {st['error']}", file=sys.stderr)
                res["fail"] += 1
                continue
            res["locked_stale"] += len(st["locked_stale"])
            for ptr in st["locked_stale"]:
                print(f"WARN [   CATALOG] {lang} {spec['source']} {ptr}: locked by hand "
                      "but the English changed (edit it, or remove `lock`)", file=sys.stderr)
            have = st.get("have") or {}
            for ptr in sorted(set(have) - set(st["order"])):
                if have[ptr].get("lock"):
                    print(f"WARN [   CATALOG] {lang} {spec['source']} {ptr}: the English text "
                          "is gone, so its hand-locked text goes too (`transforge restore` "
                          "has the file as it was)", file=sys.stderr)
            # a string waiting to be sent keeps what the file has for it until
            # there is something better: a cut run must not drop a hand text
            kept = {**{ptr: have[ptr] for ptr, _ in st["pending"] if ptr in have},
                    **st["keep"]}
            book = {"spec": spec, "lang": lang, "order": st["order"],
                    "entries": kept, "have": have}
            books[(spec["source"], spec["out"], lang)] = book
            if stamp and (st["dirty"] or st["pending"]):
                backup_existing(site, os.path.join(site.root, catalog_out_rel(spec, lang)),
                                stamp)
            if st["dirty"] and not st["pending"]:
                write_catalog_out(site, spec, lang, book["order"], book["entries"])
            for ptr, text in st["pending"]:
                tasks.append((book, ptr, text))
    quiet = recent_silent(site)      # no answer last time: after the others
    tasks.sort(key=lambda t: silent_key(t[0]["spec"]["source"], t[1], t[0]["lang"]) in quiet)
    stop = {"v": False}
    silent = {"keys": [], "ptrs": set()}

    def one(task):
        book, ptr, text = task
        spec, lang = book["spec"], book["lang"]
        with lock:
            if stop["v"] or (spec["source"], ptr) in silent["ptrs"]:
                res["leased"] += 1       # (no answer for this text a moment ago)
                return
        if gate and gate():
            with lock:
                stop["v"] = True
                res["leased"] += 1
            return
        try:
            out = translate_string(site, rig, text, lang)
        except RigAuthError as e:
            with lock:
                first = not stop["v"]
                stop["v"] = True
                res["leased"] += 1
                res["auth"] = True
            if first:
                print(f"STOP [   CATALOG] {lang} {spec['source']}: {e}", file=sys.stderr)
            return
        except RigLeased as e:
            with lock:
                first = not stop["v"]
                stop["v"] = True
                res["leased"] += 1
                res["holder"] = e.lease.get("holder") or "?"
            if first:
                print(f"SKIP [   CATALOG] {lang} {spec['source']}: rig leased by "
                      f"'{res['holder']}' — backing off", file=sys.stderr)
            return
        except QuotaExhausted:
            with lock:
                stop["v"] = True
                res["quota"] = res.get("quota", 0) + 1
            return
        except ServerDown as e:
            with lock:
                res["fail"] += 1
                silent["ptrs"].add((spec["source"], ptr))
                silent["keys"].append(silent_key(spec["source"], ptr, lang))
                if len(silent["ptrs"]) >= 3:
                    stop["v"] = True
                    res["down"] = str(e)
            print(f"WAIT [   CATALOG] {lang} {spec['source']} {ptr}: no usable answer "
                  f"({str(e)[:160]})", file=sys.stderr)
            return
        except StringVerifyFailed as e:
            res["answered"] = True
            with lock:     # remembered: English stays, not re-sent until the English changes
                res["fail"] += 1
                prev = book["entries"].get(ptr) or book["have"].get(ptr) or {}
                if prev.get("lock"):          # a hand fix is never replaced by a failure
                    book["entries"][ptr] = {**prev, "follow_failed": string_sha(text)}
                else:
                    book["entries"][ptr] = {"src": string_sha(text), "failed": str(e)[:200],
                                            "model": site.model,
                                            **gl_field(site, text, lang, False)}
                    if prev.get("hand_prev"):
                        book["entries"][ptr]["hand_prev"] = prev["hand_prev"]
                write_catalog_out(site, spec, lang, book["order"], book["entries"],
                                  sync=False)
            print(f"FAIL [   CATALOG] {lang} {spec['source']} {ptr}: {e} (English kept)", file=sys.stderr)
            return
        except Exception as e:
            with lock:
                res["fail"] += 1
            print(f"FAIL [   CATALOG] {lang} {spec['source']} {ptr}: {e}", file=sys.stderr)
            return
        with lock:
            silent["ptrs"].clear()
            res["answered"] = True
            prev = book["entries"].get(ptr) or book["have"].get(ptr) or {}
            new = {"src": string_sha(text), "text": out}
            if prev.get("lock") and isinstance(prev.get("text"), str):
                new["hand_prev"] = {"src": prev.get("src"), "text": prev["text"]}
            elif prev.get("hand_prev"):
                # the English changed again: the hand text is still the only
                # copy a person wrote, so it travels with the string
                new["hand_prev"] = prev["hand_prev"]
            book["entries"][ptr] = new
            write_catalog_out(site, spec, lang, book["order"], book["entries"], sync=False)
            res["ok"] += 1
        print(f"OK   [   CATALOG] {lang} {spec['source']} {ptr}")

    if tasks:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
            list(ex.map(one, tasks))
    # final write: also drops removed keys of a book whose pending strings all failed
    for book in books.values():
        if book["entries"] or os.path.isfile(
                os.path.join(site.root, catalog_out_rel(book["spec"], book["lang"]))):
            write_catalog_out(site, book["spec"], book["lang"], book["order"], book["entries"])
    res["silent"] = silent["keys"]
    if silent["keys"] and not res.get("answered"):
        res["no_answer"] = "no answer to any text"
    return res


# --------------------------------------------------------------- run logic
def same_page(a, b):
    """True when two page texts carry the same frontmatter fields and the same
    body, whatever the YAML spelling."""
    fa, ba = split_frontmatter(a)
    fb, bb = split_frontmatter(b)
    return ba.strip() == bb.strip() and _fm_dict(fa) == _fm_dict(fb)


def copy_atomic(src, dst):
    """Byte for byte, whole or not at all."""
    tmp = f"{dst}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        shutil.copyfile(src, tmp)
        os.chmod(tmp, 0o644)
        os.replace(tmp, dst)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


ENTRY_SUFFIX = ".entry.json"     # beside a backed-up page: its manifest record


def backup_existing(site, out_abs, stamp, entry=None):
    """Copy a file about to be replaced into the backups. `entry` is its record
    (which English it was made from), so `restore` can put both back."""
    if not os.path.isfile(out_abs):
        return
    rel = os.path.relpath(out_abs, site.root)
    dst = os.path.join(STATE_DIR, "backups", site.name, stamp, rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(out_abs, dst)
    if entry:
        write_atomic(dst + ENTRY_SUFFIX, json.dumps(entry, sort_keys=True), mode=0o600,
                     sync=False)


# Job labels that mean "this run is replacing a hand edit". Named once so the
# dry-run listing and the run loop cannot drift apart.
FORCE_HANDEDIT_STATES = ("FORCE(EDITED)", "FORCE(EDITED+STALE)")


# ---------------------------------------------------------- failure memory
# A page that fails verification is retried on the next run, and a scheduled
# run walks its queue in order: a page that fails every time would be retried
# FIRST every time and spend the budget the pages behind it need. Failures are counted
# per pair; a pair that failed before is queued after every fresh one, and the
# report names pairs that keep failing so a human hears about them.
def _failures_path(site):
    return os.path.join(STATE_DIR, f"{site.name}-failures.json")


_FAIL_LOCK = threading.Lock()


def load_failures(site):
    try:
        return read_state(_failures_path(site)) or {}
    except OSError:
        return {}


def _save_failures(site, d):
    os.makedirs(STATE_DIR, exist_ok=True)
    write_state(_failures_path(site), d)


def record_failure(site, rel_src, lang, why, glossary=None):
    """`glossary`: a fingerprint of (English, glossary) when the failure is a
    glossary one; the pair then waits for a change of either (build_jobs)."""
    with _FAIL_LOCK:
        d = load_failures(site)
        k = manifest_key(rel_src, lang)
        e = d.get(k) or {"n": 0, "first": now_iso()}
        e.pop("glossary", None)
        if glossary:
            e["glossary"] = glossary
        e.pop("open", None)
        e.pop("before", None)
        e.update(n=int(e.get("n", 0)) + 1, last=now_iso(), why=str(why)[:200])
        d[k] = e
        _save_failures(site, d)


def clear_failure(site, rel_src, lang):
    with _FAIL_LOCK:
        d = load_failures(site)
        if d.pop(manifest_key(rel_src, lang), None) is not None:
            _save_failures(site, d)


def note_attempt(site, rel_src, lang, delta, src_sha=None):
    """+1 before a pair's first model call, -1 when the attempt ends without a
    result (deferred, leased). A result clears or replaces the count; only a
    process killed mid-page leaves it, so the pair is then queued like a
    failed one and a page too long for a timer slot cannot block the rest."""
    try:
        with _FAIL_LOCK:
            d = load_failures(site)
            k = manifest_key(rel_src, lang)
            e = d.get(k)
            if e is None:
                if delta < 0:
                    return
                e = {"n": 0, "first": now_iso()}
            if src_sha and e.get("src") not in (None, src_sha):
                e["open"] = 0                # another text: earlier kills say nothing
            if src_sha:
                e["src"] = src_sha
            e["open"] = max(0, int(e.get("open", 0)) + delta)
            if delta > 0:
                e["before"] = e.get("last")
                e["last"] = now_iso()
                e["pid"] = os.getpid()
            elif "before" in e:          # it was no real try
                before = e.pop("before")
                if before:
                    e["last"] = before
            if e["open"] or e.get("n"):
                d[k] = e
            else:
                d.pop(k, None)
            _save_failures(site, d)
    except OSError as err:
        print(f"warning: could not note an attempt ({err})", file=sys.stderr)


def _hours_ago(stamp):
    """Hours since an ISO time, or None when it cannot be read or lies ahead."""
    try:
        t = _dt.datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=_dt.timezone.utc)
    h = (_dt.datetime.now(_dt.timezone.utc) - t).total_seconds() / 3600
    return h if h >= -1 else None


def cut_off_waits(fail, src_sha):
    """True while a timer run should leave a pair alone: killed CUT_OFF_PERSON
    times with this same English, the last time less than FAILED_TURN_S ago. So
    it still gets one try a day, and at once when its English changes."""
    if int(fail.get("open", 0)) < CUT_OFF_PERSON or fail.get("src") not in (None, src_sha):
        return False
    h = _hours_ago(fail.get("last"))
    return h is not None and h * 3600 < FAILED_TURN_S


# What the server gave no answer for when a run ended for that reason. It is
# not counted as a failure, but it goes after everything else for a while: one
# page that makes the server drop the connection must not be first again in
# every run and stop it before the others get a turn.
def silent_key(source, part, lang):
    return f"{source}#{part}|{lang}" if part else manifest_key(source, lang)


def recent_silent(site):
    return {k for k, t in (load_behind(site).get("silent") or {}).items()
            if isinstance(t, (int, float)) and 0 <= time.time() - t < FAILED_TURN_S}


def note_silent(site, keys):
    if not keys:
        return
    try:
        with _behind_lock(site):
            d = load_behind(site)
            old = d.get("silent") or {}
            d["silent"] = {**{k: old[k] for k in recent_silent(site) if k in old},
                           **{k: time.time() for k in keys}}
            _save_behind(site, d)
    except OSError as e:
        print(f"warning: could not note what got no answer ({e})", file=sys.stderr)


def can_follow(site, manifest, rel_src, lang):
    """(reuse, reason) for an EDITED+STALE pair under follow_english."""
    out_abs = os.path.join(site.root, sibling_path(rel_src, lang))
    try:
        return reuse_plan(site, manifest.get(rel_src, lang),
                          read_text(os.path.join(site.root, rel_src)),
                          read_text(out_abs), lang)
    except OSError as e:
        return None, f"unreadable ({e.__class__.__name__})"


FOLLOW_STATE = "FOLLOW(EDITED+STALE)"
REPAIR_STATE = "REPAIR"
NO_BASELINE_HELD = "cannot follow the English section by section ({why}); stays as it is"

# ------------------------------------------------------------ how long behind
# How long a visitor has been reading an old or English page, per pair and per
# catalog and language: the time it was FIRST seen behind, kept in a small
# state file. The English file's own mtime cannot say that -- any later small
# edit resets it, so a copy could be weeks behind without ever looking old.
# An entry lasts until the copy matches its English again. The same file holds
# the last run's result and whether that run left the catalogs for later.
BEHIND_PAIR_STATES = ("MISSING", "STALE", "EDITED+STALE", "UNTRACKED")


def _behind_path(site):
    return os.path.join(STATE_DIR, f"{site.name}-behind.json")


def load_behind(site):
    """The state file, or an empty one when it is missing or damaged."""
    try:
        d = read_state(_behind_path(site)) or {}
    except OSError:
        d = {}
    for k in ("pairs", "catalogs"):
        if not isinstance(d.get(k), dict):
            d[k] = {}
            d["seeded"] = False
    return d


@contextlib.contextmanager
def _behind_lock(site):
    """Short blocking lock around one read-change-write (`report` runs without
    the site lock, possibly next to a `run`)."""
    os.makedirs(STATE_DIR, exist_ok=True)
    try:
        import fcntl
    except ImportError:
        yield
        return
    with open(os.path.join(STATE_DIR, f"{site.name}-behind.lock"), "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def _save_behind(site, d):
    write_state(_behind_path(site), d)


def catalog_behind(site, follow=False):
    """{"<out>|<lang>": (spec, lang, catalog_state)} for every catalog file a
    visitor sees English or old text from: strings waiting for a run, hand-locked
    ones whose English moved on, and ones kept English after failing the checks."""
    out = {}
    for spec in catalog_specs(site):
        for lang in site.languages:
            st = catalog_state(site, spec, lang, follow=follow)
            if st["pending"] or st["locked_stale"] or st["failed"] or st["error"]:
                out[f"{spec['out']}|{lang}"] = (spec, lang, st)
    return out


def _since_map(site, old, sources, seeded, now):
    """{key: first seen behind} for the keys behind now (`sources`: key ->
    English file). A key already recorded keeps its time. Without a readable
    state file (first run of this install) the English file's mtime is the best
    guess there is, so ages do not start at zero."""
    out = {}
    for key, src in sources.items():
        t = old.get(key)
        if not isinstance(t, (int, float)):
            t = now
            if not seeded:
                try:
                    t = min(now, os.path.getmtime(os.path.join(site.root, src)))
                except OSError:
                    pass
        out[key] = min(t, now)       # a time in the future is a clock that moved
    return out


def behind_since(site, rows, cats):
    """-> (state, pairs, catalogs): what note_behind() would record. No write."""
    d = load_behind(site)
    seeded, now = bool(d.get("seeded")), time.time()
    pairs = _since_map(site, d["pairs"], {
        manifest_key(rel, lang): rel for (rel, lang), (st, _) in rows.items()
        if st in BEHIND_PAIR_STATES}, seeded, now)
    catalogs = _since_map(site, d["catalogs"], {
        k: v[0]["source"] for k, v in cats.items()}, seeded, now)
    if not cats and (site.catalogs or site.catalog_index) and not catalog_specs(site):
        catalogs = d["catalogs"]      # the catalog list is unreadable: forget nothing
    return d, pairs, catalogs


def note_behind(site, rows, cats=None):
    """Record what is behind now. -> (pairs, catalogs) as {key: since}."""
    if cats is None:
        cats = catalog_behind(site, follow=site.follow_english)
    with _behind_lock(site):
        d, pairs, catalogs = behind_since(site, rows, cats)
        d.update(version=1, seeded=True, pairs=pairs, catalogs=catalogs)
        if d.get("silent"):          # a page that has caught up got its answer
            d["silent"] = {k: t for k, t in d["silent"].items() if "#" in k or k in pairs}
        _save_behind(site, d)
    return pairs, catalogs


def set_catalogs_deferred(site, value):
    """Written during a run, not only at its end: a killed run records nothing."""
    try:
        with _behind_lock(site):
            d = load_behind(site)
            d["catalogs_deferred"] = bool(value)
            _save_behind(site, d)
    except OSError as e:
        print(f"warning: could not note the catalogs' turn ({e})", file=sys.stderr)


def set_hold(site, reason):
    """Record (or with None, clear) why nothing is being translated."""
    with _behind_lock(site):
        d = load_behind(site)
        old = d.get("hold") or {}
        if reason is None:
            d.pop("hold", None)
        else:
            d["hold"] = {"reason": str(reason)[:200],
                         "since": old.get("since") or time.time()}
        _save_behind(site, d)


def note_run(site, last_run, catalogs_deferred=None):
    with _behind_lock(site):
        d = load_behind(site)
        d["last_run"] = last_run
        if catalogs_deferred is not None:
            d["catalogs_deferred"] = bool(catalogs_deferred)
        _save_behind(site, d)


def age_days(since, now=None):
    return max(0.0, ((now or time.time()) - since) / 86400.0)


# A pair that just failed waits behind all fresh ones; once its last try is
# this old it takes its turn by age again, so it cannot starve for ever.
FAILED_TURN_S = 20 * 3600


def _job_order(fails, since, silent=()):
    now = _dt.datetime.now(_dt.timezone.utc)

    def key(job):
        k = manifest_key(job[0], job[1])
        f = fails.get(k) or {}
        n = int(f.get("n", 0)) + int(f.get("open", 0))
        if n:
            try:
                last = _dt.datetime.fromisoformat(str(f.get("last")).replace("Z", "+00:00"))
                if last.tzinfo is None:
                    last = last.replace(tzinfo=_dt.timezone.utc)
                ago = (now - last).total_seconds()
                if ago >= FAILED_TURN_S or ago < -3600:     # (or the clock moved back)
                    n = 0
            except (ValueError, TypeError):
                pass
        # a page that was killed again and again stays last: it would otherwise
        # take the first place of every night
        stuck = int(f.get("open", 0)) >= CUT_OFF_PERSON
        return (stuck, k in silent, n, since.get(k, time.time()), job[0], job[1])
    return key


# ------------------------------------------------------------- attention
# A page written with a number of its English still missing carries
# `attention` in its manifest entry: {"numbers": [...], "parts": n,
# "kept_previous": n, "tries": n, "at": ts}. Such a pair is never CURRENT
# (classify reads it as STALE), so every run tries its flagged parts again --
# ATTENTION_MAX_TRIES times for the same English; after that it is held for a
# person and named by `status`, `report` and every run. It clears by itself
# when the numbers are there (a later run, `repair`, or a hand fix: see
# recheck_attention); `accept --files <page> --langs <lang>` is the way to say
# "the page is right, the check is wrong".
ATTENTION_MAX_TRIES = 3
ATTENTION_MARK = "!"          # a baseline hash that matches no English text


def mark_attention(base, site, source_text, losses):
    """section_baseline() result with the flagged parts made unmatchable, so
    the next run translates exactly those again (and keeps the rest)."""
    if not base or not losses:
        return base
    flagged = [str(e.get("src") or "").strip() for e in losses if not e.get("field")]
    fm_text, body = split_frontmatter(source_text)
    secs = h2_sections(body)
    sec_shas = list(base.get("src_sections") or [])
    blocks = [list(b) if isinstance(b, list) else b for b in base.get("src_blocks") or []]
    for i, sec in enumerate(secs):
        hits = [f for f in flagged if f and (f in sec or sec in f)]
        if not hits or i >= len(sec_shas):
            continue
        sec_shas[i] = ATTENTION_MARK
        if i < len(blocks) and isinstance(blocks[i], list):
            for j, b in enumerate(text_blocks(sec)):
                if j < len(blocks[i]) and any(b in f or f in b for f in hits):
                    blocks[i][j] = ATTENTION_MARK
    fields = dict(base.get("src_fields") or {})
    for e in losses:
        if e.get("field") in fields:
            fields[e["field"]] = ATTENTION_MARK
    return {**base, "src_sections": sec_shas, "src_blocks": blocks, "src_fields": fields}


def recheck_attention(site, manifest, sources=None):
    """Clear `attention` on every pair whose sibling now carries the numbers
    of its (unchanged) English, e.g. after a hand fix. Offline. -> number
    cleared."""
    n = 0
    for rel_src in sources or discover_sources(site):
        try:
            src = read_text(os.path.join(site.root, rel_src))
        except OSError:
            continue
        for lang in site.languages:
            e = manifest.get(rel_src, lang)
            if not e or not e.get("attention") or e.get("src_sha") != sha256_text(src):
                continue
            out_abs = os.path.join(site.root, sibling_path(rel_src, lang))
            if not os.path.isfile(out_abs):
                continue
            sib = read_text(out_abs)
            plan, why = number_repair_plan(site, src, sib, lang)
            if plan is not None or why:
                continue
            own_fm = _fm_dict(split_frontmatter(sib)[0])
            waiting = {ptr: h for ptr, h in (e["attention"].get("frontmatter") or {}).items()
                       if field_sha(fm_get(own_fm, ptr)) == h}
            if waiting:
                continue                  # own frontmatter text still as it was flagged
            new = {k: v for k, v in e.items() if k != "attention"}
            new.update(section_baseline(site, src, sib))
            manifest.set(rel_src, lang, new)
            n += 1
    return n


def attention_label(att):
    """What a flagged pair is waiting for, in a few words: missing numbers,
    and/or frontmatter text of the copy's own whose English changed (a page
    can be flagged for either; 2026-12-16 `status` called a field-only flag
    "a number of the English still missing")."""
    att = att or {}
    parts = []
    if att.get("numbers"):
        parts.append("a number of the English still missing: "
                     + ", ".join(str(x) for x in att["numbers"][:6]))
    if att.get("frontmatter"):
        parts.append("field the tool does not translate: "
                     + ", ".join(sorted(att["frontmatter"])[:6]))
    return "; ".join(parts) or "a number of the English still missing"


def _attention_hold(entry, src_sha):
    """Reason string when a pair's number repair has been tried often enough
    for this English, else None."""
    att = (entry or {}).get("attention") or {}
    if att and entry.get("src_sha") == src_sha \
            and int(att.get("tries", 0)) >= ATTENTION_MAX_TRIES:
        nums = [str(x) for x in (att.get("numbers") or [])[:8]]
        fm = sorted(att.get("frontmatter") or {})[:10]
        why = []
        if nums:
            why.append("numbers still missing (" + ", ".join(nums) + ")")
        if fm:
            why.append("English frontmatter this tool does not translate changed ("
                       + ", ".join(fm) + "): translate it by hand in the copy")
        if not why:
            why.append("numbers still missing")
        return ("; ".join(why) + " after " + str(att.get("tries"))
                + " tries; needs a person (fix the page, or `repair --files`)")
    return None


HALF_WRITTEN_WHY = "the English file is empty, half-written or not valid UTF-8; left alone"
BAD_COPY_WHY = "the copy is not valid UTF-8; save it as UTF-8, or translate it again with --force"
CUT_OFF_WHY = ("was cut off again and again; run it by hand, without --stop-after "
               "(--files names it). Timer runs try it once a day")


def unfinished_page(path):
    return bad_bytes(path) or half_written(read_text(path))


def half_written(text):
    """An English page that is empty or whose frontmatter is not closed: an
    editor or a build caught in the middle. Translating it would wipe copies."""
    if not text.strip():
        return True
    return text.startswith("---") and re.search(r"\n---[ \t]*(\r?\n|$)", text[3:]) is None


def build_jobs(site, manifest, langs, files, force, follow=False, held=None):
    """-> (jobs, rows). `follow`: EDITED+STALE pairs with a usable section
    baseline become FOLLOW jobs; the others are appended to `held` (a list)
    as (rel_src, lang, reason)."""
    rows = scan_site(site, manifest)
    jobs = []
    fails = load_failures(site)
    broken = {}
    for (rel_src, lang), (state, src_sha) in sorted(rows.items()):
        if lang not in langs:
            continue
        if files and rel_src not in files:
            continue
        if state != "CURRENT":
            if rel_src not in broken:
                broken[rel_src] = unfinished_page(os.path.join(site.root, rel_src))
            if broken[rel_src]:
                if held is not None:
                    held.append((rel_src, lang, HALF_WRITTEN_WHY))
                continue
            copy_abs = os.path.join(site.root, sibling_path(rel_src, lang))
            if state in BEHIND_PAIR_STATES and not (force and files) \
                    and os.path.isfile(copy_abs) and bad_bytes(copy_abs):
                # parts of it would be kept, and they cannot be read
                if held is not None:
                    held.append((rel_src, lang, BAD_COPY_WHY))
                continue
        hold = None if (force and files) else _attention_hold(
            manifest.get(rel_src, lang), src_sha)
        if hold and state in ("STALE", "EDITED+STALE"):
            if held is not None:
                held.append((rel_src, lang, hold))
            continue
        if state in ("MISSING", "STALE") and not (force and files) and (
                (fails.get(manifest_key(rel_src, lang)) or {}).get("glossary")
                == glossary_fingerprint(site, src_sha, lang)):
            # the last try failed the glossary check and neither the English
            # nor the glossary has changed since: the same try would fail
            # the same way, at full cost
            if held is not None:
                held.append((rel_src, lang, "failed the glossary check; waits for a "
                             "change of the English or the glossary (--force --files "
                             "retries it)"))
            continue
        if state in ("MISSING", "STALE"):
            jobs.append((rel_src, lang, state, src_sha))
        elif state == "EDITED+STALE" and follow and not force:
            reuse, why = can_follow(site, manifest, rel_src, lang)
            if reuse is not None:
                jobs.append((rel_src, lang, FOLLOW_STATE, src_sha))
            elif held is not None:
                held.append((rel_src, lang, NO_BASELINE_HELD.format(why=why)))
        elif state in ("UNTRACKED", "EDITED", "EDITED+STALE", "DRIFT",
                       "CURRENT") and force and files:
            # --force --files is the documented remedy, and it is the ONLY way
            # a hand-edited sibling gets re-translated: naming the page is the
            # explicit instruction, --force alone never sweeps these up.
            jobs.append((rel_src, lang, f"FORCE({state})", src_sha))
        elif state == "UNTRACKED" and force and not files:
            jobs.append((rel_src, lang, "FORCE(UNTRACKED)", src_sha))
    # oldest first: a run cut by its time budget must not leave the same
    # (late in the alphabet) pages waiting every night. Recent failures last.
    jobs.sort(key=_job_order(fails, behind_since(site, rows, {})[1],
                             recent_silent(site)))
    return jobs, rows


def repair_candidates(site, manifest, rows, langs, files, hand=False):
    """-> (jobs, plans, skipped). Pairs that follow the current English but
    do not carry all of its numbers, each with the plan that re-translates
    only the affected parts (number_repair_plan). `hand`: also pairs a person
    edited or made. skipped: [(rel_src, lang, reason)]."""
    jobs, plans, skipped = [], {}, []
    for (rel_src, lang), (state, src_sha) in sorted(rows.items()):
        if lang not in langs or (files and rel_src not in files):
            continue
        entry = manifest.get(rel_src, lang) or {}
        flagged = bool(entry.get("attention")) and entry.get("src_sha") == src_sha
        if not (state in ("CURRENT", "DRIFT", "EDITED") or flagged):
            continue          # missing, untracked, or behind the English: `run` first
        try:
            src = read_text(os.path.join(site.root, rel_src))
            sib = read_text(os.path.join(site.root, sibling_path(rel_src, lang)))
        except OSError:
            continue
        plan, why = number_repair_plan(site, src, sib, lang)
        if plan is None:
            if why:
                skipped.append((rel_src, lang, f"cannot be repaired part by part ({why}); "
                                               "re-translate it with --force --files"))
            continue
        if state in ("EDITED", "EDITED+STALE") and not hand:
            skipped.append((rel_src, lang, "hand-edited (" + ", ".join(plan["lost"][:8])
                            + "); --hand includes it"))
            continue
        plan["repair"] = True
        jobs.append((rel_src, lang, REPAIR_STATE, src_sha))
        plans[(rel_src, lang)] = plan
    return jobs, plans, skipped


def backfill_baselines(site, manifest, sources=None):
    """Record a section baseline for every entry that lacks one while the
    English it was made from is still the current English (CURRENT, DRIFT,
    EDITED: src_sha matches). Offline and cheap. -> number recorded."""
    n = 0
    for rel_src in sources or discover_sources(site):
        try:
            src = read_text(os.path.join(site.root, rel_src))
        except OSError:
            continue
        src_sha = sha256_text(src)
        src_fm = None
        for lang in site.languages:
            e = manifest.get(rel_src, lang)
            if not e or e.get("src_sha") != src_sha:
                continue
            if "src_fm" not in e and not e.get("attention"):
                # (recorded from the English alone: what its frontmatter says
                # now is what it said when this copy was made)
                if src_fm is None:
                    src_fm = fm_leaf_shas(_fm_dict(split_frontmatter(src)[0]))
                e = {**e, "src_fm": src_fm}
                manifest.set(rel_src, lang, e)
                n += 1
            if e.get("src_sections"):
                continue
            out_abs = os.path.join(site.root, sibling_path(rel_src, lang))
            if not os.path.isfile(out_abs):
                continue
            base = section_baseline(site, src, read_text(out_abs))
            if base:
                manifest.set(rel_src, lang, {**e, **base})
                n += 1
    return n


def prune_keys(site, manifest, rows):
    """The keys to keep: every pair seen now, and every entry whose copy is
    still on disk. A content folder that is briefly missing or half-built must
    not cost the record of a single copy."""
    keep = {f"{rel_src}|{lang}" for rel_src, lang in rows}
    for key, entry in manifest.entries.items():
        rel, _, lang = key.rpartition("|")
        if os.path.isfile(os.path.join(site.root, entry.get("out") or sibling_path(rel, lang))):
            keep.add(key)
    return keep


def prune_manifest(manifest, rows, site=None):
    """Forget manifest entries whose source and copy are both gone."""
    keep = prune_keys(site, manifest, rows) if site else \
        {f"{rel_src}|{lang}" for rel_src, lang in rows}
    removed = manifest.prune(keep)
    if removed:
        manifest.save()
        print(f"pruned {removed} stale manifest entry(ies)")
    return removed


SITE_BUSY = 6     # same code as "rig leased": nothing is wrong, try again later


class site_lock:
    """One writer per site. `run`, `repair`, `baseline`, `accept` and `review`
    all load the manifest, work for a while and save it whole: two of them at
    once (a scheduled run and a hand-started one) would each save over the
    other's entries, and a page whose entry is lost reads as hand-edited from
    then on. Non-blocking: the second one stands down with SITE_BUSY.
    Advisory flock on POSIX. A platform without fcntl (native Windows) has
    no lock: the command says so once and carries on."""

    _warned = False

    def __init__(self, site_name):
        self.path = os.path.join(STATE_DIR, f"{site_name}.lock")
        self.fh = None

    def __enter__(self):
        try:
            import fcntl
        except ImportError:
            if not site_lock._warned:
                site_lock._warned = True
                print("warning: no site lock on this platform (no fcntl); do not "
                      "start two transforge commands on the same site at once",
                      file=sys.stderr)
            return self
        os.makedirs(STATE_DIR, exist_ok=True)
        self.fh = open(self.path, "a+")
        try:
            fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.fh.close()
            self.fh = None
            print("another transforge command is working on this site "
                  f"(lock {self.path}); standing down", file=sys.stderr)
            sys.exit(SITE_BUSY)
        return self

    def __exit__(self, *exc):
        if self.fh:
            self.fh.close()           # closing releases the flock
            self.fh = None
        return False


def relink_site(site, manifest, langs, files, dry_run):
    """Point every internal link of every sibling at the page in the sibling's
    own language when that page exists (and back at the English one when it
    does not): the same deterministic pass every translated page gets, for
    siblings that never went through a run (hand-made pages link to the
    English articles otherwise). No model call. -> files changed."""
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    n = 0
    for rel_src in discover_sources(site):
        if files and rel_src not in files:
            continue
        for lang in langs:
            out_abs = os.path.join(site.root, sibling_path(rel_src, lang))
            if not os.path.isfile(out_abs):
                continue
            if bad_bytes(out_abs):
                print(f"SKIP {lang} {rel_src}: not valid UTF-8; left alone", file=sys.stderr)
                continue
            text = read_text(out_abs)
            new = rewrite_internal_links(strip_lang_prefix(text, lang, site), lang, site)
            if new == text:
                continue
            n += 1
            pre = f'href="/{lang}/'
            print(f"{'would relink' if dry_run else 'RELINK'} {lang} {rel_src}: "
                  f"{text.count(pre)} -> {new.count(pre)} link(s) to {lang} pages")
            if dry_run:
                continue
            e = manifest.get(rel_src, lang)
            backup_existing(site, out_abs, stamp, e)
            if e is None:
                write_atomic(out_abs, new)
                continue
            e2 = {**e, "out_sha": sha256_text(new)}
            if e.get("hand") or e.get("out_sha") != sha256_text(text):
                e2["hand"] = True     # still a person's page: stays protected
            manifest.intend(rel_src, lang, e2)
            write_atomic(out_abs, new)
            manifest.set(rel_src, lang, e2)
    if n and not dry_run:
        manifest.save()
    print(f"relink: {n} file(s) {'would change' if dry_run else 'changed'}")
    return n


def cmd_repair(args, sites):
    """Re-translate only the parts (blocks, sections, fields) of already
    translated pages that do not carry a number of their English, with the
    numbers named to the model. A part is replaced only when the new text
    carries them all; otherwise the page keeps its text and is flagged
    (`attention`). Hand-edited pages only with --hand.

    --links does something else, without the model: it points the internal
    links of every sibling at the page in its own language (hand-made
    siblings link to the English articles otherwise)."""
    if getattr(args, "links", False):
        site = pick_site(sites, args.site)
        langs = args.langs or site.languages
        relink_site(site, load_manifest(site, not args.dry_run), langs,
                    resolve_files(site, args.files),
                    args.dry_run)
        return 0
    args.repair = True
    args.force = False
    args.follow_english = False
    return cmd_run(args, sites)


def cmd_run(args, sites):
    """Run the site; whatever lease the run took on its pinned cards is
    released on every way out (normal end, error, Ctrl-C)."""
    box, info = [], {}
    rc = None
    try:
        rc = _cmd_run(args, sites, box, info)
        return rc
    except RigAuthError:
        rc = USAGE_ERROR
        raise
    except SystemExit as e:
        rc = e.code if isinstance(e.code, int) else 1
        raise
    finally:
        for r in box:
            r.release_lease()
        _finish_run(info, rc)


RUN_NOTES = {0: "finished", 1: "some pages failed the checks", 2: "a key or the config was refused",
             4: "the model server could not be reached", 5: "the model is not on the server",
             6: "put off", 7: "a key is missing", 8: "the plan's usage window is used up"}


def _finish_run(info, rc):
    """After a real `run`: refresh the behind record and keep the run's result."""
    site = info.get("site")
    if site is None or rc is None:
        return
    try:
        rig = info.get("rig")
        if getattr(rig, "served", False) and rig.api_key_source():
            note_key(_key_name(rig.api_key_source()), "last_worked")
        rows = scan_site(site, load_manifest(site))
        note_behind(site, rows)
        incomplete_copies(site, rows, write=True)
        # work was done or found done: nothing holds it any more. (Writing a date
        # needs no model, so on its own it does not mean the card is back.)
        if rc == 0 or (info.get("ok") and getattr(rig, "served", False)):
            set_hold(site, None)
        note_run(site, {"finished": now_iso(), "exit": rc,
                        "note": info.get("note") or RUN_NOTES.get(rc, f"exit {rc}"),
                        "ok": info.get("ok", 0), "fail": info.get("fail", 0),
                        "partial": info.get("partial", False)},
                 info.get("catalogs_deferred"))
    except (Exception, SystemExit) as e:      # never hide the run's own outcome
        print(f"warning: could not record the run's result ({e})", file=sys.stderr)


def sweep_temporaries(site):
    """Remove what a killed write left behind (`<file>.<pid>.<thread>.tmp`, over
    an hour old). Called with the site lock held."""
    dirs = {os.path.join(site.root, d) for d in site.content_dirs} | {STATE_DIR}
    with contextlib.suppress(Exception):      # tidying never stops a run
        dirs |= {os.path.dirname(os.path.join(site.root, catalog_out_rel(c, "xx")))
                 for c in catalog_specs(site)}
    for d in dirs:
        with contextlib.suppress(OSError):
            for name in os.listdir(d):
                path = os.path.join(d, name)
                if re.search(r"\.\d+\.\d+\.tmp$", name) \
                        and time.time() - os.path.getmtime(path) > 3600:
                    os.remove(path)


def with_priority(site, args):
    """The site with the tier given on the command line (--priority): it then
    counts for the lease, the load and every model call of this command."""
    tier = getattr(args, "priority", None)
    if not tier:
        return site
    extra = {k: v for k, v in (site.extra_params or {}).items() if k != "priority"}
    return site_variant(site, priority=int(tier), extra_params=extra)


def _cmd_run(args, sites, box, info):
    site = with_priority(pick_site(sites, args.site), args)
    site.glossary_notice()
    manifest = load_manifest(site, writer=not args.dry_run)
    langs = args.langs or site.languages
    for l in langs:
        if l not in site.languages:
            die(f"language '{l}' not configured for site {site.name}")
    # (a listed folder that never held anything is only a config habit; one the
    # manifest knows pages under has been moved or is half-built)
    gone = [d for d in site.content_dirs if not os.path.isdir(os.path.join(site.root, d))
            and any(k.startswith(site_rel(d) + "/") for k in manifest.entries)]
    if gone:
        said = (f"content folder missing under {site.root}: {', '.join(gone)} (a moved or "
                "half-built site); nothing was changed. If it was deleted on purpose, take "
                "it out of content_dirs in the config")
        if not args.dry_run:
            note_run(site, {"finished": now_iso(), "exit": USAGE_ERROR, "ok": 0, "fail": 0,
                            "note": "stopped: " + said, "partial": False})
        die(said)
    if not args.dry_run:
        sweep_temporaries(site)
    files = resolve_files(site, args.files)
    follow = bool(getattr(args, "follow_english", False) or site.follow_english)
    repair = bool(getattr(args, "repair", False))
    if backfill_baselines(site, manifest, files) + recheck_attention(site, manifest, files) \
            and not args.dry_run:
        manifest.save()
    held, plans = [], {}
    if repair:
        rows = scan_site(site, manifest)
        jobs, plans, skipped = repair_candidates(
            site, manifest, rows, langs, files, hand=bool(getattr(args, "hand", False)))
        for rel, lang, why in skipped:
            print(f"SKIP [{REPAIR_STATE:>18}] {lang} {rel}: {why}", file=sys.stderr)
    else:
        jobs, rows = build_jobs(site, manifest, langs, files, args.force,
                                follow=follow, held=held)
    if not args.dry_run:
        prune_manifest(manifest, rows, site)
        if not repair:
            info.update(site=site, partial=bool(files or args.langs or args.limit))
            try:
                note_behind(site, rows)
            except OSError as e:
                print(f"warning: could not record what is behind ({e})", file=sys.stderr)
    if getattr(args, "stop_after", None) and not files:
        # a timer run: a page that was killed again and again would only be
        # killed once more at the end of every run
        fails = load_failures(site)
        stuck = [j for j in jobs
                 if cut_off_waits(fails.get(manifest_key(j[0], j[1])) or {}, j[3])]
        jobs = [j for j in jobs if j not in stuck]
        held += [(j[0], j[1], CUT_OFF_WHY) for j in stuck]
    if args.limit:
        jobs = jobs[: args.limit]
    retry_failed = bool(getattr(args, "retry_failed", False))
    cat_pending = 0 if repair else catalog_pending(site, langs, files, follow=follow,
                                                   retry_failed=retry_failed)
    # In scope, but not a job without --force --files: a hand edit the source
    # has moved past. It is NOT current, so it must be named rather than
    # reported as "all current" -- that wording is what hid 61 of them.
    following = {(j[0], j[1]) for j in jobs if j[2] == FOLLOW_STATE}
    protected = [] if repair else [
        (rel, lang) for (rel, lang), (state, _) in sorted(rows.items())
        if state == "EDITED+STALE" and lang in langs
        and (not files or rel in files) and (rel, lang) not in following]
    for rel, lang, why in held:
        print(f"HELD [{rows[(rel, lang)][0]:>18}] {lang} {rel}: {why}", file=sys.stderr)
    waiting = sum(1 for h in held if h[2] in (HALF_WRITTEN_WHY, CUT_OFF_WHY, BAD_COPY_WHY))

    def finished(rc):
        """0 only when nothing in scope was left behind for a reason of its own."""
        if rc == 0 and waiting and not args.dry_run:
            print(f"{waiting} pair(s) are waiting (the HELD lines above say why)")
            info["note"] = f"put off: {waiting} pair(s) wait, see `transforge pending`"
            return 6
        return rc

    unreadable = [] if repair or jobs or cat_pending else sorted({
        st["error"] for spec in catalog_specs(site) if _catalog_selected(spec, files)
        for lang in langs for st in [catalog_state(site, spec, lang)] if st["error"]})
    if unreadable:
        for e in unreadable:
            print(f"FAIL [   CATALOG] {e}", file=sys.stderr)
        print("nothing translated: a catalog cannot be used (the FAIL lines above)")
        info["note"] = "stopped: " + unreadable[0]
        return 1
    if not jobs and not cat_pending:
        # Reachable only with a NON-empty match set: resolve_files() has already
        # exited 2 on a --files spec that named no source page, so "all current"
        # can no longer be printed over an empty selection.
        scope = (", ".join(files) if files else f"site {site.name}")
        if waiting:
            print("nothing translated")
            return finished(0)
        if repair:
            print(f"nothing to repair — no pair in scope is missing a number ({scope}, "
                  + ", ".join(langs) + ")"
                  + (f"; {len(skipped)} skipped (see above)" if skipped else ""))
        elif protected:
            print(f"nothing to auto-translate ({scope}, " + ", ".join(langs) + "); "
                  f"{len(protected)} hand-edited sibling(s) are out of date "
                  f"(protected — re-translate with --force --files): "
                  + ", ".join(f"{lang} {rel}" for rel, lang in protected))
        else:
            print(f"nothing to do — all requested siblings are current ({scope}, "
                  + ", ".join(langs) + ")")
        return 0
    print(f"{len(jobs)} job(s): "
          + ", ".join(sorted({j[2] for j in jobs}))
          + (f" + {cat_pending} catalog string(s)" if cat_pending else "")
          + f" | model {site.model}")
    # What the sibling was when this run planned its work: a sibling that
    # changes while the run is translating (a person saving a correction) is
    # never overwritten -- see the check before the write in one().
    planned_sha, owns = {}, {}
    for rel_src, lang, state, _ in jobs:
        out_abs = os.path.join(site.root, sibling_path(rel_src, lang))
        try:
            sib_text = read_text(out_abs)
            planned_sha[(rel_src, lang)] = sha256_text(sib_text)
            # the copy's own frontmatter text is kept by every kind of job,
            # --force included: the tool cannot re-create text it does not translate
            ent = manifest.get(rel_src, lang) or {}
            owns[(rel_src, lang)] = {
                "fm": _fm_dict(split_frontmatter(sib_text)[0]),
                "base": ent.get("src_fm") or {},
                "flagged": (ent.get("attention") or {}).get("frontmatter") or {}}
        except OSError:
            planned_sha[(rel_src, lang)] = None
        # --force means "from scratch": it never reuses a section
        if state in ("STALE", FOLLOW_STATE) and not args.force:
            reuse, _why = can_follow(site, manifest, rel_src, lang)
            if reuse and (reuse["sections"] or reuse["blocks"] or reuse["fields"]
                          or reuse["prev"] or reuse["prev_fields"]):
                plans[(rel_src, lang)] = reuse
    if args.dry_run:
        for rel_src, lang, state, _ in jobs:
            note = (" — replacing a HAND-EDITED sibling; it is backed up first"
                    if state in FORCE_HANDEDIT_STATES else "")
            p = plans.get((rel_src, lang))
            if p and state == REPAIR_STATE:
                note += (f" — {p['parts']} part(s) to re-translate for the numbers "
                         + ", ".join(p["lost"][:10]) + "; the rest kept")
            elif p:
                note += (f" — {p['total'] - len(p['sections'])} of {p['total']} "
                         f"section(s) to translate, the rest kept"
                         + (f" ({p['blocks_changed'] - p['blocks_kept']} of "
                            f"{p['blocks_changed']} block(s) in them)"
                            if p["blocks_kept"] else ""))
            print(f"  would {'repair' if state == REPAIR_STATE else 'translate'} "
                  f"[{state}] {rel_src} -> {sibling_path(rel_src, lang)}{note}")
        if not repair:
            print_catalog_plan(site, langs, files, args.force, follow=follow,
                               retry_failed=retry_failed)
        return 0

    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    results = {"ok": 0, "fail": 0, "leased": 0, "attention": 0, "changed": 0}
    lock = threading.Lock()
    rig = None
    t_start = time.monotonic()            # a clock step never cuts or stretches a run
    lease_state = {"checked": time.monotonic(), "stop": False}
    unanswered = []                       # pairs since the last answer from the server
    put_off = []                          # other languages of those pages, not tried
    primary_cfg = site.cfg_hash()
    stop_after = float(getattr(args, "stop_after", None) or 0)

    def lease_gate():
        """Throttled bench-lease re-check between jobs: once a CrucibleForge
        lease appears mid-run, stop starting new jobs. Also the time budget
        (--stop-after): no new page is started after it; pages in flight
        finish, the lease is released and the run exits 6 (deferred)."""
        with lock:
            if lease_state["stop"]:
                return True
            if stop_after and time.monotonic() - t_start >= stop_after:
                lease_state["stop"] = True
                done = results["ok"] or results["attention"]
                if not done and getattr(rig, "was_held", bool)():     # waited, not worked
                    lease_state["holder"] = HOLD_HOLDER
                else:
                    lease_state["budget"] = True
                return True
            if time.monotonic() - lease_state["checked"] < 60:
                return False
            lease_state["checked"] = time.monotonic()
        try:
            lease = _gate_lease(site, rig)
        except RigAuthError as e:
            # fail closed: cannot read the lease list -> stop starting jobs
            with lock:
                lease_state["stop"] = True
                lease_state["auth"] = True
                lease_state["holder"] = "lease list unreadable"
            print(str(e), file=sys.stderr)
            return True
        if lease:
            with lock:
                lease_state["stop"] = True
                lease_state["holder"] = lease.get("holder")
            return True
        return False

    def one(job, local=False):
        """One pair. `local`: every section and field is kept from the sibling
        (its English did not change), so no model call is needed and the job
        runs before -- and without -- the rig."""
        rel_src, lang, state, src_sha = job
        src_abs = os.path.join(site.root, rel_src)
        out_rel = sibling_path(rel_src, lang)
        out_abs = os.path.join(site.root, out_rel)
        t0 = time.monotonic()
        reuse = plans.get((rel_src, lang))
        if not local and lease_gate():
            with lock:
                results["leased"] += 1
            if lease_state.get("down") or lease_state.get("disk"):
                print(f"SKIP [{state:>18}] {lang} {rel_src}: the run is stopping",
                      file=sys.stderr)
            elif lease_state.get("budget"):
                print(f"SKIP [{state:>18}] {lang} {rel_src}: time budget reached "
                      "(--stop-after); left for the next run", file=sys.stderr)
            else:
                print(f"SKIP [{state:>18}] {lang} {rel_src}: rig leased by "
                      f"'{lease_state.get('holder', '?')}' — backing off", file=sys.stderr)
            return
        if state in FORCE_HANDEDIT_STATES:
            # Never a silent replacement: the operator named this page with
            # --force --files, so say what that is about to discard.
            print(f"WARN [{state:>18}] {lang} {rel_src}: replacing a HAND-EDITED "
                  f"sibling — the hand edit is not carried over (the current "
                  f"file is backed up first)", file=sys.stderr)
        with lock:
            again = not local and any(u[0] == rel_src for u in unanswered)
            if again:
                results["leased"] += 1
                put_off.append((rel_src, lang))
        if again:
            print(f"SKIP [{state:>18}] {lang} {rel_src}: the server gave no answer for this "
                  "page a moment ago; left for the next run", file=sys.stderr)
            return
        attempt = {"open": not local}
        if attempt["open"]:
            note_attempt(site, rel_src, lang, 1, src_sha)
        try:
            source_text = read_text(src_abs)
            if sha256_text(source_text) != src_sha:
                # edited since this run planned what to keep: the plan is void
                with lock:
                    results["changed"] += 1
                print(f"SKIP [{state:>18}] {lang} {rel_src}: the English changed after this "
                      "run started (the next run takes the new text)", file=sys.stderr)
                return
            if reuse:
                print(f"REUSE[{state:>18}] {lang} {rel_src}: "
                      f"{len(reuse['sections'])} of {reuse['total']} section(s) and "
                      f"{len(reuse['fields'])} field(s) kept (English unchanged); "
                      f"{reuse['total'] - len(reuse['sections'])} section(s) to translate"
                      + (f", {reuse['blocks_kept']} of their {reuse['blocks_changed']} "
                         "block(s) kept" if reuse["blocks_kept"] else ""))
            info = {}
            out_text, recovered_via = translate_with_recovery(
                site, rig, source_text, lang,
                log=lambda m: print(f"RETRY[{state:>18}] {lang} {rel_src}: {m}",
                                    file=sys.stderr),
                reuse=reuse, info=info, own=owns.get((rel_src, lang)))
            if "\ufffd" in out_text and ("\ufffd" not in source_text or bad_bytes(src_abs)):
                raise RuntimeError("unreadable characters in the text; nothing written")
            losses = info.get("numbers") or []
            fm_behind = info.get("fm_behind") or {}
            if sha256_text(read_text(src_abs)) != src_sha:
                with lock:
                    results["changed"] += 1
                print(f"SKIP [{state:>18}] {lang} {rel_src}: the English changed while "
                      "this run was working on it (the next run takes the new text)",
                      file=sys.stderr)
                return
            try:
                cur_text = read_text(out_abs)
                cur_sha = sha256_text(cur_text)
            except OSError:
                cur_text = cur_sha = None
            if cur_sha != planned_sha.get((rel_src, lang)):
                # somebody saved this sibling while it was being translated
                with lock:
                    results["changed"] += 1
                print(f"SKIP [{state:>18}] {lang} {rel_src}: the sibling changed "
                      "while this run was working on it; left as it is (the next "
                      "run picks it up)", file=sys.stderr)
                return
            # (the frontmatter is re-serialised on the way: the same fields in
            # another YAML spelling are not a change worth a write)
            unchanged = cur_text is not None and same_page(cur_text, out_text)
            if unchanged:
                out_text = cur_text
            dur = time.monotonic() - t0
            prev = manifest.get(rel_src, lang) or {}
            entry = {
                "src_sha": src_sha, "out_sha": sha256_text(out_text),
                "cfg": primary_cfg, "model": site.model, "out": out_rel,
                "translated_at": now_iso(), "duration_s": round(dur, 1)}
            entry.update(mark_attention(section_baseline(site, source_text, out_text),
                                        site, source_text, losses))
            if fm_behind and isinstance(entry.get("src_fm"), dict):
                # own frontmatter text whose English moved on: the record keeps
                # the OLD English hash, so the pointer stays flagged until a
                # person has edited the copy's text
                old_base = (owns.get((rel_src, lang)) or {}).get("base") or {}
                for ptr in fm_behind:
                    entry["src_fm"][ptr] = old_base.get(ptr, ATTENTION_MARK)
            if recovered_via:
                entry["recovered_via"] = recovered_via
            if reuse:
                entry["reused_sections"] = len(reuse["sections"])
                if state == REPAIR_STATE or (
                        reuse["sections"] and len(reuse["sections"]) == reuse["total"]
                        and len(reuse["fields"]) == len(entry.get("src_fields") or {})):
                    # (almost) nothing new was translated: the text is the old one
                    entry["cfg"] = prev.get("cfg", entry["cfg"])
                    entry["model"] = prev.get("model", entry["model"])
            if state == FOLLOW_STATE:
                entry["followed_english_at"] = now_iso()
            if state == REPAIR_STATE:
                entry["numbers_repaired_at"] = now_iso()
                if "review" in prev:
                    entry["review"] = prev["review"]
            if unchanged and (prev.get("hand") or prev.get("out_sha") not in (None, cur_sha)):
                entry["hand"] = True      # still a person's text: stays protected
            lost = []
            for e in losses:
                lost += [d for d in e["lost"] if d not in lost]
            if losses or fm_behind:
                same = prev.get("src_sha") == src_sha
                tries = int(((prev.get("attention") or {}).get("tries", 0)) if same else 0) + 1
                entry["attention"] = {
                    "numbers": lost[:20], "parts": len(losses),
                    "kept_previous": sum(1 for e in losses if e.get("kept_previous")),
                    "tries": tries, "at": now_iso()}
                if fm_behind:
                    entry["attention"]["frontmatter"] = fm_behind
            if not unchanged:
                with lock:
                    backup_existing(site, out_abs, stamp, prev)
                manifest.intend(rel_src, lang, entry)
                write_atomic(out_abs, out_text)
            manifest.set(rel_src, lang, entry)
            clear_failure(site, rel_src, lang)
            attempt["open"] = False
            with lock:        # the server answers: what failed before was the page
                if not local:
                    lease_state["answered"] = True
                late, unanswered[:] = list(unanswered), []
                results["fail"] += len(late)
            for args_ in late:
                record_failure(site, *args_)
            with lock:
                results["ok" if not (losses or fm_behind) else "attention"] += 1
                if recovered_via:
                    results["recovered"] = results.get("recovered", 0) + 1
                manifest.save()
            if losses or fm_behind:
                tries = entry["attention"]["tries"]
                tail = (f" (try {tries} of {ATTENTION_MAX_TRIES})" if tries < ATTENTION_MAX_TRIES
                        else f" (try {tries}: held for a person from now on)")
                if losses:
                    kept = entry["attention"]["kept_previous"]
                    print(f"ATTN [{state:>18}] {lang} {rel_src}: numbers still missing "
                          "after the repair attempts: " + ", ".join(lost[:12])
                          + (f" ({kept} part(s) keep their previous text)" if kept else "")
                          + " — written, NOT marked current" + tail, file=sys.stderr)
                if fm_behind:
                    print(f"ATTN [{state:>18}] {lang} {rel_src}: the English changed "
                          "frontmatter text this tool does not translate ("
                          + ", ".join(sorted(fm_behind)[:10])
                          + "); the copy keeps its own text — NOT marked current: "
                          "translate those by hand in the copy" + tail, file=sys.stderr)
            else:
                print(f"OK   [{state:>18}] {lang} {rel_src} ({dur:.0f}s)"
                      + (f" [recovered_via: {recovered_via}]" if recovered_via else "")
                      + (" [nothing to write: text unchanged]" if unchanged else ""))
        except QuotaExhausted as e:
            with lock:
                results["quota"] = results.get("quota", 0) + 1
                lease_state["stop"] = True
                lease_state["holder"] = "plan quota (HTTP 402)"
            print(f"STOP [{state:>18}] {lang} {rel_src}: {e}", file=sys.stderr)
        except RigAuthError as e:
            with lock:
                first = not lease_state.get("auth")
                lease_state.update(stop=True, auth=True, holder="a refused key")
                results["leased"] += 1
            if first:
                print(f"STOP [{state:>18}] {lang} {rel_src}: {e}", file=sys.stderr)
        except ServerDown as e:
            with lock:
                unanswered.append((rel_src, lang, str(e)))
                results["unanswered"] = results.get("unanswered", 0) + 1
                # three different pages: one page alone can upset a healthy server
                if len({u[0] for u in unanswered}) >= 3 and not lease_state.get("down"):
                    lease_state.update(stop=True, down=str(e), holder="a silent server")
                    print(f"STOP the model server stopped answering ({e}); nothing is "
                          "counted against the pages and the next run tries again",
                          file=sys.stderr)
            print(f"WAIT [{state:>18}] {lang} {rel_src}: no usable answer from the "
                  f"model server ({str(e)[:160]})", file=sys.stderr)
        except OSError as e:
            if e.errno not in DISK_ERRNOS:
                with lock:
                    results["fail"] += 1
                print(f"FAIL [{state:>18}] {lang} {rel_src}: {e}", file=sys.stderr)
                return
            with lock:
                first = not lease_state.get("disk")
                lease_state.update(stop=True, disk=disk_message(e), holder="a full disk")
            if first:
                print("STOP " + disk_message(e), file=sys.stderr)
        except RigLeased as e:
            # A mid-run lease refusal is the lease gate firing late: defer the
            # page (not a failure), stop starting new ones, exit 6.
            with lock:
                results["leased"] += 1
                lease_state["stop"] = True
                lease_state["holder"] = e.lease.get("holder") or "?"
            print(f"SKIP [{state:>18}] {lang} {rel_src}: rig leased by "
                  f"'{e.lease.get('holder') or '?'}' [{e.lease.get('kind') or '?'}] "
                  f"— backing off", file=sys.stderr)
        except Exception as e:
            with lock:
                results["fail"] += 1
                if not local and not isinstance(e, ValueError):
                    lease_state["answered"] = True       # an answer that failed the checks
            record_failure(site, rel_src, lang, e, glossary_fingerprint(
                site, src_sha, lang) if glossary_failure(e) else None)
            attempt["open"] = False
            print(f"FAIL [{state:>18}] {lang} {rel_src}: {e}", file=sys.stderr)
        finally:
            # not reached when the process is killed: that is the point
            if attempt["open"]:
                note_attempt(site, rel_src, lang, -1)

    # Pairs whose English changed only where the sibling can be kept (a date,
    # a non-translated field, a reordered section): no model call, so they
    # are written now and never wait for the rig or its lease.
    def _local(job):
        p = plans.get((job[0], job[1]))
        if not p or len(p["sections"]) != p["total"]:
            return False
        fm_text, _ = split_frontmatter(read_text(os.path.join(site.root, job[0])))
        en = _fm_dict(fm_text)
        return all(k in p["fields"] for k in site.translate_fields if k in en)

    local_jobs = [j for j in jobs if _local(j)]
    for j in local_jobs:
        one(j, local=True)
    jobs = [j for j in jobs if j not in local_jobs]
    info["ok"] = results["ok"]
    if lease_state.get("disk"):
        info["note"] = "stopped: " + lease_state["disk"]
        return 1
    if local_jobs and not jobs and not cat_pending:
        manifest.save()
        print(f"done: {results['ok']} ok, {results['fail']} failed, 0 deferred "
              f"(no model call needed) in {time.monotonic() - t_start:.0f}s")
        if results["fail"] or results["attention"]:
            return 1
        return finished(6 if results["changed"] else 0)

    def connect():
        """-> (workers, None), or (None, exit code) when the server cannot be used."""
        try:
            if args.no_warmup:
                # --no-warmup skips the model load, not the benchmark gate: without
                # this read the first minute of jobs (the in-run gate re-reads only
                # every 60 s) started with no lease check at all.
                lease = _gate_lease(site, rig)
                if lease:
                    print(f"rig leased by '{lease.get('holder')}' — backing off",
                          file=sys.stderr)
                    return None, 6
                n = max(1, rig.live_parallel(site.model)) if site.concurrency == "auto" \
                    else max(1, int(site.concurrency))
                if site.openai:
                    n = max(1, int(site.concurrency))
                return n, None
            return warmup(site, rig), None
        except urllib.error.HTTPError as e:
            # reachable, but the server refused: not an unreachable-rig condition
            print(http_refusal_message(e, site), file=sys.stderr)
            code = http_refusal_exit_code(e)
            return None, 4 if e.code >= 500 else code
        except (urllib.error.URLError, OSError, ValueError) as e:
            print(f"rig unreachable: {e}", file=sys.stderr)
            return None, 4
        except RigAuthError as e:
            print(str(e), file=sys.stderr)
            return None, USAGE_ERROR
        except RigLeased as e:
            print(f"rig leased by '{e.lease.get('holder') or '?'}' ({e}) — backing off",
                  file=sys.stderr)
            info["note"] = f"put off: the graphics card was busy ({HOLD_HOLDER})"
            return None, 6
        except RuntimeError as e:
            print(f"warmup failed: {e}", file=sys.stderr)
            return None, 1
        except SystemExit as e:
            if e.code != SITE_BUSY or not site.away.get("enabled"):
                raise
            return None, SITE_BUSY

    rig = Rig(site)
    if stop_after:
        rig.hold_until = t_start + stop_after
    if site.devices:
        box.append(rig)       # only a pinned run can hold a lease
    workers, code = connect()
    if code is not None:
        spent = stop_after and time.monotonic() - t_start >= stop_after    # waiting for a hold
        away = (away_variant(site, jobs, langs, files, cat_pending)
                if code in (4, SITE_BUSY) and not spent else None)
        if away is None:
            return code
        info.pop("note", None)
        rig.release_lease()
        site, rig = away, Rig(away)
        jobs, cat_pending = away_cap(site, jobs, langs, files, cat_pending)
        if not jobs and not cat_pending:
            return code
        workers, code = connect()
        if code is not None:
            return code
    if args.workers:
        workers = max(1, args.workers)
    print(f"workers: {workers}")
    info["rig"] = rig

    def catalogs():
        if lease_state["stop"]:
            results["leased"] += cat_pending
            return
        try:
            cres = run_catalogs(site, rig, langs, files=files, force=args.force,
                                workers=workers, gate=lease_gate, follow=follow,
                                retry_failed=retry_failed, stamp=stamp)
        except OSError as e:
            if e.errno not in DISK_ERRNOS:
                raise
            lease_state.update(stop=True, disk=disk_message(e), holder="a full disk")
            print("STOP " + disk_message(e), file=sys.stderr)
            return
        print(f"catalogs: {cres['ok']} string(s) ok, {cres['fail']} failed (English "
              f"kept for those), {cres['leased']} deferred")
        results["fail"] += cres["fail"]
        results["leased"] += cres["leased"]
        if cres.get("auth"):
            lease_state["auth"] = True
        elif cres["leased"] and not cres.get("holder") \
                and lease_state.get("holder") == HOLD_HOLDER:
            print(f"SKIP [   CATALOG] rig leased by '{HOLD_HOLDER}' — backing off",
                  file=sys.stderr)
        if cres.get("holder"):        # the card is taken: no page is started either
            lease_state.update(stop=True, holder=cres["holder"])
        if cres.get("quota"):
            results["quota"] = results.get("quota", 0) + cres["quota"]
        results["silent"] = cres.get("silent", [])
        if cres.get("answered"):
            lease_state["answered"] = True
        # three texts in a row: down, whatever was answered before. Fewer: only
        # when this whole run got no answer at all
        down = cres.get("down") or (not lease_state.get("answered") and cres.get("no_answer"))
        if down and not lease_state.get("down"):
            lease_state.update(stop=True, down=down, holder="a silent server")
            print(f"STOP the model server stopped answering ({down}); the next "
                  "run tries again", file=sys.stderr)
        info["catalogs_deferred"] = bool(cres["leased"])

    # Catalog strings normally come after the pages. When the last run had to
    # leave them, they go first this once, or a busy stretch of page changes
    # would keep the site's labels English for ever. They take one turn: if
    # they are cut again in first place, the pages still go first next time.
    first = bool(cat_pending and load_behind(site).get("catalogs_deferred"))
    if first:
        catalogs()
        info["catalogs_deferred"] = False
        set_catalogs_deferred(site, False)
    elif cat_pending:
        # if the pages get this run killed, the catalogs go first next time
        set_catalogs_deferred(site, True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(one, jobs))
    try:
        manifest.save()
    except OSError as e:
        if e.errno not in DISK_ERRNOS:
            raise
        lease_state["disk"] = disk_message(e)
        print("STOP " + disk_message(e), file=sys.stderr)
    if cat_pending and not first:
        if lease_state["stop"]:
            info["catalogs_deferred"] = True
        catalogs()
    if unanswered and not lease_state.get("down") and not lease_state.get("disk") \
            and lease_state.get("answered"):
        for args_ in unanswered:          # others were answered: these are page failures
            record_failure(site, *args_)
        results["fail"] += len(unanswered)
        unanswered.clear()
    info.update(ok=results["ok"], fail=results["fail"])
    no_answer = lease_state.get("down") or (put_off and not lease_state.get("holder"))
    if results["leased"] and not lease_state.get("auth"):
        info["note"] = ("put off: time budget reached" if lease_state.get("budget") else
                        "put off: the model server gave no answer" if no_answer else
                        "put off: the graphics card was busy (leased by "
                        f"{lease_state.get('holder', '?')})")
    elif results["changed"]:
        info["note"] = "put off: a copy was edited while the run worked on it"
    dur = time.monotonic() - t_start
    print(f"done: {results['ok']} ok"
          + (f" ({results['recovered']} self-recovered)" if results.get("recovered") else "")
          + f", {results['fail']} failed, "
          + (f"{results['attention']} written but need attention (numbers), "
             if results["attention"] else "")
          + (f"{results['changed']} left alone (changed during the run), "
             if results["changed"] else "")
          + f"{results['leased']} deferred"
          + ((" (time budget)" if lease_state.get("budget") else
              " (no answer from the server)" if no_answer else " (rig leased)")
             if results["leased"] else "")
          + f" in {dur:.0f}s ({workers} workers)")
    if lease_state.get("disk"):
        info["note"] = "stopped: " + lease_state["disk"]
        return 1
    if lease_state.get("auth"):
        # the lease list became unreadable mid-run (key revoked/rotated): a
        # credentials problem (2), not a lease to wait out (6), or a scheduler
        # retries every interval without anyone being told to fix the key.
        return USAGE_ERROR
    if results.get("quota"):
        return QUOTA_EXHAUSTED
    if unanswered or lease_state.get("down"):
        info["note"] = "stopped: the model server did not answer"
        note_silent(site, [manifest_key(u[0], u[1]) for u in unanswered]
                    + [manifest_key(*x) for x in put_off] + results.get("silent", []))
        return 4
    if results["fail"] or results["attention"]:
        return 1
    return finished(6 if (results["leased"] or results["changed"]) else 0)


def under_root(path, root):
    """True only for a real descendant of root — a plain startswith() would
    also match a sibling directory sharing the name prefix."""
    root = os.path.normpath(root)
    path = os.path.normpath(path)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def normalize_files(site, files):
    """Legacy shape-only normaliser: a path under the site root -> path
    relative to it ('/'-separated), a relative path -> its '/' form, an
    absolute path outside the root left exactly as given. It does NOT check that the result
    names a real source page — use resolve_files() for that."""
    if not files:
        return None
    out = []
    for f in files:
        p = os.path.abspath(os.path.expanduser(f))
        if under_root(p, site.root):
            out.append(site_rel(os.path.relpath(p, site.root)))
        elif os.path.isabs(os.path.expanduser(f)):
            # outside the root (e.g. a sibling folder sharing the root's name
            # prefix): never made site-relative, and left exactly as given
            out.append(f)
        else:
            out.append(site_rel(f))       # a site-relative path, either separator
    return out


def _page_opt_out_reason(path):
    """Which frontmatter key, if any, makes discovery skip this page."""
    try:
        with open(path, encoding="utf-8") as fh:
            if fh.readline().strip() != "---":
                return None
            for line in fh:
                if line.strip() == "---":
                    return None
                k, _, v = line.partition(":")
                k, v = k.strip(), v.strip().lower()
                if k == "en_only" and v in ("true", "yes"):
                    return "en_only: true"
                if k == "translate" and v in ("false", "no"):
                    return "translate: false"
    except OSError:
        return None
    return None


def _opt_out_hint(site, spec):
    """If a --files spec matches a page that EXISTS on disk but is skipped by
    discovery, say so and name the key. This is the whole point of the check:
    on 2026-09-18 a `--files <slug>` run silently produced '0 job(s)'
    because the page still carried the scaffold's `translate: false`, and the
    publish shipped untranslated."""
    stem = os.path.splitext(os.path.basename(spec))[0]
    for d in site.content_dirs:
        full = os.path.join(site.root, d)
        if not os.path.isdir(full):
            continue
        for fn in sorted(os.listdir(full)):
            if not fn.endswith((".md", ".html")) or LANG_SUFFIX_RE.search(fn):
                continue
            if os.path.splitext(fn)[0] != stem:
                continue
            reason = _page_opt_out_reason(os.path.join(full, fn))
            if reason:
                return (f"{site_rel(posixpath.join(d, fn))} exists but opts out of "
                        f"translation ({reason}) — remove that key to translate it")
    return None


def resolve_files(site, specs):
    """Map each --files spec onto a discovered source page, or die.

    Accepts a bare slug ('foo'), a bare filename ('foo.md'), a path relative to
    the site root ('content/projects/foo.md') or an absolute path. A spec that
    matches NOTHING is a usage error (exit 2), never a silent empty selection:
    'plan --files <slug>' printing '0 job(s)' and 'run --files <slug>' printing
    'nothing to do — all requested siblings are current' both read as success
    and hid a genuinely untranslated page.
    """
    if not specs:
        return None
    sources = discover_sources(site) + sorted({c["source"] for c in catalog_specs(site)})
    by_rel = {r: r for r in sources}
    by_base = {}
    by_stem = {}
    for r in sources:
        by_base.setdefault(os.path.basename(r), []).append(r)
        by_stem.setdefault(os.path.splitext(os.path.basename(r))[0], []).append(r)
    resolved, unmatched, ambiguous = [], [], []
    for spec in specs:
        p = os.path.abspath(os.path.expanduser(spec))
        rel = os.path.relpath(p, site.root) if under_root(p, site.root) else spec
        rel = site_rel(rel)
        if rel in by_rel:
            resolved.append(rel)
            continue
        base = os.path.basename(rel)
        hits = by_base.get(base) or by_stem.get(os.path.splitext(base)[0]) or []
        if len(hits) == 1:
            resolved.append(hits[0])
        elif len(hits) > 1:
            ambiguous.append((spec, hits))
        else:
            unmatched.append(spec)
    if ambiguous:
        lines = [f"  {s} matches: " + ", ".join(h) for s, h in ambiguous]
        die("ambiguous --files argument(s) — give the path relative to the "
            "site root:\n" + "\n".join(lines))
    if unmatched:
        lines = []
        for s in unmatched:
            hint = _opt_out_hint(site, s)
            lines.append(f"  {s}" + (f"  ({hint})" if hint else ""))
        die(f"no source page matched --files for site {site.name}:\n"
            + "\n".join(lines)
            + "\nRun `transforge status --site " + site.name
            + " -v` to list the pages this site knows about.")
    # de-duplicate, keep first-seen order
    seen, out = set(), []
    for r in resolved:
        if r not in seen:
            seen.add(r)
            out.append(r)
    return out


# ------------------------------------------------------------ other cmds
STATE_ORDER = ["MISSING", "STALE", "EDITED", "EDITED+STALE", "UNTRACKED",
               "DRIFT", "CURRENT"]
# Wide enough for the longest state name so the header and the rows stay in
# the same columns.
STATE_W = max(9, max(len(s) for s in STATE_ORDER)) if STATE_ORDER else 9


# ------------------------------------------------------------ what is waiting
# `pending` answers in plain words what `status` only shows as state names:
# is everything up to date, and if not, what waits, why, for how long, and
# what happens next. The same answer as JSON drives monitoring.
NEXT_RUN = "the next run retries it"


CUT_OFF_PERSON = 3      # after this many kills a person should run it by hand


def site_busy(site):
    """True while a writing command holds the site lock."""
    try:
        import fcntl
        with open(os.path.join(STATE_DIR, f"{site.name}.lock")) as fh:
            fcntl.flock(fh, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except (ImportError, FileNotFoundError):
        return False
    except OSError:
        return True
    return False


def _alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except PermissionError:
        return True
    except (OSError, TypeError, ValueError):
        return False


def _pair_reason(site, manifest, fails, rel, lang, state, src_sha):
    """(code, why, next, command_kind, needs_person, held) for one pair."""
    entry = manifest.get(rel, lang) or {}
    fail = fails.get(manifest_key(rel, lang)) or {}
    n = int(fail.get("n", 0))
    if state == "UNTRACKED":
        return ("untracked", "a copy made by hand, with no record of which English it "
                "follows; it needs a decision",
                "keep it (accept) if it matches the English, else translate it again",
                "untracked", True, False)
    att = entry.get("attention")
    if att and entry.get("src_sha") == src_sha and state in ("STALE", "EDITED+STALE"):
        tries = int(att.get("tries", 0))
        held = tries >= ATTENTION_MAX_TRIES
        nums = [str(x) for x in (att.get("numbers") or [])[:8]]
        if att.get("frontmatter") and not nums:
            return ("field_by_hand", "the English changed a field this tool does not "
                    "translate (" + ", ".join(sorted(att["frontmatter"])[:6]) + "); needs "
                    "a person", "translate that field by hand in the copy", "file", True, held)
        why = "a number could not be carried over (" + ", ".join(nums) + ")"
        if held:
            return ("number_held", why + f" after {tries} tries; needs a person",
                    "fix the page by hand, or try the repair again", "repair", True, True)
        return ("number_retry", why, f"the next run tries again (try {tries} of "
                f"{ATTENTION_MAX_TRIES})", None, False, False)
    if unfinished_page(os.path.join(site.root, rel)):
        return ("english_unfinished", "the English page is empty, only half saved or not "
                "valid UTF-8, so nothing is translated from it", "finish or restore the English page",
                None, True, False)
    copy_abs = os.path.join(site.root, sibling_path(rel, lang))
    if os.path.isfile(copy_abs) and bad_bytes(copy_abs):
        return ("copy_unreadable", "the copy is not valid UTF-8, so nothing of it can be "
                "kept", "save the copy as UTF-8, or translate it again", "force", True, False)
    if state == "EDITED+STALE":
        if not (site.follow_english and can_follow(site, manifest, rel, lang)[0] is not None):
            return ("hand_edited", "edited by hand and the English has changed since; a "
                    "run will not touch it", "translate it again (the hand edit is backed "
                    "up and replaced)", "force", True, False)
    if state in ("MISSING", "STALE") and fail.get("glossary") \
            == glossary_fingerprint(site, src_sha, lang) and fail.get("glossary"):
        return ("check_failed_waits", "failed the glossary check: " + str(fail.get("why", "")),
                "waits for a change of the English or the glossary", "force", True, False)
    cut = int(fail.get("open", 0))
    running = bool(cut) and site_busy(site) and _alive(fail.get("pid"))
    if running:
        cut -= 1                     # the attempt under way is not a cut
    if cut >= CUT_OFF_PERSON:
        return ("cut_off", f"was cut off {cut} times before it finished (the page takes "
                "longer than a timer run allows); needs a person", "run it once by hand, "
                "without a time limit", "run", True, False)
    if running:
        return ("in_progress", "being translated now", "nothing to do", None, False, False)
    if cut:
        return ("cut_off", f"was cut off {cut} time(s) before it finished", NEXT_RUN,
                None, False, False)
    if n:
        return ("check_failed", f"failed the checks {n} time(s), last: {fail.get('why', '')}",
                NEXT_RUN, None, False, False)
    if state != "MISSING" and entry.get("src_sha") == src_sha:
        return ("glossary_missing", "the copy lacks a fixed term from the glossary",
                NEXT_RUN, None, False, False)
    why = "the English changed"
    if state == "MISSING":
        why = "new page, not translated yet"
    if manifest_key(rel, lang) in recent_silent(site):
        return ("no_answer", why + "; the model server gave no answer for it in the last try",
                NEXT_RUN, None, False, False)
    if state == "MISSING":
        return ("new_page", "new page, not translated yet", NEXT_RUN, None, False, False)
    if state == "EDITED+STALE":
        why += " (hand-edited copy: only the changed paragraphs are redone)"
    return ("english_changed", why, NEXT_RUN, None, False, False)


def _command(site, kind, path, langs):
    who = f"--site {site.name} --files {path} --langs {' '.join(langs)}"
    return {"force": f"transforge run --force {who}",
            "run": f"transforge run {who}",
            "retry": f"transforge run --retry-failed {who}",
            "repair": f"transforge repair {who}",
            "untracked": f"transforge accept {who}"}.get(kind)


CATALOG_KINDS = (
    ("pending", "catalog_waiting", "catalog texts waiting to be translated", NEXT_RUN, False),
    ("locked_stale", "catalog_locked", "catalog texts fixed by hand whose English has "
     "changed; the site shows English", "edit the text in the language file, or remove "
     "its `lock`", True),
    ("failed", "catalog_failed", "catalog texts kept in English after failing the checks",
     "retry them, or fix them by hand in the language file", True),
)


# The prose checks read every published copy. `run` and `report` keep the
# findings by the two texts' hashes, so `status` and `pending` stay quick.
PROSE_CHECKS_VERSION = 1


def incomplete_copies(site, rows, write=False):
    """{(rel_src, lang): findings} for copies current by their record."""
    path = os.path.join(STATE_DIR, f"{site.name}-prose.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        known = data["copies"] if data["version"] == PROSE_CHECKS_VERSION else {}
    except (OSError, ValueError, KeyError, TypeError):
        known = {}
    seen, out, english = {}, {}, {}
    for (rel, lang), (state, src_sha) in sorted(rows.items()):
        if state in BEHIND_PAIR_STATES:
            continue
        try:
            text = read_text(os.path.join(site.root, sibling_path(rel, lang)))
            key = manifest_key(rel, lang)
            hashes = [src_sha, sha256_text(text)]
            found = known.get(key)
            if found and found[:2] == hashes:
                soft = found[2]
            else:
                if rel not in english:
                    english[rel] = split_frontmatter(
                        read_text(os.path.join(site.root, rel)))[1]
                soft = prose_problems(english[rel], split_frontmatter(text)[1])
        except (OSError, UnicodeDecodeError):
            continue
        seen[key] = [*hashes, soft]
        if soft:
            out[(rel, lang)] = soft
    if write and seen != known:
        os.makedirs(STATE_DIR, exist_ok=True)
        write_atomic(path, json.dumps({"version": PROSE_CHECKS_VERSION, "copies": seen}),
                     mode=0o600)
    return out


def orphan_copies(site):
    """{english path: [languages]} of copies whose English page is gone."""
    out = {}
    for d in site.content_dirs:
        full = os.path.join(site.root, d)
        if not os.path.isdir(full):
            continue
        names = set(os.listdir(full))
        for fn in sorted(names):
            m = LANG_SUFFIX_RE.search(fn)
            if m and m.group(1) in site.languages:
                english = fn[:m.start()] + "." + m.group(2)
                if english not in names:
                    out.setdefault(site_rel(posixpath.join(d, english)), []).append(m.group(1))
    return out


def pending_items(site):
    manifest = load_manifest(site)
    rows = scan_site(site, manifest)
    cats = catalog_behind(site, follow=site.follow_english)
    _, pair_since, cat_since = behind_since(site, rows, cats)
    fails = load_failures(site)
    now = time.time()
    groups = {}

    def add(key, lang, since, why, strings=0, command_kind=None, **fixed):
        g = groups.setdefault(key, {"site": site.name, "langs": [], "since": since,
                                    "strings": 0, "details": {}, "_kind": command_kind,
                                    **fixed})
        g["langs"].append(lang)
        g["since"] = min(g["since"], since)
        g["strings"] += strings
        g["details"][lang] = why

    incomplete = incomplete_copies(site, rows)
    for (rel, lang), (state, src_sha) in sorted(rows.items()):
        if state not in BEHIND_PAIR_STATES:
            # current by its record, but is all of it there?
            soft = incomplete.get((rel, lang))
            entry = manifest.get(rel, lang) or {}
            if soft:
                copy_sha = sha256_text(read_text(os.path.join(site.root, sibling_path(rel, lang))))
                if entry.get("prose_ok") == copy_sha:
                    continue                # a person has looked: it is right
                hand = bool(entry.get("hand")) or entry.get("out_sha") != copy_sha
                add((rel, "looks_incomplete", hand), lang, now,
                    "looks incomplete: " + "; ".join(soft), command_kind="force",
                    kind="page", page=rel, code="looks_incomplete",
                    next="read it. If you correct it, that is all it needs. If it is right as it is: transforge accept --site "
                    f"{site.name} --files {rel} --langs {{langs}}. If something is missing, "
                    "translate it again" + (" (this copy was made or edited BY HAND: the "
                    "command replaces it, keeping a backup)" if hand else
                    " (the copy is backed up and replaced)"), needs_person=True, held=False)
            continue
        code, why, nxt, kind, person, held = _pair_reason(
            site, manifest, fails, rel, lang, state, src_sha)
        add((rel, code, held), lang, pair_since[manifest_key(rel, lang)], why,
            command_kind=kind, kind="page", page=rel, code=code, next=nxt,
            needs_person=person, held=held)
    for rel, langs_ in orphan_copies(site).items():
        for lang in langs_:
            add((rel, "orphan", False), lang, now,
                "the English page is gone (deleted or renamed) but its copy is still "
                "on the site", kind="page", page=rel, code="orphan",
                next="delete the copies, or restore the English page", needs_person=True,
                held=False)
    for k, (spec, lang, st) in sorted(cats.items()):
        src = spec["source"]
        if st["error"]:
            add((src, "catalog_unreadable"), lang, cat_since[k], st["error"],
                kind="catalog", page=src, code="catalog_unreadable",
                next="fix the file", needs_person=True, held=False)
        for field, code, why, nxt, person in CATALOG_KINDS:
            if st[field]:
                add((src, code), lang, cat_since[k], why, strings=len(st[field]),
                    command_kind="retry" if field == "failed" else None,
                    kind="catalog", page=src, code=code, next=nxt,
                    needs_person=person, held=False)
    items = []
    for g in groups.values():
        kind = g.pop("_kind")
        g["all_languages"] = len(g["langs"]) == len(site.languages)
        g["command"] = _command(site, kind, g["page"], g["langs"])
        g["next"] = g["next"].replace("{langs}", " ".join(g["langs"]))
        g["reason"] = g["details"][g["langs"][0]]
        g["days"] = round(age_days(g["since"], now), 1)
        g["since"] = _dt.datetime.fromtimestamp(
            g["since"], _dt.timezone.utc).isoformat(timespec="seconds")
        items.append(g)
    items.sort(key=lambda i: (not i["needs_person"], -i["days"], i["page"], i["code"]))
    return items


def collect_pending(sites):
    items, runs, holds, fallbacks = [], {}, {}, {}
    for site in sites:
        items += pending_items(site)
        state = load_behind(site)
        runs[site.name] = state.get("last_run")
        if state.get("hold"):
            holds[site.name] = {"reason": state["hold"].get("reason", "?"),
                                "days": round(age_days(state["hold"].get("since",
                                                                         time.time())), 1)}
        if site.away:
            fallbacks[site.name] = {"enabled": bool(site.away.get("enabled")),
                                    "model": site.away.get("model")}
    waiting = [i for i in items if i["code"] != "looks_incomplete"]
    waiting = [i for i in waiting if i["code"] != "orphan"]
    pages = {(i["site"], i["page"]) for i in waiting if i["kind"] == "page"}
    behind = [i["days"] for i in waiting if i["code"] != "untracked"]
    person = sum(1 for i in waiting if i["needs_person"])
    return {
        "up_to_date": not waiting,
        "behind_days_max": max(behind, default=0),
        "needs_person": person,
        "counts": {"items": len(items), "pages": len(pages),
                   "pairs": sum(len(i["langs"]) for i in waiting if i["kind"] == "page"),
                   "incomplete": sum(len(i["langs"]) for i in items
                                     if i["code"] == "looks_incomplete"),
                   "languages": len({l for i in items for l in i["langs"]}),
                   "catalog_texts": sum(i["strings"] for i in items),
                   "needs_person": person},
        "last_run": next(iter(runs.values())) if len(runs) == 1 else None,
        "last_runs": runs,
        "holds": holds,
        "fallbacks": fallbacks,
        "items": items,
    }


def _days_words(days):
    if days < 1:
        return "less than a day"
    n = int(days)
    return f"{n} day" + ("" if n == 1 else "s")


def _last_run_words(last):
    if not last:
        return "Last run: none recorded."
    try:
        t = _dt.datetime.fromisoformat(str(last["finished"]).replace("Z", "+00:00"))
        hours = max(0.0, (_dt.datetime.now(_dt.timezone.utc) - t).total_seconds() / 3600)
        ago = "less than an hour ago" if hours < 1 else (
            f"{hours:.0f} h ago" if hours < 48 else f"{hours / 24:.0f} days ago")
    except (KeyError, ValueError, TypeError):
        ago = "at an unknown time"
    return (f"Last run {ago}: {last.get('note', '?')} ({last.get('ok', 0)} written, "
            f"{last.get('fail', 0)} failed).")


def summary_lines(data):
    """The two or three lines a person needs first."""
    c = data["counts"]
    lines = []
    if data["up_to_date"]:
        lines.append("Translations: everything is up to date.")
    else:
        what = []
        if c["pages"]:
            what.append(f"{c['pages']} page(s)")
        if c["catalog_texts"]:
            what.append(f"{c['catalog_texts']} catalog text(s)")
        lines.append("Translations: NOT up to date: " + (" and ".join(what) or "catalog files")
                     + f" waiting, the oldest for {_days_words(data['behind_days_max'])}; "
                     + (f"{data['needs_person']} item(s) need a person."
                        if data["needs_person"] else "nothing needs a person."))
    if c["incomplete"]:
        lines[0] += f" {c['incomplete']} published copy(ies) look incomplete."
    gone = {(i["site"], i["page"]) for i in data["items"] if i["code"] == "orphan"}
    if gone:
        lines[0] += (f" {len(gone)} deleted or renamed page(s) still have copies on the "
                     "site: a person should remove them.")
    for name, last in data["last_runs"].items():
        lines.append((f"[{name}] " if len(data["last_runs"]) > 1 else "")
                     + _last_run_words(last))
    for name, hold in data["holds"].items():
        lines.append(f"On hold for {_days_words(hold['days'])}: {hold['reason']}. "
                     + ("Nothing is lost; it catches up when the hold ends."
                        if not data["up_to_date"] else ""))
    for name, last in data["last_runs"].items():
        try:
            t = _dt.datetime.fromisoformat(str(last["finished"]).replace("Z", "+00:00"))
            idle = (_dt.datetime.now(_dt.timezone.utc) - t).total_seconds() / 86400
        except (TypeError, KeyError, ValueError):
            continue
        if idle >= 2 and not data["up_to_date"] and name not in data["holds"]:
            lines.append(f"No run has finished for {int(idle)} days: check the timer "
                         "and the model server.")
    for name, fb in data["fallbacks"].items():
        if not data["up_to_date"] and not fb["enabled"]:
            lines.append(f"A fallback to {fb['model']} is configured and off "
                         "([away] enabled = true switches it on).")
    if data["items"]:
        lines.append("What waits and why: transforge pending")
    return lines


def backup_index(site):
    """{path under the site root: [backup stamps, newest first]}."""
    top = os.path.join(STATE_DIR, "backups", site.name)
    out = {}
    if os.path.isdir(top):
        for stamp in sorted(os.listdir(top), reverse=True):
            for root, _, names in os.walk(os.path.join(top, stamp)):
                for name in names:
                    if name.endswith((ENTRY_SUFFIX, ".tmp")):
                        continue
                    rel = os.path.relpath(os.path.join(root, name), os.path.join(top, stamp))
                    out.setdefault(site_rel(rel), []).append(stamp)
    return out


def cmd_restore(args, sites):
    """Put back a copy that a run replaced. The current file is backed up
    first. The restored one counts as hand-edited, and it goes back together with
    the record of the English it was made from: when that English has changed
    since, the copy is behind again and says so."""
    site = pick_site(sites, args.site)
    langs = args.langs or site.languages
    index = backup_index(site)
    files = resolve_files(site, args.files)
    wanted, page_of = [], {}
    if files:
        specs = {c["source"]: c for c in catalog_specs(site)}
        for f in files:
            for lang in langs:
                rel = catalog_out_rel(specs[f], lang) if f in specs else sibling_path(f, lang)
                wanted.append(rel)
                if f not in specs:
                    page_of[rel] = (f, lang)
    if args.list or not files:
        shown = [r for r in (wanted or sorted(index)) if r in index]
        for rel in shown:
            print(f"{rel}: " + ", ".join(index[rel][:8])
                  + (f" (+{len(index[rel]) - 8} older)" if len(index[rel]) > 8 else ""))
        if not shown:
            print("no backup for that")
        elif not args.list:
            print("name what to put back with --files PAGE --langs L [--stamp S]")
        return 0
    # (to the microsecond: a second restore must not replace the first one's backup)
    stamp_now = _dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f") + "-restore"
    manifest = load_manifest(site, writer=not args.dry_run)
    n = missing = 0
    for rel in wanted:
        stamps = [x for x in index.get(rel, [])
                  if (x == args.stamp if args.stamp else not x.endswith("-restore"))]
        if not stamps:
            print(f"no backup of {rel}" + (f" from {args.stamp}" if args.stamp else ""),
                  file=sys.stderr)
            missing += 1
            continue
        src = os.path.join(STATE_DIR, "backups", site.name, stamps[0], rel)
        dst = os.path.join(site.root, rel)
        print(f"{'would restore' if args.dry_run else 'restored'} {rel} from {stamps[0]}")
        if args.dry_run:
            continue
        text = read_text(src)
        page = page_of.get(rel)
        now_entry = manifest.get(*page) if page else None
        backup_existing(site, dst, stamp_now, now_entry)
        if page:
            old = read_state(src + ENTRY_SUFFIX)
            if old is None and now_entry:
                # a backup from before the record was kept: nobody knows which
                # English it follows, so it must not pass for current
                old = {k: v for k, v in now_entry.items() if k not in (
                    "src_sections", "src_blocks", "src_fields", "src_fm", "attention")}
                old["src_sha"] = ""
            if old is not None:
                # (this text and this moment, so that a kill before the final save
                # is recovered from the in-flight note like any other write)
                old = {**old, "hand": True, "out": rel, "out_sha": sha256_text(text),
                       "translated_at": now_iso()}
                manifest.intend(*page, old)
        copy_atomic(src, dst)
        if page and old is not None:
            manifest.set(*page, old)
            if classify(site, manifest, *page)[0] == "EDITED+STALE":
                f, lang = page
                print(f"  {lang} {f}: this copy was made from an older English, or from one "
                      "that is not known, so it counts as behind. "
                      + ("The next run updates the parts whose English changed. "
                         if site.follow_english and can_follow(site, manifest, f, lang)[0]
                         is not None else "Runs leave it alone. ")
                      + "If it is right for the English as it is now: transforge accept "
                      f"--site {site.name} --files {f} --langs {lang}")
        n += 1
    if n:
        manifest.save()
    if not args.dry_run:
        print(f"{n} file(s) restored" + (
            f"; what they replaced is in backups/{site.name}/{stamp_now}" if n else ""))
    return 1 if missing else 0


def cmd_hold(args, sites):
    """Say why nothing is being translated (for a scheduler that skips its
    runs), so `pending` can tell a person. Cleared by --clear, or by the next
    run that writes something."""
    site = pick_site(sites, args.site)
    if args.clear:
        set_hold(site, None)
        print(f"{site.name}: no longer on hold")
        return 0
    if not args.reason:
        hold = load_behind(site).get("hold")
        print(f"{site.name}: on hold: {hold['reason']}" if hold else
              f"{site.name}: not on hold")
        return 0
    set_hold(site, " ".join(args.reason))
    print(f"{site.name}: on hold: {' '.join(args.reason)}")
    return 0


def cmd_pending(args, sites):
    """Say in plain words what is waiting for translation and why. Exit 0."""
    targets = [pick_site(sites, args.site)] if args.site else list(sites.values())
    data = collect_pending(targets)
    if args.json:
        print(json.dumps(data, indent=1, ensure_ascii=False))
        return 0
    print("\n".join(x for x in summary_lines(data) if not x.startswith("What waits")))
    total = {t.name: len(t.languages) for t in targets}
    for title, person in (("Needs a person", True), ("Waiting, no action needed", False)):
        group = [i for i in data["items"] if i["needs_person"] == person]
        if not group:
            continue
        print(f"\n{title} ({len(group)})")
        for i in group:
            langs = (f"all {total[i['site']]} languages" if i["all_languages"]
                     and total[i["site"]] > 1 else ", ".join(i["langs"]))
            name = (f"catalog texts from {i['page']}: {i['strings']}" if i["kind"] ==
                    "catalog" else i["page"])
            print(f"  {name} ({langs}), waiting {_days_words(i['days'])}")
            print(f"      why:  {i['reason'][:200]}")
            print(f"      next: {i['next']}")
            if i["command"]:
                print(f"      run:  {i['command']}")
    return 0


# ------------------------------------------------------------ keys
# Every credential the tool uses, by name: where it comes from, whether it is
# there, and (--test) whether the service accepts it. A value is never shown.
def _key_name(source):
    """The key's name from api_key_source() ("env X", "X in <file>", "config")."""
    return source.removeprefix("env ").split(" in ")[0]


def _keys_seen_path():
    return os.path.join(STATE_DIR, "keys-seen.json")


def load_keys_seen():
    try:
        with open(_keys_seen_path(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def note_key(name, what):
    d = load_keys_seen()
    d.setdefault(name, {})[what] = now_iso()
    with contextlib.suppress(OSError):
        os.makedirs(STATE_DIR, exist_ok=True)
        write_atomic(_keys_seen_path(), json.dumps(d, indent=1, sort_keys=True), mode=0o600)


def _probe(url, value):
    """(status, detail) of one authenticated GET that changes nothing."""
    headers = {"Authorization": "Bearer " + value} if value else {}
    try:
        with _urlopen(urllib.request.Request(url, headers=headers), timeout=15) as r:
            r.read(1)
        return "accepted", ""
    except urllib.error.HTTPError as e:
        e.close()
        if e.code in (401, 403):
            return "refused", f"HTTP {e.code}"
        if e.code == 402:
            return "accepted", "the plan's usage window is used up"
        return "untested", f"the service answered HTTP {e.code}"
    except (urllib.error.URLError, OSError, ValueError) as e:
        return "untested", f"the service could not be reached ({e.__class__.__name__})"


def _probe_key(url, value):
    """_probe for one key, proving that the answer depends on it: a list that
    is public answers a wrong key too. -> (status, detail), "unproven" then."""
    status, detail = _probe(url, value)
    if status == "accepted" and value and not detail and _probe(url, "")[0] == "accepted":
        return "unproven", "the service answers this check without a key too"
    return status, detail


def site_keys(site, test=False):
    here = os.path.dirname(os.path.realpath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    import review as _review
    rig = Rig(site)
    found = [("translation" + (" (cloud API)" if site.openai else " (model server)"),
              rig.api_key_names(), rig.api_key(), rig.api_key_source(),
              site.endpoint.rstrip("/") + ("/v1/models" if site.openai else "/api/leases"))]
    if site.away.get("api_key_env"):
        name = site.away["api_key_env"]
        value, source = os.environ.get(name, "").strip(), f"env {name}"
        if not value:
            value, path = env_file_value(site.env_files, name)
            source = f"{name} in {path}"
        found.append(("away fallback" + ("" if site.away.get("enabled") else " (off)"),
                      [name], value, source if value else "",
                      str(site.away.get("endpoint", "")).rstrip("/") + "/v1/models"))
    rc = _review.load_review_config(site.name, CONFIG_PATH)
    if rc.enabled:
        rc.env_files = site.env_files
        value, source = rc.resolve_key()
        found.append(("review (second pass)", [rc.api_key_env], value, source,
                      rc.base_url.rstrip("/") + "/models"))
    seen = load_keys_seen()
    out = []
    for used_for, names, value, source, url in found:
        name = _key_name(source) if source else (names[0] if names else "api_key")
        row = {"site": site.name, "used_for": used_for, "name": name,
               "also_accepted": [n for n in names if n != name],
               "source": source or None, "status": "present" if value else "missing",
               "detail": "", "where_to_set": key_where(names or [name]),
               "last_worked": (seen.get(name) or {}).get("last_worked")}
        if test:
            status, detail = _probe_key(url, value)
            if value:
                row["status"] = status if status in ("accepted", "refused") else "present"
                row["detail"] = detail
                if status == "accepted":
                    note_key(name, "last_worked")
                    row["last_worked"] = now_iso()
                elif status == "refused":
                    note_key(name, "last_refused")
                else:
                    row["detail"] = ("not proven: " if status == "unproven"
                                     else "not tested: ") + detail
            elif status == "accepted":
                row["detail"] = "the server answered without one"
            elif status == "refused":
                row["detail"] = "the server requires one"
        out.append(row)
    return out


def cmd_keys(args, sites):
    """List the keys the tool uses, by name and status. Values are never shown.
    Exit 1 when one is missing or refused."""
    targets = [pick_site(sites, args.site)] if args.site else list(sites.values())
    rows = [r for site in targets for r in site_keys(site, args.test)]
    if args.json:
        print(json.dumps({"keys": rows}, indent=1))
    else:
        for r in rows:
            print(f"[{r['site']}] {r['used_for']}: {r['name']}: {r['status'].upper()}"
                  + (f" ({r['detail']})" if r["detail"] else ""))
            print(f"    read from: {r['source'] or 'nowhere yet'}"
                  + (f"; also accepted: {', '.join(r['also_accepted'])}"
                     if r["also_accepted"] else "")
                  + (f"; last worked {r['last_worked'][:10]}" if r["last_worked"] else ""))
            print(f"    to set or replace it: {r['where_to_set']}")
        if not args.test:
            print("presence only; `transforge keys --test` asks each service whether "
                  "it accepts the key")
    bad = [r for r in rows if r["status"] == "refused"
           or r["status"] == "missing" and r["detail"] != "the server answered without one"]
    return 1 if bad else 0


def cmd_status(args, sites):
    targets = sites.values() if args.all or not args.site else [pick_site(sites, args.site)]
    exit_code = 0
    targets = list(targets)
    print("\n".join(summary_lines(collect_pending(targets))) + "\n")
    for site in targets:
        site.glossary_notice()
        manifest = load_manifest(site)
        rows = scan_site(site, manifest)
        # in memory only: `status` holds no lock, and saving here could
        # overwrite what a running job is recording
        manifest.prune(prune_keys(site, manifest, rows))
        counts = {}
        for (rel_src, lang), (state, _) in rows.items():
            counts.setdefault(lang, {s: 0 for s in STATE_ORDER})[state] += 1
        n_src = len({k[0] for k in rows})
        print(f"site {site.name}: {n_src} source pages x {len(site.languages)} "
              f"languages | model {site.model}"
              + (" | pinned to GPU " + " or ".join(str(o) for o in site.device_options)
                 if site.devices else ""))
        print(f"  {'lang':6} " + " ".join(f"{s.lower():>{STATE_W}}" for s in STATE_ORDER))
        for lang in site.languages:
            c = counts.get(lang, {s: 0 for s in STATE_ORDER})
            print(f"  {lang:6} " + " ".join(f"{c[s]:>{STATE_W}}" for s in STATE_ORDER))
        # The table counts manifest states; this says what a VISITOR gets. DRIFT
        # (made under an older model/prompt) and EDITED (hand-corrected) both
        # still match the current English; UNTRACKED pairs have no record of
        # which English they follow, so nobody can tell.
        for lang in site.languages:
            c = counts.get(lang, {s: 0 for s in STATE_ORDER})
            ok = c["CURRENT"] + c["DRIFT"] + c["EDITED"]
            behind = c["MISSING"] + c["STALE"] + c["EDITED+STALE"]
            print(f"  {lang}: {ok} of {n_src} match the current English "
                  f"({c['CURRENT']} current, {c['DRIFT']} drift, {c['EDITED']} "
                  f"hand-edited); behind: {behind}"
                  + (f"; unknown (untracked): {c['UNTRACKED']}" if c["UNTRACKED"] else ""))
        todo = sum(c["MISSING"] + c["STALE"] for c in counts.values())
        stale_edited = sum(c["EDITED+STALE"] for c in counts.values())
        if todo or stale_edited:
            exit_code = 1
            if args.verbose:
                for (rel_src, lang), (state, _) in sorted(rows.items()):
                    if state in ("MISSING", "STALE", "EDITED+STALE"):
                        print(f"    {state:{STATE_W}} {lang} {rel_src}")
        # Never print "all current" while a pair is out of date, whatever
        # protects it: that wording would hide stale pairs.
        if todo:
            print(f"  -> {todo} sibling(s) need translation")
        elif stale_edited:
            print("  -> 0 sibling(s) need automatic translation")
        else:
            print("  -> 0 sibling(s) need translation — all current")
        if stale_edited:
            print(f"  -> {stale_edited} hand-edited sibling(s) are out of date too "
                  f"(protected — re-translate with --force --files)")
        flagged = sorted((lang, rel) for (rel, lang) in rows
                         if (manifest.get(rel, lang) or {}).get("attention"))
        if flagged:
            print(f"  -> {len(flagged)} of those are flagged for a person (never counted "
                  "as current): "
                  + ", ".join(f"{lang} {os.path.basename(rel)} ("
                              + attention_label((manifest.get(rel, lang) or {}).get("attention"))
                              + ")" for lang, rel in flagged[:12])
                  + (" ..." if len(flagged) > 12 else ""))
        specs = catalog_specs(site)
        if specs:
            per = {l: [catalog_state(site, c, l) for c in specs] for l in site.languages}
            print(f"  catalogs: {len(specs)} source file(s), "
                  f"{per and sum(st['total'] for st in next(iter(per.values())))} string(s) each language")
            for lang, sts in per.items():
                pend = sum(len(st["pending"]) for st in sts)
                locked = sum(len(st["locked_stale"]) for st in sts)
                kept = sum(len(st["failed"]) for st in sts)
                errs = [st["error"] for st in sts if st["error"]]
                print(f"  {lang:6} pending {pend}" + (f", locked+stale {locked}" if locked else "")
                      + (f", English kept {kept} (failed verification; run --retry-failed retries)" if kept else "")
                      + (f", ERROR {'; '.join(errs)}" if errs else ""))
                if pend or errs:
                    exit_code = 1
                if args.verbose:
                    for c, st in zip(specs, sts):
                        if st["pending"]:
                            print(f"    {st['state']}({len(st['pending'])}) {lang} {c['source']}")
    return exit_code


def cmd_plan(args, sites):
    site = pick_site(sites, args.site)
    manifest = load_manifest(site)
    langs = args.langs or site.languages
    files = resolve_files(site, args.files)
    follow = bool(getattr(args, "follow_english", False) or site.follow_english)
    jobs, _ = build_jobs(site, manifest, langs, files, args.force, follow=follow)
    for rel_src, lang, state, _ in jobs:
        print(f"{state:>18} {lang} {rel_src} -> {sibling_path(rel_src, lang)}")
    n_cat = print_catalog_plan(site, langs, files, args.force, follow=follow)
    scope = (", ".join(files) if files else f"site {site.name}")
    print(f"{len(jobs) + n_cat} job(s) ({scope}, " + ", ".join(langs) + ")")
    return 0


def cmd_accept(args, sites):
    site = pick_site(sites, args.site)
    manifest = load_manifest(site, writer=True)
    files = resolve_files(site, args.files)
    langs = args.langs or site.languages
    n = kept = 0
    for rel_src in discover_sources(site):
        if files and rel_src not in files:
            continue
        src_sha = sha256_text(read_text(os.path.join(site.root, rel_src)))
        for lang in langs:
            out_rel = sibling_path(rel_src, lang)
            out_abs = os.path.join(site.root, out_rel)
            if not os.path.isfile(out_abs):
                continue
            state, _ = classify(site, manifest, rel_src, lang)
            entry = manifest.get(rel_src, lang)
            if files and entry and state in ("CURRENT", "DRIFT", "EDITED"):
                text = read_text(out_abs)
                if prose_problems(
                        split_frontmatter(read_text(os.path.join(site.root, rel_src)))[1],
                        split_frontmatter(text)[1]):
                    # "looks incomplete" answered by a person: remembered for
                    # exactly this text; nothing else about the record changes
                    manifest.set(rel_src, lang, {**entry, "prose_ok": sha256_text(text)})
                    n += 1
                    continue
            if state in ("UNTRACKED", "EDITED", "EDITED+STALE", "STALE") \
                    or (args.all and state != "CURRENT"):
                record = {
                    "src_sha": src_sha,
                    "out_sha": sha256_text(read_text(out_abs)),
                    "cfg": site.cfg_hash(), "model": "(accepted-existing)",
                    "out": out_rel, "translated_at": now_iso(),
                    "duration_s": 0, "accepted": True}
                if (state in ("EDITED", "EDITED+STALE") or (entry or {}).get("hand")) \
                        and not getattr(args, "release", False):
                    record["hand"] = True     # a person's text stays protected
                    kept += 1
                manifest.set(rel_src, lang, record)
                n += 1
    manifest.save()
    print(f"accepted {n} existing sibling(s) as current"
          + (f"; {kept} of them hand-edited and still protected (--release hands "
             "them back to the tool)" if kept else ""))
    return 0


def skeleton_deltas(en_text, sib_text, lang, site):
    """What a sibling's body lacks to be a translation of THIS English: the
    markers that follow an English edit (headings, links and their targets,
    images, tables, code spans). Paragraph and emphasis counts are left out:
    a person translating by hand merges and splits those freely."""
    _, eb = split_frontmatter(en_text)
    _, sb = split_frontmatter(sib_text)
    sb = strip_lang_prefix(sb, lang, site)
    out = [f"{name} {a} -> {b}" for name, pat in STRUCTURE_CHECKS
           for a, b in [(count(eb, pat), count(sb, pat))] if a != b]
    a, b = len(MD_HEADING_RE.findall(_without_code(eb))), len(MD_HEADING_RE.findall(_without_code(sb)))
    if a != b:
        out.append(f"markdown headings {a} -> {b}")
    out += [f"{name} {a} -> {b}" for name, a, b in md_code_deltas(eb, sb)]
    out += link_target_problems(eb, sb, lang, site)
    return out


def cmd_baseline(args, sites):
    """Record section baselines so siblings can follow English section by
    section (see reuse_plan). Writes only the manifest, never a page.

      * every entry whose English is still the one it was made from gets its
        baseline from the current English (always);
      * --from DIR...: an entry whose English has moved on gets its baseline
        from the OLD English, found by its hash anywhere under DIR (a backup
        tree);
      * --untracked-from DIR: an UNTRACKED (hand-made) sibling gets a record
        tied to the English at DIR/<same path> -- a snapshot of the site from
        when the hand translations were made (the site root itself works for
        siblings written after their English last changed: older ones are
        skipped). The record is marked `hand`, so
        the pair stays protected (EDITED, or EDITED+STALE once the English
        moves on) and follows English only under follow_english.

    A wrong record is the worst outcome there is (a stale page that reads as
    current for good), so a hand record is written only when the sibling also
    LOOKS like a translation of that English: same headings, links, images,
    tables and code spans (skeleton_deltas). A sibling that fails that is
    skipped and stays "untracked" (reported, never called current). Numbers of
    the English the sibling lacks are listed ("check"); `repair --hand` fixes
    those parts. Records that rest on file dates for an English page edited
    shortly before the sibling was saved are listed too: read those by eye.

      * --adopt-updated: a sibling the tool has a record for, that a person
        edited AFTER its English changed and that carries the current
        English's headings, links, code spans and numbers, is recorded as
        following the current English (marked `hand`, listed as "adopted").
        Without the switch such a pair stays EDITED+STALE and follow_english
        re-translates every block whose English changed -- including blocks
        the person had already brought up to date. The evidence is the file
        date plus the matching content: a change of wording alone that the
        person missed cannot be seen. Use it when you know the hand update
        was complete.
    """
    site = pick_site(sites, args.site)
    manifest = load_manifest(site, writer=not args.dry_run)
    sources = discover_sources(site)
    n_cur = backfill_baselines(site, manifest, sources)
    index = {}
    for d in args.from_dirs or []:
        for dp, _dn, fns in os.walk(os.path.expanduser(d)):
            for fn in fns:
                if not fn.endswith((".md", ".html")) or LANG_SUFFIX_RE.search(fn):
                    continue
                p = os.path.join(dp, fn)
                try:
                    index.setdefault(sha256_text(read_text(p)), p)
                except (OSError, UnicodeDecodeError):
                    continue
    snap_root = os.path.expanduser(args.untracked_from) if args.untracked_from else None
    n_old = n_hand = 0
    skipped, check, dated, adopted = [], [], [], []
    for rel in sources:
        for lang in site.languages:
            out_rel = sibling_path(rel, lang)
            out_abs = os.path.join(site.root, out_rel)
            if not os.path.isfile(out_abs):
                continue
            e = manifest.get(rel, lang)
            if e is not None and getattr(args, "adopt_updated", False):
                src_abs = os.path.join(site.root, rel)
                cur, sib = read_text(src_abs), read_text(out_abs)
                touched = sha256_text(sib) != e.get("out_sha") or bool(e.get("hand"))
                if (e.get("src_sha") != sha256_text(cur) and touched
                        and not e.get("attention")
                        and os.path.getmtime(out_abs) >= os.path.getmtime(src_abs)
                        and not skeleton_deltas(cur, sib, lang, site)
                        and number_repair_plan(site, cur, sib, lang) == (None, None)):
                    base = section_baseline(site, cur, sib)
                    if base:
                        hours = (os.path.getmtime(out_abs) - os.path.getmtime(src_abs)) / 3600.0
                        manifest.set(rel, lang, {
                            **e, **base, "src_sha": sha256_text(cur),
                            "out_sha": sha256_text(sib), "hand": True,
                            "adopted_at": now_iso(), "adopted_from": e.get("src_sha")})
                        adopted.append((lang, rel, hours))
                        continue
            if e is not None:
                if e.get("src_sections") or not index:
                    continue
                old = index.get(e.get("src_sha"))
                if not old:
                    skipped.append((lang, rel, "old English not found"))
                    continue
                base = section_baseline(site, read_text(old), read_text(out_abs))
                if not base:
                    skipped.append((lang, rel, "section counts differ"))
                    continue
                manifest.set(rel, lang, {**e, **base})
                n_old += 1
            elif snap_root:
                snap = os.path.join(snap_root, rel)
                if not os.path.isfile(snap):
                    skipped.append((lang, rel, "not in the snapshot"))
                    continue
                # The live site as its own snapshot: only for a sibling written
                # AFTER the English last changed (it can only follow that one).
                if os.path.realpath(snap) == os.path.realpath(
                        os.path.join(site.root, rel)) and \
                        os.path.getmtime(snap) > os.path.getmtime(out_abs):
                    skipped.append((lang, rel, "the English changed after the "
                                               "sibling was written"))
                    continue
                old_text, sib = read_text(snap), read_text(out_abs)
                base = section_baseline(site, old_text, sib)
                if not base:
                    skipped.append((lang, rel, "section counts differ"))
                    continue
                differs = skeleton_deltas(old_text, sib, lang, site)
                if differs:
                    skipped.append((lang, rel, "does not look like a translation of "
                                    "that English (" + "; ".join(differs[:3]) + ")"))
                    continue
                plan, _why = number_repair_plan(site, old_text, sib, lang)
                if plan:
                    check.append((lang, rel, plan["lost"]))
                gap = os.path.getmtime(out_abs) - os.path.getmtime(snap)
                if 0 <= gap < 3 * 86400:
                    dated.append((lang, rel, gap / 3600.0))
                manifest.set(rel, lang, {
                    "src_sha": sha256_text(old_text), "out_sha": sha256_text(sib),
                    "cfg": site.cfg_hash(), "model": "(hand-made)", "out": out_rel,
                    "translated_at": now_iso(), "duration_s": 0, "hand": True,
                    **base})
                n_hand += 1
    for lang, rel, why in skipped[:80]:
        print(f"  skipped {lang} {rel}: {why}")
    for lang, rel, lost in check[:80]:
        print(f"  check   {lang} {rel}: numbers of the English not in the sibling: "
              + ", ".join(lost[:8]))
    if dated:
        print(f"  {len(dated)} hand-made record(s) rest on file dates: the English was "
              "edited less than 3 days before the sibling was saved. Read these by eye:")
        for lang, rel, hours in sorted(dated, key=lambda d: d[2])[:80]:
            print(f"    dated   {lang} {rel}: sibling saved {hours:.1f} h after the English")
    for lang, rel, hours in adopted[:200]:
        print(f"  adopted {lang} {rel}: edited by hand {hours:.1f} h after the English "
              "changed and carries its headings, links, code and numbers")
    print(f"baseline: {n_cur} from the current English, {n_old} from old English, "
          f"{n_hand} hand-made record(s)"
          + (f", {len(adopted)} hand-updated pair(s) adopted as current" if adopted else "")
          + f"; {len(skipped)} skipped, "
          f"{len(check)} with numbers to check"
          + (" (dry run: nothing written)" if args.dry_run else ""))
    if not args.dry_run:
        manifest.save()
    return 0


# What a published copy may carry that a new translation may not: a paragraph
# or code mark the English lacks, or an internal link that could now point at
# the page in the reader's language. Worth a look, not worth holding a publish.
_ADDED_RE = re.compile(r"^(<p> tags|inline code|<code> tags): (\d+) -> (\d+)$")


def is_minor(problem):
    m = _ADDED_RE.match(problem)
    return bool(m and int(m.group(3)) > int(m.group(2))) \
        or problem.startswith("link should be /")


def cmd_verify(args, sites):
    site = pick_site(sites, args.site)
    manifest = load_manifest(site)
    bad, behind, fixes, relink = 0, {}, {}, False
    for rel_src in discover_sources(site):
        src = read_text(os.path.join(site.root, rel_src))
        for lang in site.languages:
            out_abs = os.path.join(site.root, sibling_path(rel_src, lang))
            if not os.path.isfile(out_abs):
                continue
            out_text = read_text(out_abs)
            problems = verify_structure(src, out_text, lang, site)
            # the prose checks refuse new model output; for a copy already
            # there they are a warning, not a reason to hold a publish
            soft = prose_problems(split_frontmatter(src)[1], split_frontmatter(out_text)[1])
            hard = [p for p in problems if p not in soft]
            state = classify(site, manifest, rel_src, lang)[0]
            if state in ("STALE", "EDITED+STALE"):
                # made from an older English: comparing the two says nothing,
                # except for what no copy may ever carry
                hard = [p for p in hard
                        if p.startswith(("active content", "the word NSFW"))]
                s_body = split_frontmatter(src)[1]
                o_body = split_frontmatter(out_text)[1]
                hard += [f"{name}: {a} -> {b}" for name, pat in (
                    ("active content: <script> not in the English", r"<script\b"),
                    ("active content: <form> not in the English", r"<form\b"),
                    ("active content: <meta> not in the English", r"<meta\b"),
                    ("active content: <base> not in the English", r"<base\b"))
                    for a, b in [(len(re.findall(pat, s_body, re.I)),
                                  len(re.findall(pat, o_body, re.I)))] if b > a]
                left, english = len(o_body.strip()), len(s_body.strip())
                if (not left and english) or (left < 40 and english >= 400):
                    hard.append(f"nearly empty: {len(s_body.strip())} characters of "
                                f"English, {len(o_body.strip())} in the copy")
                soft = []
                if not hard:
                    behind.setdefault(rel_src, []).append(lang)
            minor = [p for p in hard if is_minor(p)]
            hard = [p for p in hard if p not in minor]
            relink = relink or any(p.startswith("link should be /") for p in minor)
            if hard:
                bad += 1
                fixes.setdefault(rel_src, []).append(lang)
                print(f"BAD {lang} {rel_src}: {'; '.join(hard)}")
            if minor:
                print(f"WARN {lang} {rel_src}: {'; '.join(minor)}")
            entry = manifest.get(rel_src, lang) or {}
            if soft and entry.get("prose_ok") != sha256_text(out_text):
                print(f"WARN {lang} {rel_src}: looks incomplete: {'; '.join(soft)}")
    for rel, langs_ in behind.items():
        print(f"BEHIND {rel}: {' '.join(langs_)} (waiting for a run; see `transforge pending`)")
    for rel, langs_ in fixes.items():
        print(f"fix: transforge run --force --site {site.name} --files {rel} "
              f"--langs {' '.join(langs_)}")
    if relink:
        print(f"fix (links only, no model): transforge repair --links --site {site.name}")
    print(f"verify: {bad} problem file(s)" if bad else "verify: all structural checks pass")
    return 1 if bad else 0


def cmd_single(args, sites):
    # site auto-detect from path, else first site as parameter donor
    src_abs = os.path.abspath(os.path.expanduser(args.file))
    site = None
    for s in sites.values():
        if under_root(src_abs, s.root):
            site = s
            break
    site = site or (pick_site(sites, args.site) if args.site else next(iter(sites.values())))
    site = with_priority(site, args)
    rig = Rig(site)
    if not args.no_warmup:
        warmup(site, rig, quiet=True)
    tr = Translator(site, rig)
    text = read_text(src_abs)
    out = tr.translate_document(text, args.lang)
    out_path = args.out or (os.path.splitext(src_abs)[0] + f".{args.lang}"
                            + os.path.splitext(src_abs)[1])
    write_atomic(out_path, out)
    print(f"OK {args.lang}: {out_path}")
    lost = [d for e in tr.number_losses for d in e["lost"]]
    if lost:
        print(f"ATTN {args.lang}: numbers of the English still missing after the repair "
              "attempts: " + ", ".join(dict.fromkeys(lost)), file=sys.stderr)
    return 0


def cmd_text(args, sites):
    """`transforge text` -- translate stdin or an argument as plain text (a
    pasted paragraph, a chat export, a snippet): the same warmup/lease-check/
    sampling path as every other command, none of the frontmatter/HTML
    structure machinery (there is no structure to preserve in plain text)."""
    site = pick_site(sites, args.site)
    if args.model:
        site = copy.copy(site)
        site.model = args.model
    text = args.text if args.text is not None else sys.stdin.read()
    if not text.strip():
        die("no text given (pass TEXT or pipe it on stdin)")

    rig = Rig(site)
    try:
        if not args.no_warmup:
            warmup(site, rig, quiet=True)
    except urllib.error.HTTPError as e:
        # reachable, but the server refused: not an unreachable-rig condition
        print(http_refusal_message(e, site), file=sys.stderr)
        return http_refusal_exit_code(e)
    except (urllib.error.URLError, OSError) as e:
        print(f"rig unreachable: {e}", file=sys.stderr)
        return 4
    except RigAuthError as e:
        print(str(e), file=sys.stderr)
        return USAGE_ERROR
    except RigLeased:
        raise                         # main(): one line, exit 6
    except RuntimeError as e:
        print(f"warmup failed: {e}", file=sys.stderr)
        return 1

    tr = Translator(site, rig)
    try:
        out = tr.translate_text(text, args.to, args.from_lang)
    except RigLeased:
        raise
    except RuntimeError as e:
        print(f"translation failed: {e}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps({"from": args.from_lang, "to": args.to,
                          "model": site.model, "text": out}))
    else:
        print(out)
    return 0


def cmd_warmup(args, sites):
    site = pick_site(sites, args.site)
    rig = Rig(site)
    try:
        workers = warmup(site, rig)
    finally:
        rig.release_lease()           # the model stays loaded; the lease is for a run
    print(f"ready: {site.model} — {workers} worker slot(s)")
    return 0


def cmd_models(args, sites):
    site = next(iter(sites.values())) if not args.site else pick_site(sites, args.site)
    rig = Rig(site)
    loaded = {r.get("model_id") or r.get("id"): r for r in rig.status().get("loaded", [])}
    for m in rig.models():
        mid = m.get("id")
        row = loaded.get(mid)
        if row:
            plan = row.get("plan") or {}
            print(f"LOADED  {mid}  parallel={plan.get('parallel')} "
                  f"ctx/slot={plan.get('ctx_per_slot') or plan.get('ctx_size')} "
                  f"state={row.get('state')}")
        else:
            print(f"        {mid}")
    return 0


def cmd_report(args, sites):
    lines = ["## Translation scan (transforge)",
             f"- timestamp: {now_iso()}"]
    total_todo = 0
    total_protected = 0
    total_unknown = 0
    total_attention = 0
    for site in sites.values():
        manifest = load_manifest(site)
        try:
            rows = scan_site(site, manifest)
        except Exception as e:
            lines.append(f"- {site.name}: SCAN FAILED — {e}")
            total_todo += 1
            continue
        missing = [(k, v) for k, v in rows.items() if v[0] == "MISSING"]
        stale = [(k, v) for k, v in rows.items() if v[0] == "STALE"]
        edited = [(k, v) for k, v in rows.items() if v[0] == "EDITED"]
        # Hand-edited AND out of date: protected from a plain run, but NOT
        # current. Folding these into "hand-edited (protected)" is what let
        # this scan report "all current" from 11-07 to 11-11 over 61 pairs.
        stale_edited = [(k, v) for k, v in rows.items() if v[0] == "EDITED+STALE"]
        untracked = [(k, v) for k, v in rows.items() if v[0] == "UNTRACKED"]
        total_todo += len(missing) + len(stale)
        total_protected += len(stale_edited)
        lines.append(f"- **{site.name}**: {len(rows)} pairs — "
                     f"{len(missing)} missing, {len(stale)} stale, "
                     f"{len(edited)} hand-edited (protected), "
                     f"{len(stale_edited)} hand-edited+stale (protected), "
                     f"{len(untracked)} untracked")
        for (rel_src, lang), _ in sorted(missing + stale)[:40]:
            state = rows[(rel_src, lang)][0]
            lines.append(f"  - {state} {lang}: {rel_src}")
        for (rel_src, lang), _ in sorted(stale_edited)[:40]:
            lines.append(f"  - EDITED+STALE {lang}: {rel_src} "
                         f"(out of date; protected, re-translate deliberately)")
        if untracked:
            total_unknown += len(untracked)
            lines.append(f"  - {len(untracked)} untracked pair(s): no record of which "
                         "English they follow, so they can never show as out of date "
                         "(record them: `transforge baseline --untracked-from "
                         "<snapshot of the site>`)")
        # How long the visitor has been reading an older page than the English
        # (since it was first seen behind, not since the last English edit).
        cats = catalog_behind(site, follow=site.follow_english)
        pair_since, cat_since = note_behind(site, rows, cats)
        incomplete_copies(site, rows, write=True)
        ages = [age_days(pair_since[manifest_key(rel, lang)])
                for (rel, lang), (st, _) in rows.items()
                if st in ("MISSING", "STALE", "EDITED+STALE")]
        old = [a for a in ages if a >= 7]
        if old:
            lines.append(f"  - {len(old)} pair(s) behind an English change made "
                         f"7+ days ago (oldest {max(old):.0f} days)")
        for what, key in (("waiting for a run", "pending"),
                          ("hand-locked and out of date", "locked_stale"),
                          ("kept English after failing the checks", "failed")):
            hit = [(len(st[key]), age_days(cat_since[k]))
                   for k, (_, _, st) in cats.items() if st[key]]
            if hit and (key != "pending" or max(a for _, a in hit) >= 7):
                lines.append(f"  - {sum(n for n, _ in hit)} catalog text(s) {what} "
                             f"(oldest {max(a for _, a in hit):.0f} days)")
        fails = load_failures(site)
        repeat = sorted(((v.get("n", 0), k, v) for k, v in fails.items()
                         if isinstance(v, dict) and v.get("n")), reverse=True)
        cut = sorted(k for k, v in fails.items() if isinstance(v, dict) and v.get("open"))
        if cut:
            lines.append(f"  - {len(cut)} pair(s) cut off before they finished (queued "
                         "after fresh pages): " + ", ".join(cut[:8]))
        if repeat:
            lines.append(f"  - {len(repeat)} pair(s) failing verification "
                         "(retried each run, queued after fresh pages):")
            for n, k, v in repeat[:15]:
                rel, _, lang = k.rpartition("|")
                lines.append(f"    - {lang} {rel}: {n} run(s) since "
                             f"{str(v.get('first', '?'))[:10]} — {v.get('why', '')[:120]}")
        flagged = [(rel, lang, (manifest.get(rel, lang) or {}).get("attention"))
                   for (rel, lang) in sorted(rows)
                   if (manifest.get(rel, lang) or {}).get("attention")]
        if flagged:
            total_attention += len(flagged)
            lines.append(f"  - {len(flagged)} pair(s) NEED ATTENTION: written with a number "
                         "of the English still missing, never counted as current:")
            for rel, lang, att in flagged[:20]:
                held = int(att.get("tries", 0)) >= ATTENTION_MAX_TRIES
                lines.append(f"    - {lang} {rel}: " + ", ".join(
                    str(x) for x in (att.get("numbers") or [])[:8])
                    + (f" ({att.get('kept_previous')} part(s) keep their previous text)"
                       if att.get("kept_previous") else "")
                    + (" — HELD after " + str(att.get("tries")) + " tries: a person must "
                       "fix the page (or `repair --files`, or `accept` if the page is right)"
                       if held else f" — try {att.get('tries')} of {ATTENTION_MAX_TRIES}"))
        jobs_r, _plans, skipped_r = repair_candidates(
            site, manifest, rows, site.languages, None, hand=False)
        hand_r = [x for x in skipped_r if x[2].startswith("hand-edited")]
        jobs_r = [j for j in jobs_r if not (manifest.get(j[0], j[1]) or {}).get("attention")]
        if jobs_r or hand_r:
            lines.append(f"  - {len(jobs_r)} translated pair(s) follow the current English "
                         f"but miss a number of it (plus {len(hand_r)} hand-edited): "
                         "`transforge repair --dry-run` lists them, `transforge repair` "
                         "re-translates only the affected parts")
        cat_todo = catalog_pending(site, site.languages)
        if catalog_specs(site):
            lines.append(f"  - string catalogs: {cat_todo} string(s) pending")
        total_todo += cat_todo
    if total_todo:
        lines.append(f"- Fix: `transforge run --site <name>` (local model, no cloud). "
                     f"{total_todo} job(s) pending.")
    if total_protected:
        lines.append(f"- {total_protected} hand-edited sibling(s) are ALSO out of "
                     f"date. A plain run will not touch them: re-translate with "
                     f"`transforge run --site <name> --force --files <slug> "
                     f"--langs <lang>`.")
    if total_attention:
        lines.append(f"- {total_attention} pair(s) need attention (numbers): they are "
                     "counted as stale above; see the list.")
    if not total_todo and not total_protected and not total_unknown:
        english = any("catalog text(s) " in ln for ln in lines)
        lines.append("- Nothing for a run to translate; some catalog texts still wait "
                     "(see above)." if english else
                     "- All translations current. Nothing to do.")
    elif not total_todo and not total_protected:
        lines.append(f"- Nothing to translate, but {total_unknown} untracked pair(s) "
                     "have unknown status.")

    text = "\n".join(lines) + "\n"
    if args.append:
        path = os.path.expanduser(args.append)
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n" + text)
        print(f"appended report to {path}")
    else:
        print(text, end="")
    return 0


def cmd_config(args, sites):
    for name, site in sites.items():
        if args.site and name != args.site:
            continue
        print(f"[sites.{name}]  cfg_hash={site.cfg_hash()}")
        for k in ("root", "content_dirs", "languages", "model", "endpoint",
                  "concurrency", "ctx_per_slot", "prompt_template", "temperature",
                  "no_translate", "link_dirs", "retry_on_verify_fail",
                  "fallback_model", "fallback_prompt_template"):
            print(f"  {k} = {getattr(site, k)}")
        shown = [o[0] if len(o) == 1 else o for o in site.device_options or []]
        print(f"  devices = {shown if site.device_options else None}"
              + ("  (placement options, tried in this order)"
                 if site.device_options and len(site.device_options) > 1 else ""))
        print(f"  follow_english = {site.follow_english}")
        print("  glossary = " + (f"{site.glossary_path} ({len(site.glossary.keep)} kept, "
                                 f"{len(site.glossary.translate)} fixed)"
                                 if site.glossary else "(none)"))
        src = Rig(site).api_key_source()
        print(f"  api_key = {'(set; from ' + src + ')' if src else '(not set)'}")
    return 0


# ------------------------------------------------------------------ log file
LOG_MAX_BYTES = 1_000_000


def log_event(event, **fields):
    """Append one JSON line to STATE_DIR/transforge.log (rotated to .1 at 1 MB).

    Metadata only -- command names, counts, exit codes, never page text or
    keys. Best-effort: a log that cannot be written never fails a command."""
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        path = os.path.join(STATE_DIR, "transforge.log")
        try:
            if os.path.getsize(path) > LOG_MAX_BYTES:
                os.replace(path, path + ".1")
        except OSError:
            pass
        row = {"ts": now_iso(), "event": event, **fields}
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, sort_keys=True) + "\n")
    except Exception:
        pass


# --------------------------------------------------------------------- init
INIT_TEMPLATE = """\
[defaults]
endpoint = "{endpoint}"
model = "{model}"

[sites.{name}]
root = "{root}"
content_dirs = ["content/projects", "content/pages"]
languages = [{languages}]
lang_names = {{ {lang_names} }}
link_dirs = ["projects"]
no_translate = []
translate_fields = ["title", "excerpt"]
"""

def _toml_str(value):
    return json.dumps(str(value))[1:-1]     # JSON string escapes are valid TOML basic-string escapes


def cmd_init(args):
    """Write a starter config.toml. Never overwrites without --force."""
    name = args.name
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        die(f"--name must be letters, digits, '-' or '_' (got {name!r})")
    langs = [x.strip() for x in args.languages.split(",") if x.strip()]
    if not langs or not all(re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]+)?", x) for x in langs):
        die(f"--languages must be a comma list of language codes (got {args.languages!r})")
    if os.path.exists(CONFIG_PATH) and not args.force:
        die(f"{CONFIG_PATH} already exists; edit it, or pass --force to overwrite", 1)
    text = INIT_TEMPLATE.format(
        endpoint=_toml_str(args.endpoint), model=_toml_str(args.model),
        name=name, root=_toml_str(args.root),
        languages=", ".join(f'"{_toml_str(x)}"' for x in langs),
        lang_names=", ".join(f'{_toml_str(x)} = "{LANG_NAMES.get(x, x)}"' for x in langs))
    tomllib.loads(text)                     # never write a file we could not read back
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    write_atomic(CONFIG_PATH, text, 0o600)
    print(f"wrote {CONFIG_PATH}")
    print("next: edit `root` and `model`, export TRANSFORGE_LLM_API_KEY if the "
          "gateway needs a key, then `transforge doctor`")
    log_event("init", config=CONFIG_PATH)
    return 0


# ------------------------------------------------------------------- doctor
def cmd_doctor(args):
    """Check config, site folders, the rig and the key. Read-only: no model is
    loaded and no translation is started. Exit 0 all good, 1 a check failed."""
    rows = []

    def row(ok, what, detail=""):
        rows.append((ok, what, detail))

    if not os.path.isfile(CONFIG_PATH):
        row(False, "config", f"{CONFIG_PATH} not found -- run `transforge init`")
        sites = {}
    else:
        try:
            with open(CONFIG_PATH, "rb") as f:
                cfg = tomllib.load(f)
            defaults = cfg.get("defaults", {})
            sites = {n: SiteConfig(n, defaults, sc) for n, sc in cfg.get("sites", {}).items()}
            row(bool(sites), "config", CONFIG_PATH if sites else "no [sites.*] sections")
        except tomllib.TOMLDecodeError as e:
            row(False, "config", f"not valid TOML: {e}")
            sites = {}
        except SystemExit:
            row(False, "config", "a site section is invalid (see the message above)")
            sites = {}
    if args.site and sites and args.site not in sites:
        row(False, "site", f"no site named {args.site!r} (have: {', '.join(sites)})")
        sites = {}
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        probe = os.path.join(STATE_DIR, ".doctor-probe")
        with open(probe, "w") as f:
            f.write("x")
        os.remove(probe)
        row(True, "state dir", STATE_DIR)
    except OSError as e:
        row(False, "state dir", f"{STATE_DIR} is not writable: {e}")
    for name, site in sites.items():
        if args.site and name != args.site:
            continue
        row(os.path.isdir(site.root), f"[{name}] root", site.root)
        for d in site.content_dirs:
            row(os.path.isdir(os.path.join(site.root, d)), f"[{name}] content dir", d)
        row(bool(site.languages), f"[{name}] languages", ", ".join(site.languages) or "none set")
        rig = Rig(site)
        src = rig.api_key_source()
        row(True, f"[{name}] api key", f"set (from {src})" if src else "not set (fine if the gateway needs none)")
        try:
            ids = [m.get("id") for m in rig.models()]
            row(True, f"[{name}] rig", f"{site.endpoint} answers ({len(ids)} models)")
            row(site.model in ids, f"[{name}] model", site.model if site.model in ids
                else f"{site.model!r} is not offered; `transforge models` lists the ids")
        except urllib.error.HTTPError as e:
            row(False, f"[{name}] rig", http_refusal_message(e))
        except (urllib.error.URLError, ConnectionError, TimeoutError, RigAuthError,
                ValueError, OSError) as e:
            row(False, f"[{name}] rig", f"{site.endpoint} unreachable: {e}")
    for ok, what, detail in rows:
        print(f"{'ok  ' if ok else 'FAIL'} {what}: {detail}")
    failed = [w for ok, w, _ in rows if not ok]
    print("all checks passed" if not failed else f"{len(failed)} check(s) failed")
    log_event("doctor", failed=len(failed))
    return 0 if not failed else 1


# -------------------------------------------------------------------- main
def package_version():
    """Installed distribution version; 'unknown' when run from a bare checkout."""
    try:
        return importlib.metadata.version("transforge")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def main():
    ap = argparse.ArgumentParser(prog="transforge", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version",
                    version=f"transforge {package_version()}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, langs=True, files=False):
        p.add_argument("--site")
        if langs:
            p.add_argument("--langs", nargs="*")
        if files:
            p.add_argument("--files", nargs="*")

    def priority(p):
        p.add_argument("--priority", type=int, choices=(1, 2, 3),
                       help="how urgent this is for the GPU server: 1 = a person is using "
                            "it now, 2 = automated work somebody waits for, 3 = background; "
                            "overrides the config for the lease, the load and every model "
                            "call (StudioForge backend only)")

    p = sub.add_parser("status"); common(p, langs=False)
    p.add_argument("--all", action="store_true")
    p.add_argument("-v", "--verbose", action="store_true")
    follow_help = ("hand-edited siblings whose English changed follow it: only "
                   "the changed sections are re-translated, the rest of the hand "
                   "edit is kept (same as follow_english = true in the config)")
    p = sub.add_parser("pending", help="what is waiting, why, and what happens next")
    common(p, langs=False)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("keys", help="the keys in use, by name and status (never a value)")
    common(p, langs=False)
    p.add_argument("--test", action="store_true",
                   help="ask each service whether it accepts the key (one harmless GET)")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("restore", help="put back a copy that a run replaced")
    common(p, files=True)
    p.add_argument("--stamp", help="which backup (default: the newest)")
    p.add_argument("--list", action="store_true",
                   help="list the backups and change nothing (also the default "
                        "without --files)")
    p.add_argument("--dry-run", action="store_true",
                   help="say what would be restored and change nothing")
    p = sub.add_parser("hold", help="say why nothing is being translated (--clear)")
    common(p, langs=False)
    p.add_argument("reason", nargs="*",
                   help="why runs are being skipped; omitted: show the current hold")
    p.add_argument("--clear", action="store_true", help="end the hold")
    p = sub.add_parser("plan"); common(p, files=True)
    p.add_argument("--force", action="store_true")
    p.add_argument("--follow-english", action="store_true", help=follow_help)
    p = sub.add_parser("run"); common(p, files=True); priority(p)
    p.add_argument("--retry-failed", action="store_true",
                   help="also send catalog strings kept English after failing the "
                        "checks once more (with --files CATALOG nothing else runs)")
    p.add_argument("--follow-english", action="store_true", help=follow_help)
    p.add_argument("--force", action="store_true",
                   help="also (re)translate untracked/edited/current targets "
                        "(edited/current only with explicit --files)")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--workers", type=int)
    p.add_argument("--no-warmup", action="store_true")
    p.add_argument("--limit", type=int)
    p.add_argument("--stop-after", type=float, metavar="SECONDS",
                   help="start no new page after this many seconds; pages in "
                            "flight finish and the run exits 6 (for timer slots)")
    p = sub.add_parser(
        "repair", help="re-translate only the parts of translated pages that lost a number",
        description=cmd_repair.__doc__)
    common(p, files=True)
    priority(p)
    p.add_argument("--hand", action="store_true",
                   help="also repair pages a person edited or made (the part is "
                        "replaced only if the new text carries every number; the "
                        "old file is backed up)")
    p.add_argument("--links", action="store_true",
                   help="no model: only point internal links at the page in the "
                        "sibling's own language where it exists")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--workers", type=int)
    p.add_argument("--no-warmup", action="store_true")
    p.add_argument("--limit", type=int)
    p.add_argument("--stop-after", type=float, metavar="SECONDS",
                   help="start no new page after this many seconds; pages in "
                            "flight finish and the run exits 6 (for timer slots)")
    p = sub.add_parser("single")
    p.add_argument("file"); p.add_argument("--lang", required=True)
    p.add_argument("--out"); p.add_argument("--site")
    p.add_argument("--no-warmup", action="store_true")
    priority(p)
    p = sub.add_parser(
        "text",
        help="translate a pasted paragraph or chat export as plain text",
        description="Translate TEXT (or stdin, if TEXT is omitted) as PLAIN "
                     "TEXT: a pasted paragraph, a chat export, a snippet -- "
                     "not a site page. Frontmatter/HTML structure rules do "
                     "NOT apply here; the request uses the same warmup, "
                     "lease check and sampling settings (temperature, "
                     "prompt_template, extra_params) as every other command.")
    p.add_argument("text", nargs="?", metavar="TEXT",
                   help="text to translate; omitted means read stdin")
    p.add_argument("--to", required=True, metavar="LANG",
                   help="target language code (e.g. ja, es, fr)")
    p.add_argument("--from", dest="from_lang", default="en", metavar="LANG",
                   help="source language code (default: en)")
    p.add_argument("--model", metavar="ID",
                   help="override the configured model for this call only")
    p.add_argument("--json", action="store_true",
                   help='emit {"from","to","model","text"} instead of plain stdout')
    p.add_argument("--site")
    p.add_argument("--no-warmup", action="store_true")
    p = sub.add_parser("accept"); common(p, files=True)
    p.add_argument("--all", action="store_true")
    p.add_argument("--release", action="store_true",
                   help="hand an edited copy back to the tool: it may be replaced "
                        "by the next run (by default a person's text stays protected)")
    p = sub.add_parser("verify"); common(p, langs=False)
    p = sub.add_parser(
        "baseline", help="record section baselines (manifest only, never a page)",
        description=cmd_baseline.__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--site")
    p.add_argument("--from", dest="from_dirs", nargs="*", metavar="DIR",
                   help="backup trees to search for the old English by hash")
    p.add_argument("--untracked-from", metavar="DIR",
                   help="site snapshot the hand-made (untracked) siblings were made from")
    p.add_argument("--adopt-updated", action="store_true",
                   help="record hand-edited siblings that already match the current "
                        "English (edited after it changed; same headings, links, code "
                        "and numbers) as following it")
    p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("warmup"); common(p, langs=False)
    p = sub.add_parser("models"); common(p, langs=False)
    p = sub.add_parser("report"); p.add_argument("--append")
    p = sub.add_parser("config"); p.add_argument("--site")
    p = sub.add_parser("init", help="write a starter config.toml")
    p.add_argument("--name", default="example", help="site name (default: example)")
    p.add_argument("--root", default="~/sites/example", help="site folder")
    p.add_argument("--languages", default="ja,de", help="comma list of target languages")
    p.add_argument("--endpoint", default="http://localhost:1234")
    p.add_argument("--model", default="publisher/repo/file-stem")
    p.add_argument("--force", action="store_true", help="overwrite an existing config")
    p = sub.add_parser("doctor", help="check config, folders, the rig and the key (read-only)")
    p.add_argument("--site")

    # cloud review stage lives in review.py (resolve through the install symlink)
    sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
    import review as _review
    _review.add_cli(sub)

    args = ap.parse_args()
    if args.cmd in ("init", "doctor"):      # must work before a valid config exists
        sys.exit({"init": cmd_init, "doctor": cmd_doctor}[args.cmd](args))
    _, sites = load_config()
    fn = {"status": cmd_status, "pending": cmd_pending, "keys": cmd_keys,
          "restore": cmd_restore, "hold": cmd_hold,
          "plan": cmd_plan, "run": cmd_run,
          "single": cmd_single, "text": cmd_text, "accept": cmd_accept,
          "verify": cmd_verify, "warmup": cmd_warmup, "models": cmd_models,
          "baseline": cmd_baseline, "repair": cmd_repair,
          "report": cmd_report, "config": cmd_config,
          "review": _review.cmd_review}[args.cmd]
    try:
        writes = (args.cmd in ("run", "repair", "baseline", "accept", "review", "restore")
                  and not getattr(args, "dry_run", False))
        if writes:
            with site_lock(pick_site(sites, args.site).name):
                rc = fn(args, sites)
        else:
            rc = fn(args, sites)
    except RigAuthError as e:
        print(str(e), file=sys.stderr)
        rc = USAGE_ERROR
    except urllib.error.HTTPError as e:
        # `models` / `warmup` talk to the rig without their own handler: a
        # refusal is a one-line message and the documented exit code, not a
        # traceback.
        print(http_refusal_message(e), file=sys.stderr)
        rc = http_refusal_exit_code(e)
    except QuotaExhausted as e:
        print(str(e), file=sys.stderr)
        rc = QUOTA_EXHAUSTED
    except RigLeased as e:
        print(f"rig leased by '{e.lease.get('holder') or '?'}' ({e}) — backing off",
              file=sys.stderr)
        rc = SITE_BUSY
    except (urllib.error.URLError, ConnectionError, TimeoutError, ServerDown) as e:
        print(f"rig unreachable: {e}", file=sys.stderr)
        rc = 4
    except OSError as e:
        if e.errno not in DISK_ERRNOS:
            raise
        print(disk_message(e), file=sys.stderr)
        rc = 1
    if args.cmd in ("run", "repair", "single", "text", "accept", "warmup", "review"):
        log_event("command", cmd=args.cmd, exit=rc)
    sys.exit(rc)


if __name__ == "__main__":
    main()
