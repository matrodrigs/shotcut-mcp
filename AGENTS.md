# Working on Shotcut MCP

These instructions apply throughout the repository unless a nearer `AGENTS.md` adds or overrides guidance for its directory. Shotcut MCP is a local Python 3.10+ stdio server for saved Shotcut projects. Use only the standard library at runtime. Preserving the user's project and outputs takes priority.

## Start here

- Reproduce the symptom, identify its cause and effect, then make the smallest cohesive fix. Add a regression test through the public interface before or alongside the change.
- Before changing imports or ownership, read the [dependency graph and ownership table](docs/architecture.md). Preserve public imports from `project.py` and `platform.py`. Keep dependencies acyclic, type new interfaces and avoid pass-through wrappers.
- For client behavior and preservation rules, use the [specification](docs/spec.md). For administrator policy and trust boundaries, use [SECURITY.md](SECURITY.md). Read the relevant sections before editing the corresponding code.

| When changing | Start in `shotcut_mcp/` | Verify through |
| --- | --- | --- |
| Timeline, SRT or read projections | `editing/project_document.py`, `editing/playlist.py`, `editing/subtitles.py`, `editing/project_snapshot.py` | Plan, save, reopen and inspect a temporary project |
| Track layout and transitions | `editing/track_layout.py`, `editing/transitions.py` | Reorder tracks, reopen and verify routing and clip ranges |
| Media sources, filters and markers | `editing/producers.py`, `editing/filters.py`, `editing/markers.py` | Verify shared clips, filter order, marker boundaries and unknown XML after reopening |
| Project writes and recovery | `project.py`, `infrastructure/storage.py`, `infrastructure/path_policy.py` | Revision conflicts, backup ownership and unchanged targets on failure |
| Media, previews or external programs | `media/analysis.py`, `platform.py`, `infrastructure/processes.py` | Real decoded frames, audio and cancellation |
| Rendering and delivery | `rendering/render.py`, `rendering/render_jobs.py`, `rendering/render_worker.py` | Completed, interrupted and replaced outputs through `render_status` |
| Client protocol and tools | `server.py`, `protocol.py`, `tools.py`, `contracts/edit_contracts.py`, `contracts/result_schemas.py` | Negotiated `tools/list`, focused capabilities and `tools/call` |

Place domain tests in the matching subpackage of `tests/`. Keep cross-domain tests at its root. Use `python -B -m unittest discover -s tests/editing -t . -v` for a focused editing check.

## Preserve user data

- Validate the complete candidate with MLT before replacement. Under lock, recheck the revision after validation and again after backup. Use sibling staging, `fsync` where supported and atomic promotion. Preserve earlier targets on failure. Isolate backups by canonical project identity and accept only store-owned names.
- Preserve unknown XML. Reject duplicate IDs and ambiguous roots. Clone shared producers before clip-local changes. Reject media replacement next to transitions and retain the entry range. Marker ends are exclusive. Reject empty ranges and subtract one for MLT consumer `out`.
- Authorize every data path through `infrastructure/path_policy.py` and enforce network policy on project resources. Executable discovery is separate. Keep consumers single-file safe unless the administrator opts in. Launch argument lists without a shell through `infrastructure/processes.py` and terminate process groups on timeout or cancellation.
- Keep MCP stdout newline-delimited UTF-8 JSON-RPC. Use stderr for diagnostics. Never reply to notifications. Preserve version gates, token-scoped increasing progress and bounded inputs, work, caches, logs, diffs and responses. Follow [protocol rules](docs/spec.md#protocol-and-tool-contracts).

## Public changes

- Keep handlers thin. Validate declared schemas before execution. Preserve tool names, existing requests, result shapes and documented imports. Prefer improving a focused tool to adding an alias.
- Follow the [client contract checklist](CONTRIBUTING.md#changing-a-tool). Update the owning guide for user-visible changes. Keep each paragraph or list item on one logical line.
- Reserve [CHANGELOG.md](CHANGELOG.md) for user-visible changes to Shotcut MCP itself. Exclude website changes, including layout, demos and sample media. If a change affects both, document only the Shotcut MCP changes in the changelog.
- New projects serialize for Shotcut 26.8.1 and MLT 7.41.0 (7.41.x family). For runtime pairs, adapters, tags or artifacts, follow [compatibility](CONTRIBUTING.md#runtime-compatibility) and [release checks](CONTRIBUTING.md#releasing). Keep `server.json` tied to the latest published artifact.

## Before finishing

Run commands from the repository root using a verified interpreter. On Windows, `py -3` works when `python` is a Store alias. See [development setup](CONTRIBUTING.md#development-checks).

```bash
python -B scripts/check_ci.py all
```

For changes to generation, MLT validation, preview, rendering, media analysis, executable discovery, supervision or compatibility, also run the real suite with temporary inputs and outputs. Keep the ordinary suite independent of installed media tools.

```powershell
$env:SHOTCUT_MCP_INTEGRATION = "1"
try { py -3 -B -m unittest discover -s tests -t . -p "test_*integration.py" -v }
finally { Remove-Item Env:SHOTCUT_MCP_INTEGRATION }
```

Review the diff, run `git diff --check` and report tests run, skipped checks and remaining risk. Never weaken validation, revision guards, backups, path policy or output protection to make a test pass. Keep commits focused and exclude caches, machine settings, local paths, backup files, output media and secrets.
