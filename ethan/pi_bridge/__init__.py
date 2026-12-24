"""Pi protocol compatibility bridge (`ethan-pi`).

Exposes Ethan through Pi's CLI / `.jsonl` session / `--mode rpc` interfaces so
Pi-compatible clients (e.g. Orca via its `pi` command override) can drive Ethan
without changes. Does not affect the regular `ethan` CLI.
"""
