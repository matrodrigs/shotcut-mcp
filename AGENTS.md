# Working on Shotcut MCP

Shotcut MCP is a local Python 3.10+ stdio server for saved projects. Use only the standard library at runtime. Protect the user's projects and outputs first.

## Start here

- Reproduce the symptom, explain its cause and effect, and add a regression test through the public interface before or alongside the smallest cohesive fix.
- For imports and ownership, read the [dependency graph and ownership table](docs/architecture.md#runtime-imports). Keep imports acyclic, preserve the public interfaces of `project.py` and `platform.py`, type new interfaces and avoid pass-through wrappers.
- For behavior and preservation, read the relevant [specification](docs/spec.md) and [security policy](SECURITY.md). Choose [domain checks](CONTRIBUTING.md#domain-checks) that exercise the affected workflow.
- For tools, follow the [client contract checklist](CONTRIBUTING.md#changing-a-tool). Validate schemas before dispatch, keep handlers thin and preserve names, requests and result shapes. Prefer improving an existing tool to adding an alias.
- For releases and adapters, follow [runtime compatibility](CONTRIBUTING.md#runtime-compatibility) and [releasing](CONTRIBUTING.md#releasing). New projects serialize for Shotcut 26.8.1 and MLT 7.41.0 (7.41.x family). Keep `server.json` tied to the latest published artifact.

## Preserve user data

- Use a sibling staging file, `fsync` where supported and atomic promotion. Validate the complete candidate with MLT. Under lock, recheck the revision after validation and again after backup. Isolate backups by canonical project identity and accept only store-owned names.
- Require explicit overwrite authorization, recheck destinations before publication and preserve prior files on failure. Keep previews separate from export approval. Verify both render artifacts before offering delivery.
- Preserve unknown XML. Reject duplicate IDs, ambiguous roots and media replacement next to transitions. Clone shared producers for clip-local changes and retain entry ranges on replacement. Marker ends are exclusive. Reject empty ranges and subtract one for MLT consumer `out`.
- Authorize all data paths through `infrastructure/path_policy.py`, including network policy for project resources. Keep executable discovery separate and consumers single-file safe unless an administrator opts in. Use argument lists without a shell through `infrastructure/processes.py` and terminate process groups on timeout or cancellation.
- Follow the [protocol contracts](docs/spec.md#protocol-and-tool-contracts). Keep stdout for newline-delimited UTF-8 JSON-RPC and diagnostics on stderr. Never reply to notifications. Preserve version gates, increasing token-scoped progress, bounded work and responses, and successful receipts for committed edits.

## Before finishing

- From the repository root, run `python -B scripts/check_ci.py all` with a [verified interpreter](CONTRIBUTING.md#development-checks). On Windows, use `py -3` if needed.
- Also run [real integration](CONTRIBUTING.md#real-integration) with temporary inputs and outputs for generation, MLT validation, previews, rendering, media analysis, executable discovery, supervision or compatibility changes.
- Update the relevant guide for user-visible changes. Keep [changelog](CHANGELOG.md) entries about Shotcut MCP only, excluding website changes. Use one logical line per paragraph or list item.
- Review the diff, run `git diff --check` and report checks run, skips and remaining risks. Never weaken data protections to pass tests. Keep commits focused and exclude caches, machine settings, local paths, backups, output media and secrets.
