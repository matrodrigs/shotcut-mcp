# Contributing

Start with the [architecture overview](docs/architecture.md) for the repository layout and module responsibilities, and consult the [behavioral specification](docs/spec.md) for compatibility boundaries and verified behavior.

Follow [AGENTS.md](AGENTS.md) for engineering practices, safety invariants, and criteria for running real integration. Runtime code supports Python 3.10+ and uses only the standard library.

## Development checks

```bash
python -m pip install -r requirements-dev.txt
git config core.hooksPath .githooks
python -B scripts/check_ci.py all
```

Use the interpreter verified by the [installation check](docs/installation.md#check-a-source-checkout). On Windows, substitute `py -3` or its reported executable path if `python` is a Store alias.

The shared runner checks types, formatting, dead code, tests and release contracts. On Windows it uses a temporary drive alias to exercise canonical paths. The versioned pre-push hook runs the same checks with an interpreter that must have the development dependencies installed. Use `python -B scripts/check_ci.py quality` or `python -B scripts/check_ci.py test` for a focused run.

Git checks out Python files and hooks with LF on every platform. Ruff formats Python at 88 columns with LF. After updating an existing checkout, use `git ls-files --eol -- '*.py' '.githooks/*'` to identify stale CRLF copies, even if Git reports a clean tree. Save only the affected files with LF and review the diff. Leave media, XML and compatibility fixtures untouched.

## Domain checks

Group tests under the matching subpackage of `tests/` and keep cross-domain checks at its root. Use importable `test_*.py` names and include `__init__.py` in each test package. For one domain run `python -B -m unittest discover -s tests/editing -t . -v` from the repository root.

Exercise public interfaces and observable outcomes. Use synthetic data and temporary destinations. Keep ordinary tests independent of installed media tools. Static website checks cover local assets and anchor targets. Verify layout visually.

| Area | What to verify |
| --- | --- |
| Timeline, subtitles and inspection | Plan, save, reopen and inspect a temporary project |
| Track layout and transitions | Reorder tracks, reopen and check routing and clip ranges |
| Producers, filters and markers | Verify shared clips, filter order, marker boundaries and unknown XML after reopening |
| Project writes and recovery | Exercise revision conflicts, backup ownership and unchanged targets on failure |
| Media, previews and subprocesses | Check decoded frames, audio and cancellation in real integration |
| Rendering and delivery | Check completed, interrupted and replaced outputs through `render_status` |
| Protocol and tools | Negotiate `tools/list`, request focused capabilities and exercise `tools/call` |

For workflow changes, review the Actions run for the exact commit. Compare its platform and runtime jobs with the [coverage table](docs/installation.md#requirements). Check that the shared runner still covers the hook, CI and release, and that `CI gate` requires successful test, quality and integration jobs. When changing publication, verify the downloaded artifact before recording its metadata and keep that step independent of Registry publication.

## Real integration

Follow the [integration criteria](AGENTS.md#before-finishing) for local changes. CI requires the Windows integration suite. Run it with temporary inputs and outputs from the repository root.

```powershell
$env:SHOTCUT_MCP_INTEGRATION = "1"
try { py -3 -B -m unittest discover -s tests -t . -p "test_*integration.py" -v }
finally { Remove-Item Env:SHOTCUT_MCP_INTEGRATION }
```

On macOS or Linux use `SHOTCUT_MCP_INTEGRATION=1 python -B -m unittest discover -s tests -t . -p 'test_*integration.py' -v`.

## Changing a tool

1. Identify a distinct user task. Keep the normal saved-project and creation routes early in `initialize.instructions`. Describe the intended result in the user's language, distinguish proposed choices from inspected footage, and leave ordinary creative decisions within the brief to the model.
2. Update the handler and input schema in `tools.py`, operation examples and field constraints in `contracts/edit_contracts.py`, and output alternatives in `contracts/result_schemas.py`. Describe every public parameter, including nested fields, units, defaults, selector provenance, revisions, output paths and authorization. Keep operation names and selectors aligned with `editing/project_document.py`.
3. Check examples against the published schema and exercise accepted and rejected calls through MCP. Test the four negotiated revisions, pagination, actionable errors and recovery. Show a bounded managed preview for visual requests. Never inline arbitrary caller-selected paths.
4. Align capability guidance, [README](README.md), [reference](docs/reference.md#mcp-tools), [specification](docs/spec.md), plugin prompts and [changelog](CHANGELOG.md). Keep the full workflow in server guidance and limit the Codex starter prompts to three single lines of up to 128 characters each.
5. Run `python -B scripts/check_release.py --sync-tool-contracts` to update the manifest and website tool counts. Inspect the generated diff and run the shared checks. Refresh the [installation guide](docs/installation.md) for setup changes and [SECURITY.md](SECURITY.md) for changes to trust boundaries.

## Runtime compatibility

`shotcut_mcp/__init__.py` owns both the project serialization baseline and the separate `TESTED_RUNTIME_STACKS` pairs. Add a pair only with its verified archive SHA-256 in `scripts/compatibility_matrix.py` and successful real integration in the same change. The [Windows workflow](.github/workflows/shotcut-integration.yml) derives its matrix from that list. Unknown pairs receive a warning. Report concrete runtime failures separately and check RNNoise independently as a link and a filter.

## Pull requests

Explain the user-visible symptom, the invariant or workflow affected, the fix and how it was verified. Include relevant runtime versions and any untested platforms. Use focused Conventional Commits such as `fix(render): verify media before promotion`. Never include user projects or private paths in fixtures.

## Performance measurements

For in-memory editing, run `python -B scripts/benchmark_performance.py --edits-only --clips 1000 --samples 3`. This mode requires only Python. Repeat with `--clips 100` and `--clips 5000` to compare timeline sizes. Each sample loads a fresh project, times only the edits and then checks the duration and clip count.

The append benchmark adds 400 color clips to an empty track. The remaining batches work backwards through 50 clips of 30 frames each. The item edits trim one frame with ripple, split at frame 15 or remove the entire clip with ripple. The range edits start 10 frames into each clip and either insert a five-frame gap or remove five frames with ripple. Compare `remove_range_50` on the last 50 clips with `remove_range_spread_50` on clips spaced across the track.

For public MCP calls, run `python -B scripts/benchmark_performance.py --clips 1000 --samples 3 --4k` with Shotcut installed. This mode repeats a one-second H.264 source without effects and excludes client transport and AI latency. Omit `--4k` for 1080p. Use `--diff-lines` to control a separate large-diff measurement that includes peak Python allocations.

Both modes use temporary projects and print JSON to stdout. Compare first-call and repeated-call timings on the same machine and runtime. Keep timing thresholds out of the ordinary suite. Regression tests check renderer launches, cache invalidation, exact frames, diff output and file preservation.

## Releasing

Both client adapters must launch `scripts/shotcut_mcp_server.py`. Preserve the MCPB `python3` default and Windows `python` override. The Codex build suffix is only a local cache invalidator. Pin release tooling by version and checksum. Package allowlisted text in POSIX path order with LF endings, fixed metadata and uncompressed ZIP entries for identical bytes across checkouts. Verify the MCPB before publishing the draft.

1. Update `shotcut_mcp.__version__`, `manifest.json`, `.claude-plugin/plugin.json`, and the base version before `+` in `.codex-plugin/plugin.json` to the same `X.Y.Z` version; keep the Claude marketplace entry aligned. `server.json` continues to describe the latest published artifact.
2. Close the matching `CHANGELOG.md` section with its release date and commit the changes to `main`.
3. Wait for the complete `CI` workflow on that exact `main` commit to succeed.
4. Create and push an annotated `vX.Y.Z` tag that points to that commit:

   ```bash
   git tag -a vX.Y.Z -m "Shotcut MCP X.Y.Z"
   git push origin vX.Y.Z
   ```

The tag workflow first requires a successful `main` push CI run for the exact tagged commit. It then repeats the full static and unit checks, builds a deterministic MCPB from a strict runtime allowlist, uploads it with its SHA-256 checksum to a draft release, downloads and verifies the remote artifact, and publishes the release. It directly invokes the reusable Registry workflow because GitHub does not emit recursive workflow runs for releases created with the repository token. In parallel with Registry publication, it records the published URL and checksum in `server.json` and the matching Claude Desktop download link in `docs/index.html` on `main`. It then requests a GitHub Pages rebuild.

The same workflow can be dispatched manually for an existing, unpublished `vX.Y.Z` tag. It never creates a release from an untagged commit and refuses tags whose commit is not contained in `main` or lacks a successful CI run for that SHA.
