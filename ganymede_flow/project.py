"""The project manifest, ganymede.toml.

    [project]
    name = "my-app"
    language = "1"                      # the language version (docs/language.md); absent means "1"

    [run]
    journal = ".ganymede/journal.db"        # relative to the manifest's directory, "tinydb:.ganymede/journal.json" or "postgresql://..." (docs/journal.md)
    journal_key_env = "GANYMEDE_JOURNAL_KEY"  # with this variable set, run contents are encrypted (docs/journal.md)
    max_tokens = 4096                   # output tokens allowed per model call
    max_rounds = 8                      # model calls one agent may make
    max_retries = 2                     # validation retries per agent
    max_parallel = 8                    # `par` branches and `par for` items running at the same time
    thread_ttl = "30d"                  # forget what a thread remembers once it has been idle this long (s, min, h, d)

    [models]                            # aliases for `model fast` / `model large` in .gmd files
    default = "claude-sonnet-5-5"
    fast = "claude-haiku-5-5"
    cheap = "openai:some-model"         # PROVIDER:model sends it to [providers.PROVIDER]; a bare id goes to Anthropic

    [providers.openai]                  # optional: models from other APIs
    kind = "openai"                     # "anthropic", or "openai" for any OpenAI-compatible chat completions API
    key_env = "OPENAI_API_KEY"          # the variable holding its key (the key never goes in this file)
    base_url = "https://api.openai.com/v1"      # for a local server (Ollama, vLLM) give its URL and leave key_env out

    [host]
    paths = ["tools"]                   # directories searched for `= python "module:function"` tools
    mode = "subprocess"                 # tools run in worker processes (default); "inprocess" for debugging
    python = ".venv/bin/python"         # interpreter for Python tools (default: the one running flow)
    node = "node"                       # Node 22.6+ for `= ts "module:function"` tools
    timeout_seconds = 60                # a tool call running longer than this is killed
    env = ["MY_TOOL_TOKEN"]             # environment variables workers may see (they get no others)

    [mcp.github]                        # an MCP server for `= mcp "github:tool"` tools, started with the run
    command = ["npx", "-y", "@modelcontextprotocol/server-github"]
    env = ["GITHUB_PERSONAL_ACCESS_TOKEN"]  # passed through from the environment (it gets no others)

    [mcp.search]                        # a remote one, over streamable HTTP
    url = "https://search.example.com/mcp"
    headers = { Authorization = "Bearer ${SEARCH_TOKEN}" }   # ${VAR} comes from the environment
    timeout_seconds = 30                # per call (default: [host] timeout_seconds)

    [capabilities]                      # what a made-up capability kind may touch, enforced while tools run
    "db.write" = ['net("db.internal")'] # (kinds with no entry are checked before the run only: W006)
    "pricing.override" = []             # nothing: pure computation

    [prices."claude-sonnet-5-5"]        # USD per million tokens, from your provider's pricing page.
    input = 3.00                        # Needed only if a flow declares a `cost` budget; never guessed.
    output = 15.00
    cache_read = 0.30                   # optional, both or neither: with them, prompts of this model are cached
    cache_write = 3.75

    [estimate]                          # assumptions for `gmd estimate` (the worst case is an upper bound
    input_tokens = 4000                 # under these, not a prediction)
    tool_result_tokens = 1000
    tools_per_round = 4
    model_seconds = 30
    tool_seconds = 5

    [serve]                             # `gmd serve`: HTTP API, webhooks and schedules
    host = "127.0.0.1"                  # loopback by default; put TLS and auth in front before exposing it
    port = 8787
    max_concurrent_runs = 4
    resume_interrupted = false          # on start, resume runs a crash left in progress

    [[serve.hooks]]                     # POST /hooks/ticket, signed with HMAC-SHA256 (X-Ganymede-Signature)
    name = "ticket"
    flow = "triage"
    secret_env = "TICKET_HOOK_SECRET"   # the secret itself lives in the environment, never in this file
    signature = "timestamped"           # (default), "body" for senders like GitHub that sign the body alone,
                                        # or "stripe" for Stripe webhooks (Stripe-Signature)

    [[serve.hooks]]                     # POST /hooks/paid sends event `paid` to a waiting run instead
    name = "paid"
    event = "paid"
    run_field = "metadata.run_id"       # where in the JSON body the run id is
    value_field = "data"                # the event's value (default: the whole body)
    flow = "checkout"                   # optional: only runs of this flow take it
    secret_env = "PAYMENT_HOOK_SECRET"

    [[serve.notify]]                    # post a message when a run suspends and needs a person
    name = "ops"
    url_env = "OPS_NOTIFY_URL"          # the URL lives in the environment (an incoming-webhook URL is a secret)
    format = "slack"                    # "json" (the default) is a JSON body; "slack" is {"text": ...}

    [[serve.schedules]]                 # `every` = interval ("30s", "5min", "1h") or `at` = daily "09:00"
    name = "morning"
    flow = "digest"
    at = "09:00"
    args = ["daily"]
"""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Optional, Union

from .budget import Price, _parse_one, wait_seconds
from .errors import GanymedeError
from .journal_pg import is_database_url
from .journal_store import TINYDB_PREFIX, backend_path, is_backend_url

MANIFEST_NAME = "ganymede.toml"
JOURNAL_ENV = "GANYMEDE_JOURNAL"         # names the journal (a path, a tinydb: location or a postgresql:// URL), ahead of ganymede.toml
LANGUAGE_VERSIONS = ("1",)               # language versions this engine can check and run (docs/language.md)
LANGUAGE_DEFAULT = "1"                  # what a project without `language`, or a lone .gmd file, is written in
RUN_LIMITS = ("max_tokens", "max_rounds", "max_retries", "max_parallel")
ESTIMATE_KEYS = ("input_tokens", "tool_result_tokens", "tools_per_round", "model_seconds", "tool_seconds")
SERVE_KEYS = {"host", "port", "max_concurrent_runs", "resume_interrupted", "token_env", "approver_token_env",
              "max_body_bytes", "public_url", "hooks", "schedules", "notify"}
KNOWN_KEYS = {"project": {"name", "language"}, "run": {"journal", "journal_key_env", "thread_ttl", *RUN_LIMITS}, "serve": SERVE_KEYS, "host": {"paths", "mode", "python", "node", "timeout_seconds", "env"},
              "estimate": set(ESTIMATE_KEYS)}


class ManifestError(GanymedeError):
    """ganymede.toml is missing a required value, has a wrong type, or cannot be read."""


HOOK_SIGNATURES = ("timestamped", "body", "stripe")
HOOK_KEYS = {"name", "flow", "event", "secret_env", "file", "signature", "run_field", "value_field"}
_FIELD = re.compile(r"[^.\s]+(\.[^.\s]+)*")


@dataclass
class HookConfig:
    name: str
    flow: Optional[str]                     # the flow it starts; with `event`, optionally the flow whose runs take it
    secret_env: str
    file: Optional[str] = None
    signature: str = "timestamped"          # "body": GitHub-style, the body alone is signed (replayable);
                                            # "stripe": Stripe's `Stripe-Signature: t=...,v1=...`
    event: Optional[str] = None             # send this event to a run instead of starting one
    run_field: Optional[str] = None         # with `event`: dotted path in the JSON body to the run id
    value_field: Optional[str] = None       # with `event`: dotted path to the event's value (None: the whole body)


NOTIFY_KEYS = {"name", "url_env", "secret_env", "flow", "on", "format", "include_value"}
NOTIFY_ON = ("approval", "review", "input", "event", "time")     # what a suspended run can be waiting for
NOTIFY_ON_DEFAULT = ("approval", "review", "input")              # the waits that need a person
NOTIFY_FORMATS = ("json", "slack")


@dataclass
class NotifyConfig:
    """`[[serve.notify]]`: where `gmd serve` posts a message when a run suspends."""
    name: str
    url_env: str                            # the environment variable holding the URL to post to (it is a secret)
    secret_env: Optional[str] = None        # sign the body like a webhook (X-Ganymede-Signature), if set
    flow: Optional[str] = None              # only runs of this flow
    on: tuple = NOTIFY_ON_DEFAULT           # only waits of these kinds
    format: str = "json"                    # "slack": {"text": ...}, which Slack and Mattermost incoming webhooks take
    include_value: bool = False             # put the value awaiting a decision in the message


@dataclass
class ScheduleConfig:
    name: str
    flow: str
    args: list = field(default_factory=list)
    every_ms: Optional[int] = None          # run every N milliseconds...
    at: Optional[str] = None                # ...or daily at "HH:MM" (server-local time)
    file: Optional[str] = None


@dataclass
class ServeConfig:
    host: str = "127.0.0.1"
    port: int = 8787
    max_concurrent_runs: int = 4
    resume_interrupted: bool = False
    token_env: str = "GANYMEDE_SERVE_TOKEN"
    approver_token_env: str = "GANYMEDE_APPROVER_TOKEN"
    max_body_bytes: int = 1_000_000
    hooks: list = field(default_factory=list)
    schedules: list = field(default_factory=list)
    notify: list = field(default_factory=list)
    public_url: Optional[str] = None        # how people reach this server, for the approval links in messages


@dataclass
class Manifest:
    path: Path
    name: Optional[str] = None
    language: str = LANGUAGE_DEFAULT
    journal: Optional[str] = None
    journal_key_env: str = "GANYMEDE_JOURNAL_KEY"     # the environment variable holding the journal key, if any
    models: dict = field(default_factory=dict)
    host_paths: list = field(default_factory=list)
    host_mode: Optional[str] = None
    host_python: Optional[str] = None
    host_node: Optional[str] = None
    host_timeout: Optional[float] = None
    host_env: list = field(default_factory=list)
    serve: ServeConfig = field(default_factory=ServeConfig)
    prices: dict = field(default_factory=dict)        # model id -> Price
    run_limits: dict = field(default_factory=dict)    # max_tokens / max_rounds / max_retries / max_parallel
    thread_ttl: Optional[float] = None                # seconds a thread may stay idle before it is forgotten
    estimate: dict = field(default_factory=dict)      # assumptions for `gmd estimate`
    capabilities: dict = field(default_factory=dict)  # made-up kind -> [Cap] of fs/net/shell grants (W006)
    providers: dict = field(default_factory=dict)     # name -> ProviderConfig, from [providers.NAME]
    mcp: dict = field(default_factory=dict)           # name -> McpServerConfig, from [mcp.NAME]
    warnings: list = field(default_factory=list)

    @property
    def root(self) -> Path:
        return self.path.parent

    def journal_path(self) -> Union[None, str, Path]:
        """run.journal: a path relative to this file; for `tinydb:FILE`, the FILE is relative to it, as a string."""
        if not self.journal:
            return None
        if is_database_url(self.journal):
            return self.journal
        if is_backend_url(self.journal):
            return TINYDB_PREFIX + str(self.root / backend_path(self.journal))
        return self.root / self.journal

    def host_dirs(self) -> list:
        return [self.root / p for p in self.host_paths]


def journal_location(explicit=None, manifest: Optional["Manifest"] = None, default=None, env=None):
    """Where a command's journal is: `explicit` (--journal, journal=), else the GANYMEDE_JOURNAL variable, else
    run.journal in ganymede.toml, else `default`. A `tinydb:` location is returned as the string it is; anything else
    is a Path (`explicit` and the variable are relative to the current folder, run.journal to the manifest)."""
    env = os.environ if env is None else env
    for given in (explicit, env.get(JOURNAL_ENV) or None):
        if given is not None:
            given = str(given)
            return given if given == ":memory:" or is_backend_url(given) or is_database_url(given) else Path(given)
    if manifest is not None and manifest.journal_path() is not None:
        return manifest.journal_path()
    return default

def tool_base_dirs(manifest: Optional["Manifest"], flow_file, root) -> list:
    """The folders a run looks in for tool code: the manifest's [host] paths, the flow file's folder, the folder
    above it (a `src/` layout keeps tools in the project root) and `root` (the project folder, or the current one).
    The folder above is used only when it is inside `root`: a flow file at the top of a project must not make the
    folder that holds the project searched, and its JavaScript readable by the tool sandbox."""
    flow_dir, root = Path(flow_file).resolve().parent, Path(root).resolve()
    dirs = (manifest.host_dirs() if manifest else []) + [flow_dir]
    above = flow_dir.parent
    if above == root or root in above.parents:
        dirs.append(above)
    return dirs + [root]


def find_manifest(start: Path) -> Optional[Path]:
    start = start.resolve()
    for d in [start, *start.parents]:
        candidate = d / MANIFEST_NAME
        if candidate.is_file():
            return candidate
    return None


def load_manifest(path: Path) -> Manifest:
    try:
        # utf-8-sig: a byte-order mark (Notepad, PowerShell 5.1's Set-Content -Encoding utf8) is skipped, as in .gmd files
        data = tomllib.loads(Path(path).read_text(encoding="utf-8-sig"))
    except UnicodeDecodeError as e:
        raise ManifestError(f"{path}: not UTF-8 text ({e.reason} at byte {e.start}); save it as UTF-8") from None
    except tomllib.TOMLDecodeError as e:
        raise ManifestError(f"{path}: invalid TOML: {e}") from None
    m = Manifest(Path(path))

    def section(name):
        v = data.get(name, {})
        if not isinstance(v, dict):
            raise ManifestError(f"{path}: [{name}] must be a table")
        return v

    proj, run, host, models = section("project"), section("run"), section("host"), section("models")
    for sec, keys in KNOWN_KEYS.items():
        for k in section(sec):
            if k not in keys:
                m.warnings.append(f"unknown key `{k}` in [{sec}]")
    for k in data:
        if k not in KNOWN_KEYS and k not in ("models", "prices", "capabilities", "providers", "mcp"):
            m.warnings.append(f"unknown section [{k}]")

    for label, value in (("project.name", proj.get("name")), ("run.journal", run.get("journal")),
                         ("run.journal_key_env", run.get("journal_key_env"))):
        if value is not None and not isinstance(value, str):
            raise ManifestError(f"{path}: {label} must be a string")
    m.name, m.journal = proj.get("name"), run.get("journal")
    if run.get("journal_key_env"):
        m.journal_key_env = run["journal_key_env"]
    m.language = _language_version(proj.get("language"), path)
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in models.items()):
        raise ManifestError(f"{path}: every entry in [models] must be a string")
    m.models = dict(models)
    hp = host.get("paths", [])
    if not isinstance(hp, list) or not all(isinstance(x, str) for x in hp):
        raise ManifestError(f"{path}: host.paths must be a list of strings")
    m.host_paths = list(hp)
    mode = host.get("mode")
    if mode is not None and mode not in ("subprocess", "inprocess"):
        raise ManifestError(f'{path}: host.mode must be "subprocess" or "inprocess"')
    m.host_mode = mode
    for key in ("python", "node"):
        v = host.get(key)
        if v is not None and not isinstance(v, str):
            raise ManifestError(f"{path}: host.{key} must be a string")
        setattr(m, f"host_{key}", v)
    t = host.get("timeout_seconds")
    if t is not None:
        if isinstance(t, bool) or not isinstance(t, (int, float)) or t <= 0:
            raise ManifestError(f"{path}: host.timeout_seconds must be a positive number")
        m.host_timeout = float(t)
    env = host.get("env", [])
    if not isinstance(env, list) or not all(isinstance(x, str) for x in env):
        raise ManifestError(f"{path}: host.env must be a list of strings")
    m.host_env = list(env)

    def positive_int(table, key, label, minimum):
        v = table.get(key)
        if v is None:
            return None
        if isinstance(v, bool) or not isinstance(v, int) or v < minimum:
            raise ManifestError(f"{path}: {label} must be a whole number >= {minimum}")
        return v

    for key in RUN_LIMITS:
        v = positive_int(run, key, f"run.{key}", 0 if key == "max_retries" else 1)
        if v is not None:
            m.run_limits[key] = v
    ttl = run.get("thread_ttl")
    if ttl is not None:
        try:
            m.thread_ttl = wait_seconds(ttl) if isinstance(ttl, str) else None
        except ValueError:
            m.thread_ttl = None
        if m.thread_ttl is None:
            raise ManifestError(f'{path}: run.thread_ttl must be a time with a unit (s, min, h or d), like "30d"')
    est = section("estimate")
    for key in ESTIMATE_KEYS:
        v = positive_int(est, key, f"estimate.{key}", 0)
        if v is not None:
            m.estimate[key] = v

    _load_serve(m, section("serve"), path)
    m.capabilities = _load_capabilities(section("capabilities"), path)

    for model, entry in section("prices").items():
        keys = set(entry) if isinstance(entry, dict) else set()
        if not isinstance(entry, dict) or not {"input", "output"} <= keys or not keys <= PRICE_KEYS:
            raise ManifestError(f'{path}: [prices."{model}"] needs `input` and `output` (USD per million tokens), '
                                f"and may add `cache_read` and `cache_write`; nothing else")
        if ("cache_read" in keys) != ("cache_write" in keys):
            raise ManifestError(f'{path}: [prices."{model}"] needs both `cache_read` and `cache_write`, or neither')
        nums = {}
        for k, v in entry.items():
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
                raise ManifestError(f'{path}: prices."{model}".{k} must be a non-negative number')
            nums[k] = Decimal(str(v))
        m.prices[model] = Price(nums["input"], nums["output"], nums.get("cache_read"), nums.get("cache_write"))
    m.providers = _load_providers(section("providers"), path)
    m.mcp = _load_mcp(section("mcp"), path)
    return m


MCP_KEYS = {"command", "env", "cwd", "url", "headers", "timeout_seconds"}
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


@dataclass
class McpServerConfig:
    """`[mcp.NAME]`: an MCP server whose tools `= mcp "NAME:tool"` declarations call. Either `command` (a local
    server, spoken to over stdio) or `url` (a remote one, over streamable HTTP)."""
    name: str
    command: Optional[list] = None          # argv; the program is looked up on PATH
    env: tuple = ()                         # environment variables passed through (it gets no others but PATH & co.)
    cwd: Optional[Path] = None              # where a local server starts (default: the project folder)
    url: Optional[str] = None
    headers: dict = field(default_factory=dict)   # sent with every request; `${VAR}` is replaced from the environment
    timeout: Optional[float] = None         # seconds a call may take (default: [host] timeout_seconds)


def _load_mcp(table: dict, path) -> dict:
    """[mcp.NAME] tables. Secrets stay in the environment: `env` names variables, and headers refer to them as
    `${VAR}`."""
    out = {}
    for name, entry in table.items():
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
            raise ManifestError(f"{path}: mcp.{name}: a server name is letters, digits, - or _")
        if not isinstance(entry, dict):
            raise ManifestError(f"{path}: mcp.{name} must be a table ([mcp.{name}])")
        unknown = set(entry) - MCP_KEYS
        if unknown:
            raise ManifestError(f"{path}: mcp.{name}: unknown key `{sorted(unknown)[0]}` "
                                f"(keys: {', '.join(sorted(MCP_KEYS))})")
        command, url = entry.get("command"), entry.get("url")
        if (command is None) == (url is None):
            raise ManifestError(f'{path}: mcp.{name} needs exactly one of `command` (a local server: '
                                f'command = ["npx", "-y", "some-server"]) or `url` (a remote one)')
        if command is not None and (not isinstance(command, list) or not command
                                    or not all(isinstance(x, str) and x for x in command)):
            raise ManifestError(f'{path}: mcp.{name}.command must be a list of strings, like ["npx", "-y", "pkg"]')
        if url is not None and not (isinstance(url, str) and re.match(r"^https?://", url)):
            raise ManifestError(f"{path}: mcp.{name}.url must be an http:// or https:// URL")
        env = entry.get("env", [])
        if not isinstance(env, list) or not all(isinstance(x, str) and _ENV_NAME.match(x) for x in env):
            raise ManifestError(f"{path}: mcp.{name}.env must be a list of environment variable names")
        if env and url is not None:
            raise ManifestError(f"{path}: mcp.{name}: `env` is for a local server (`command`); a remote one gets "
                                f"what it needs through `headers`")
        headers = entry.get("headers", {})
        if not isinstance(headers, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                    for k, v in headers.items()):
            raise ManifestError(f'{path}: mcp.{name}.headers must be a table of strings, like '
                                f'{{ Authorization = "Bearer ${{MY_TOKEN}}" }}')
        if headers and command is not None:
            raise ManifestError(f"{path}: mcp.{name}: `headers` are for a remote server (`url`)")
        cwd = entry.get("cwd")
        if cwd is not None and (not isinstance(cwd, str) or command is None):
            raise ManifestError(f"{path}: mcp.{name}.cwd must be a folder (relative to ganymede.toml), "
                                f"for a local server")
        t = entry.get("timeout_seconds")
        if t is not None and (isinstance(t, bool) or not isinstance(t, (int, float)) or t <= 0):
            raise ManifestError(f"{path}: mcp.{name}.timeout_seconds must be a positive number")
        root = Path(path).parent
        out[name] = McpServerConfig(name, list(command) if command else None, tuple(env),
                                    (root / cwd) if cwd else (root if command else None), url, dict(headers),
                                    float(t) if t is not None else None)
    return out


PRICE_KEYS = {"input", "output", "cache_read", "cache_write"}
PROVIDER_KINDS = ("anthropic", "openai")
PROVIDER_KEYS = {"kind", "key_env", "base_url"}
DEFAULT_KEY_ENV = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}
_PROVIDER_NAME = re.compile(r"^[a-z][a-z0-9_-]*$")


@dataclass
class ProviderConfig:
    """`[providers.NAME]`: where models named `NAME:model` are sent. The key itself lives in the environment."""
    name: str
    kind: str                               # anthropic | openai (the OpenAI-compatible chat completions API)
    key_env: Optional[str]                  # None: no key, for a server of your own (kind "openai" with a base_url)
    base_url: Optional[str] = None          # None: the provider's own API


def _load_providers(table: dict, path) -> dict:
    out = {}
    for name, entry in table.items():
        if not _PROVIDER_NAME.match(name):
            raise ManifestError(f"{path}: providers.{name}: a provider name is lowercase letters, digits, - or _")
        if not isinstance(entry, dict):
            raise ManifestError(f"{path}: providers.{name} must be a table ([providers.{name}])")
        unknown = set(entry) - PROVIDER_KEYS
        if unknown:
            raise ManifestError(f"{path}: providers.{name}: unknown key `{sorted(unknown)[0]}` "
                                f"(keys: kind, key_env, base_url)")
        kind = entry.get("kind", name if name in PROVIDER_KINDS else None)
        if kind not in PROVIDER_KINDS:
            raise ManifestError(f'{path}: providers.{name}.kind must be "anthropic" or "openai" '
                                f"(any API compatible with OpenAI's chat completions)")
        base_url = entry.get("base_url")
        if base_url is not None and not (isinstance(base_url, str) and re.match(r"^https?://", base_url)):
            raise ManifestError(f"{path}: providers.{name}.base_url must be an http:// or https:// URL")
        key_env = entry.get("key_env", DEFAULT_KEY_ENV[kind] if name == kind else None)
        keyless = key_env is None and kind == "openai" and base_url is not None   # Ollama, vLLM, llama.cpp: no key
        if not keyless and (not isinstance(key_env, str) or not key_env):
            raise ManifestError(f"{path}: providers.{name}.key_env must name the environment variable that holds "
                                f"its API key (the key itself never goes in this file); only an OpenAI-compatible "
                                f"provider with a base_url, such as a local server, may leave it out")
        out[name] = ProviderConfig(name, kind, key_env, base_url.rstrip("/") if base_url else None)
    return out


def _language_version(value, path) -> str:
    """`[project] language`: absent means 1; a version this engine does not know is refused, never guessed at."""
    if value is None:
        return LANGUAGE_DEFAULT
    if not isinstance(value, str) or not value.isdigit() or value != str(int(value)):
        raise ManifestError(f'{path}: project.language must be a version number in quotes, like "1"')
    if value in LANGUAGE_VERSIONS:
        return value
    newest = max(LANGUAGE_VERSIONS, key=int)
    if int(value) > int(newest):
        from . import __version__
        raise ManifestError(f"{path}: this project is written in ganymede-flow language version {value}, but "
                            f"ganymede-flow {__version__} supports up to version {newest}. Upgrade ganymede-flow "
                            f"and ganymede-flow-cli to run it.")
    raise ManifestError(f"{path}: there is no ganymede-flow language version {value} "
                        f"(supported: {', '.join(LANGUAGE_VERSIONS)})")


_KIND = r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*"    # a capability name, as in .gmd files
_GRANT = re.compile(rf'^({_KIND})(?:\("([^"\\]*)"\))?$')


def _load_capabilities(table: dict, path) -> dict:
    """[capabilities]: what each made-up capability kind may touch, as fs/net/shell grants the sandbox enforces.

        "db.write" = ['net("db.internal")']
        "pricing.override" = []                 # nothing: the tool runs fully locked down for it
    """
    from .nodes import Cap
    from .sandbox import is_enforced_kind

    out = {}
    for kind, grants in table.items():
        if not re.fullmatch(_KIND, kind):
            raise ManifestError(f'{path}: capabilities."{kind}" is not a capability name (like `db.write`)')
        if is_enforced_kind(kind):
            raise ManifestError(f"{path}: capabilities.\"{kind}\": `{kind.split('.')[0]}` is enforced already; "
                                f"[capabilities] maps kinds your project makes up, like `db.write`")
        if not isinstance(grants, list) or not all(isinstance(g, str) for g in grants):
            raise ManifestError(f"{path}: capabilities.\"{kind}\" must be a list of grants in quotes, "
                                f"like ['net(\"db.internal\")'], or [] for none")
        caps = []
        for g in grants:
            m = _GRANT.match(g.strip())
            if not m or not is_enforced_kind(m.group(1)):
                raise ManifestError(f"{path}: capabilities.\"{kind}\": {g!r} is not an fs, net or shell grant "
                                    f"(write e.g. 'net(\"db.internal\")', 'fs.write(\"out/**\")' or 'shell')")
            name, scope = m.group(1), m.group(2)
            if name.split(".")[0] == "net" and scope is not None and ":" in scope:
                raise ManifestError(f"{path}: capabilities.\"{kind}\": {g!r}: a net scope is a host name "
                                    f"pattern, without a port")
            caps.append(Cap(name, scope))
        out[kind] = caps
    return out


_NAME = re.compile(r"^[A-Za-z0-9_-]+$")
_HHMM = re.compile(r"^(\d{2}):(\d{2})$")


def _load_serve(m: Manifest, serve: dict, path) -> None:
    c = m.serve

    def typed(key, kind, label, minimum=None):
        v = serve.get(key)
        if v is None:
            return None
        ok = isinstance(v, kind) and not isinstance(v, bool) if kind is int else isinstance(v, kind)
        if not ok or (minimum is not None and v < minimum):
            raise ManifestError(f"{path}: serve.{key} must be {label}")
        return v

    c.host = typed("host", str, "a string") or c.host
    if serve.get("port") is not None:
        c.port = typed("port", int, "a whole number from 0 to 65535", 0)
        if c.port > 65535:
            raise ManifestError(f"{path}: serve.port must be a whole number from 0 to 65535")
    c.max_concurrent_runs = typed("max_concurrent_runs", int, "a whole number >= 1", 1) or c.max_concurrent_runs
    c.max_body_bytes = typed("max_body_bytes", int, "a whole number >= 1", 1) or c.max_body_bytes
    c.token_env = typed("token_env", str, "the name of an environment variable") or c.token_env
    c.approver_token_env = typed("approver_token_env", str, "the name of an environment variable") or c.approver_token_env
    if serve.get("resume_interrupted") is not None:
        if not isinstance(serve["resume_interrupted"], bool):
            raise ManifestError(f"{path}: serve.resume_interrupted must be true or false")
        c.resume_interrupted = serve["resume_interrupted"]

    seen = set()
    for i, h in enumerate(serve.get("hooks", []) or []):
        if not isinstance(h, dict):
            raise ManifestError(f"{path}: serve.hooks must be an array of tables ([[serve.hooks]])")
        name, flow, secret, event = h.get("name"), h.get("flow"), h.get("secret_env"), h.get("event")
        if not (isinstance(name, str) and _NAME.match(name)):
            raise ManifestError(f"{path}: serve.hooks[{i}].name must be letters, digits, - or _")
        unknown = sorted(set(h) - HOOK_KEYS)
        if unknown:
            raise ManifestError(f"{path}: hook `{name}`: unknown key(s) {', '.join(unknown)} "
                                f"(known: {', '.join(sorted(HOOK_KEYS))})")
        if not isinstance(secret, str) or not secret:
            raise ManifestError(f"{path}: hook `{name}` needs `secret_env` (the environment variable holding its "
                                f"signing secret; hooks are never unsigned)")
        if flow is not None and not isinstance(flow, str):
            raise ManifestError(f"{path}: hook `{name}`: flow must be a flow name")
        if event is None:
            if flow is None:
                raise ManifestError(f"{path}: hook `{name}` needs `flow` (the flow a delivery starts) or `event` "
                                    f"(the event a delivery sends to a run)")
            for k in ("run_field", "value_field"):
                if k in h:
                    raise ManifestError(f"{path}: hook `{name}`: `{k}` only goes with `event`")
        else:
            if not (isinstance(event, str) and _NAME.match(event)):
                raise ManifestError(f"{path}: hook `{name}`: event must be an event name")
            if "run_field" not in h:
                raise ManifestError(f"{path}: hook `{name}` sends event `{event}`, so it needs `run_field`: where "
                                    f"in the JSON body the run id is, like \"metadata.run_id\"")
            for k in ("run_field", "value_field"):
                if k in h and not (isinstance(h[k], str) and _FIELD.fullmatch(h[k])):
                    raise ManifestError(f"{path}: hook `{name}`: {k} must be a dotted path like \"data.object\"")
        if name in seen:
            raise ManifestError(f"{path}: duplicate hook name `{name}`")
        seen.add(name)
        signature = h.get("signature", "timestamped")
        if signature not in HOOK_SIGNATURES:
            raise ManifestError(f'{path}: hook `{name}`: signature must be "timestamped" (the default), "body" '
                                f'(GitHub-style, for senders that cannot add a timestamp) or "stripe" (Stripe webhooks)')
        c.hooks.append(HookConfig(name, flow, secret, h.get("file"), signature, event, h.get("run_field"),
                                  h.get("value_field")))

    if serve.get("public_url") is not None:
        url = typed("public_url", str, "a URL like \"https://flows.example.com\"")
        if not re.match(r"^https?://[^\s/?#]+(/[^\s?#]*)?$", url):
            raise ManifestError(f'{path}: serve.public_url must be a URL like "https://flows.example.com" '
                                f"(http or https, no query)")
        c.public_url = url.rstrip("/")

    seen = set()
    for i, n in enumerate(serve.get("notify", []) or []):
        if not isinstance(n, dict):
            raise ManifestError(f"{path}: serve.notify must be an array of tables ([[serve.notify]])")
        name = n.get("name")
        if not (isinstance(name, str) and _NAME.match(name)):
            raise ManifestError(f"{path}: serve.notify[{i}].name must be letters, digits, - or _")
        unknown = sorted(set(n) - NOTIFY_KEYS)
        if unknown:
            raise ManifestError(f"{path}: notify `{name}`: unknown key(s) {', '.join(unknown)} "
                                f"(known: {', '.join(sorted(NOTIFY_KEYS))})")
        if name in seen:
            raise ManifestError(f"{path}: duplicate notify name `{name}`")
        seen.add(name)
        if not isinstance(n.get("url_env"), str) or not n["url_env"]:
            raise ManifestError(f"{path}: notify `{name}` needs `url_env`: the environment variable that holds the "
                                f"URL to post to (the URL is often a secret, so it never goes in this file)")
        for k in ("secret_env", "flow"):
            if n.get(k) is not None and not (isinstance(n[k], str) and n[k]):
                raise ManifestError(f"{path}: notify `{name}`: {k} must be a non-empty string")
        on = n.get("on", list(NOTIFY_ON_DEFAULT))
        if (not isinstance(on, list) or not on or not all(isinstance(k, str) for k in on)
                or any(k not in NOTIFY_ON for k in on)):
            raise ManifestError(f"{path}: notify `{name}`: `on` must be a list of what a run may wait for: "
                                f"{', '.join(NOTIFY_ON)}")
        fmt = n.get("format", "json")
        if fmt not in NOTIFY_FORMATS:
            raise ManifestError(f'{path}: notify `{name}`: format must be "json" (the default) or "slack"')
        include = n.get("include_value", False)
        if not isinstance(include, bool):
            raise ManifestError(f"{path}: notify `{name}`: include_value must be true or false")
        c.notify.append(NotifyConfig(name, n["url_env"], n.get("secret_env"), n.get("flow"),
                                     tuple(dict.fromkeys(on)), fmt, include))

    seen = set()
    for i, sc in enumerate(serve.get("schedules", []) or []):
        if not isinstance(sc, dict):
            raise ManifestError(f"{path}: serve.schedules must be an array of tables ([[serve.schedules]])")
        name, flow = sc.get("name"), sc.get("flow")
        if not (isinstance(name, str) and _NAME.match(name)) or not isinstance(flow, str):
            raise ManifestError(f"{path}: serve.schedules[{i}] needs a `name` (letters, digits, - or _) and a `flow`")
        if name in seen:
            raise ManifestError(f"{path}: duplicate schedule name `{name}`")
        seen.add(name)
        every, at = sc.get("every"), sc.get("at")
        if (every is None) == (at is None):
            raise ManifestError(f'{path}: schedule `{name}` needs exactly one of `every` ("5min") or `at` ("09:00")')
        every_ms = None
        if every is not None:
            try:
                every_ms = _parse_one("time", every)
            except ValueError as e:
                raise ManifestError(f"{path}: schedule `{name}`: {e}") from None
            if every_ms < 1000:
                raise ManifestError(f"{path}: schedule `{name}`: `every` must be at least 1s")
        if at is not None:
            m_at = _HHMM.match(str(at))
            if not m_at or int(m_at.group(1)) > 23 or int(m_at.group(2)) > 59:
                raise ManifestError(f'{path}: schedule `{name}`: `at` must look like "09:00" (24-hour, local time)')
        args = sc.get("args", [])
        if not isinstance(args, list):
            raise ManifestError(f"{path}: schedule `{name}`: `args` must be a list")
        c.schedules.append(ScheduleConfig(name, flow, args, every_ms, at, sc.get("file")))


def discover(start: Path) -> Optional[Manifest]:
    """Find and load the manifest above `start`, or None."""
    found = find_manifest(start)
    return load_manifest(found) if found else None

