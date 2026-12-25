"""CLI argument parsing and model mapping for the Pi compatibility bridge."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

# Version reported by `ethan-pi --version`.
# Orca's structured chat requires >= 0.84.0 (and >= 1.0.4 / >= 1.5.1 enable its
# limited-tools and background-compaction capability paths).
COMPAT_VERSION = "1.5.2"

THINKING_LEVELS = ("off", "minimal", "low", "medium", "high", "xhigh", "max")

_VALUE_FLAGS = {
    "--provider",
    "--model",
    "-m",
    "--thinking",
    "--mode",
    "--session",
    "--fork",
    "--session-dir",
    "--system-prompt",
    "--append-system-prompt",
    "--skill",
    "--tools",
    "-t",
    "--exclude-tools",
    "-xt",
    "--models",
    "--api-key",
    "--extension",
    "-e",
    "--prompt-template",
    "--theme",
    "--export",
    "--name",
    "-n",
    "--session-id",
}
_MULTI_VALUE_FLAGS = {"--append-system-prompt", "--skill", "--extension", "-e", "--exclude-tools", "-xt"}
_BOOL_FLAGS = {
    "--help",
    "-h",
    "--version",
    "-v",
    "--no-session",
    "--continue",
    "-c",
    "--resume",
    "-r",
    "--no-tools",
    "-nt",
    "--no-builtin-tools",
    "-nbt",
    "--no-mcp",
    "--no-extensions",
    "-ne",
    "--no-skills",
    "-ns",
    "--no-prompt-templates",
    "-np",
    "--no-themes",
    "--no-context-files",
    "-nc",
    "--list-models",
    "--verbose",
    "--offline",
    "--print",
    "-p",
}


@dataclass
class PiCliOptions:
    mode: str = ""  # "rpc" | "text" | "json" | ""
    provider: str = ""
    model: str = ""
    thinking: str = ""
    session: str = ""
    fork: str = ""
    session_dir: str = ""
    system_prompt: str = ""
    append_system_prompt: list[str] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    extensions: list[str] = field(default_factory=list)
    tools: str | None = None
    no_tools: bool = False
    no_mcp: bool = False
    no_session: bool = False
    continue_last: bool = False
    resume: bool = False
    list_models: bool = False
    help: bool = False
    version: bool = False
    positionals: list[str] = field(default_factory=list)
    unknown_flags: dict[str, str | bool] = field(default_factory=dict)

    @property
    def prompt_text(self) -> str:
        parts = list(self.positionals)
        env_prefill = os.environ.get("ORCA_PI_PREFILL", "").strip()
        if not parts and env_prefill:
            parts.append(env_prefill)
        return "\n\n".join(p for p in parts if p).strip()


def parse_pi_argv(argv: list[str]) -> PiCliOptions:
    """Parse Pi-style CLI arguments without rejecting unknown extension flags."""
    opts = PiCliOptions()
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--":
            opts.positionals.extend(argv[i + 1:])
            break
        if arg.startswith("--") and "=" in arg:
            key, val = arg.split("=", 1)
            if key in _VALUE_FLAGS:
                _set_option(opts, key, val)
            else:
                opts.unknown_flags[key] = val
            i += 1
            continue
        if arg in _VALUE_FLAGS:
            val = argv[i + 1] if i + 1 < len(argv) and not argv[i + 1].startswith("-") else ""
            if i + 1 < len(argv) and not argv[i + 1].startswith("-"):
                i += 1
            _set_option(opts, arg, val)
            i += 1
            continue
        if arg in _BOOL_FLAGS:
            if arg in ("--help", "-h"):
                opts.help = True
            elif arg in ("--version", "-v"):
                opts.version = True
            elif arg == "--no-session":
                opts.no_session = True
            elif arg in ("--continue", "-c"):
                opts.continue_last = True
            elif arg in ("--resume", "-r"):
                opts.resume = True
            elif arg in ("--no-tools", "-nt", "--no-builtin-tools", "-nbt"):
                opts.no_tools = True
            elif arg == "--no-mcp":
                opts.no_mcp = True
            elif arg == "--list-models":
                # Pi also allows `--list-models <pattern>` (optional value).
                if i + 1 < len(argv) and not argv[i + 1].startswith(("-", "@")):
                    i += 1
                opts.list_models = True
            elif arg in ("--print", "-p"):
                # Kept as print hint via mode; prompts still run non-interactively.
                pass
            i += 1
            continue
        if arg.startswith("--"):
            opts.unknown_flags[arg] = True
            i += 1
            continue
        if arg.startswith("-") and len(arg) > 1:
            opts.unknown_flags[arg] = True
            i += 1
            continue
        if arg.startswith("@"):
            opts.positionals.append(arg)
        else:
            opts.positionals.append(arg)
        i += 1
    return opts


def _set_option(opts: PiCliOptions, key: str, val: str) -> None:
    if key == "--mode":
        opts.mode = val
    elif key in ("--model", "-m"):
        opts.model = val
    elif key == "--provider":
        opts.provider = val
    elif key == "--thinking":
        opts.thinking = val
    elif key in ("--session", "--session-id"):
        opts.session = val
    elif key == "--fork":
        opts.fork = val
    elif key == "--session-dir":
        opts.session_dir = val
    elif key == "--system-prompt":
        opts.system_prompt = val
    elif key == "--append-system-prompt":
        opts.append_system_prompt.append(val)
    elif key == "--skill":
        opts.skills.append(val)
    elif key in ("--extension", "-e"):
        opts.extensions.append(val)
    elif key in ("--tools", "-t"):
        opts.tools = val
    elif key in ("--exclude-tools", "-xt"):
        prev = opts.tools or ""
        opts.tools = ",".join(x for x in [prev, f"!{val}"] if x)


def _expand_env_path(raw: str) -> str:
    raw = raw.strip()
    if raw == "~":
        return str(Path.home())
    if raw.startswith("~/"):
        return str(Path.home()) + raw[1:]
    return os.path.expandvars(raw)


def pi_agent_dir() -> Path:
    env = os.environ.get("PI_CODING_AGENT_DIR", "").strip()
    if env:
        return Path(_expand_env_path(env)).expanduser()
    return Path.home() / ".pi" / "agent"


def pi_sessions_root(opts: PiCliOptions) -> Path:
    """Resolve the root directory for Pi session `.jsonl` files.

    Mirrors Pi's SessionManager + Orca's session scanner:
    - `--session-dir` / `PI_CODING_AGENT_SESSION_DIR` override the base directory
    - otherwise `<pi_agent_dir>/sessions`.
    """
    raw = opts.session_dir.strip() or os.environ.get("PI_CODING_AGENT_SESSION_DIR", "").strip()
    if raw:
        base = Path(_expand_env_path(raw)).expanduser()
        return base
    return pi_agent_dir() / "sessions"


def encode_cwd(cwd: str) -> str:
    """Pi's exact cwd → directory-name encoding (`getDefaultSessionDir`)."""
    stripped = cwd.lstrip("/\\")
    safe = stripped.replace("/", "-").replace("\\", "-").replace(":", "-")
    return f"--{safe}--"


def new_session_file_path(cwd: str, root: Path, session_id: str, opts: PiCliOptions, now_iso: str) -> Path:
    explicit_dir = opts.session_dir.strip() or os.environ.get("PI_CODING_AGENT_SESSION_DIR", "").strip()
    folder = root if explicit_dir else root / encode_cwd(cwd)
    file_ts = now_iso.replace(":", "-").replace(".", "-")
    return folder / f"{file_ts}_{session_id}.jsonl"


def resolve_model_spec(raw_model: str, raw_provider: str = "") -> tuple[str | None, tuple[str, str] | None]:
    """Map `--model provider/id` to Ethan's model argument and a Pi model identity.

    Returns ``(ethan_model_arg, pi_model_ref)``:
    - If `raw_model` is registered in Ethan config (or `provider/model` with a
      known provider), use it directly and report the matching Pi identity.
    - If `provider/model` names an unknown Pi provider (e.g. `anthropic/claude-...`),
      still try Ethan by bare model id when registered, or pass `model` through
      and let Ethan's `create_provider` fallback handle it. Never crash on mapping.
    - If unknown and unresolvable, return ``(None, pi_model_ref_or_default)`` so the
      caller falls back to Ethan's default model rather than raising.
    """
    from ethan.core.config import get_config

    cfg = get_config()
    raw_model = (raw_model or "").strip()
    raw_provider = (raw_provider or "").strip()

    default_model = cfg.defaults.model
    def_provider, def_id = _split_default_identity(cfg, default_model)

    if raw_provider and not raw_model:
        raw_model = f"{raw_provider}/{def_id}" if raw_provider != def_provider else default_model

    if not raw_model or raw_model == "default":
        return default_model, (def_provider, def_id)

    # Strip optional :thinking suffix that Pi allows (e.g. model:high).
    model_clean = raw_model.split(":", 1)[0] if ":" in raw_model else raw_model
    full = f"{raw_provider}/{model_clean}" if raw_provider and "/" not in model_clean else model_clean

    entry = cfg.get_model(full) or cfg.get_model(model_clean)
    if entry is not None:
        return entry.id, (entry.provider, entry.id)

    # For provider/model not in registry: if provider exists in ethan providers, pass through.
    if "/" in full:
        prov, mid = full.split("/", 1)
        if prov in cfg.providers:
            return full, (prov, mid)
        # Unknown Pi provider — fallback to default Ethan model so a model choice
        # like `anthropic/claude-3` never crashes `create_provider`.
        return default_model, (def_provider, def_id)

    # Bare model id unknown in config: try openai_compat / default provider.
    if model_clean in cfg.providers:
        return default_model, (def_provider, def_id)
    return default_model, (def_provider, def_id)


def _split_default_identity(cfg, default_model: str) -> tuple[str, str]:
    """Return a ``(provider, id)`` pair for Pi's `nx(provider, id)` rule.

    Pi's `nx` throws when `provider` contains `/` or is empty. Ethan's default model
    is often `example-provider/example-model` (provider=example-provider, model id=deepseek-v4.1-flash).
    """
    entry = cfg.get_model(default_model)
    if entry is not None and "/" not in entry.provider:
        return entry.provider, entry.id
    if "/" in default_model:
        prov, mid = default_model.split("/", 1)
        return prov or "openai", mid or default_model
    prov_name = "anthropic" if default_model.startswith("claude") else (next(iter(cfg.providers.keys()), "") or "openai")
    return prov_name, default_model
