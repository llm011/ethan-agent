"""Console script entry point for `ethan-pi`.

Isolates Pi-specific flags (`--mode rpc`, `--session`, `--thinking`, positional prompt)
from Ethan's Typer CLI so `ethan` keeps its exact original argument behavior.

In `--version`, prints a Pi-compatible version (>= 1.0.4 / >= 0.84.0) because Orca
probes `<command> --version` and refuses Pi structured chats below 0.84.0.
"""
from __future__ import annotations

import os
import sys


def main(argv: list[str] | None = None) -> int:
    # Ensure third-party / ethan logging and warnings never pollute stdout.
    os.environ.setdefault("PYTHONWARNINGS", "ignore")
    args = list(sys.argv[1:] if argv is None else argv)

    from ethan.pi_bridge.cli_args import COMPAT_VERSION, parse_pi_argv

    opts = parse_pi_argv(args)
    if opts.version:
        print(f"{COMPAT_VERSION}")
        return 0

    from ethan.pi_bridge.tui import run_cli

    return run_cli(opts)


def run_console() -> None:
    """Console-script wrapper: hard-exit after flush so leftover non-daemon
    background threads from ethan tooling (thread pools / aiosqlite) never
    keep a finished CLI or RPC process alive (mirrors Pi's `process.exit`)."""
    code = main()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


if __name__ == "__main__":
    run_console()
