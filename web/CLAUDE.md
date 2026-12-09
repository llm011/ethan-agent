@AGENTS.md

## General Rules
- **ALWAYS run the code and verify it passes after modifying it.** Never stop after just modifying code without running a local test to catch IndentationError, SyntaxError, or logic errors. Use the repository-root `pnpm build:web` or relevant local tests to verify. A backend restart does not rebuild Web assets; do not claim client deployment from source tests alone.
