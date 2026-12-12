# Migrating from Shotcut MCP 1.x to 2.x

**If you use Shotcut MCP through an AI assistant, update Shotcut MCP and restart the app you chat with.** You can keep using your saved projects, backups and usual prompts.

Already on 2.0? Updating to 2.1 requires no changes to valid tool requests or project files. Reconnect and refresh the tool catalog, starting without a cursor.

If you write scripts or maintain a client that calls tools directly, also review the [integration changes](#custom-integrations-and-scripts).

## Using Codex, Claude or another AI assistant

1. Save any pending edits in Shotcut.
2. Update the copy of Shotcut MCP your assistant uses. Choose the method you used to [install it](installation.md#choose-your-client).
3. Restart your AI app or reconnect it to Shotcut MCP so it loads the updated tools.

| How you installed Shotcut MCP | How to update |
| --- | --- |
| [MCPB extension](installation.md#claude-desktop-and-mcpb) | Install the new `.mcpb` package through the same extension settings. |
| [Claude Code marketplace](installation.md#claude-code) | Update the Shotcut MCP plugin in the marketplace and reload your plugins. |
| [Source checkout](installation.md#source-checkout), including manual Codex registration | Run `git pull --ff-only` in the repository folder your assistant uses. |

Your existing `.mlt` files and backups need no conversion. Version 2 adds no runtime dependencies. If the Python and server paths stay the same, keep your existing client configuration.

To check the connection, ask your assistant to run a read-only check.

> Check that Shotcut MCP can find Shotcut and its media tools. Tell me if anything needs attention. Leave my projects unchanged.

**That's all you need to do if you edit through chat.** Your assistant handles the tool requests described below.

## Custom integrations and scripts

Version 2 keeps all 30 tool names from 1.8 and supports the same four MCP protocol revisions. It now rejects conflicting arguments and fields that older versions silently ignored. These checks run before the server edits a project.

### Refresh tool definitions

1. After reconnecting, confirm that `initialize` reports the version you installed in `serverInfo.version`. The [client check](installation.md#verify-the-installation) also shows this value as `server_version` starting with 2.1.
2. Refresh cached tool definitions. Start `tools/list` without a cursor and follow each `nextCursor` until absent. Cursors from an earlier server version are invalid.
3. Query `shotcut_capabilities` with a single `operation` to get its schema and example. Clients with local schema validation should support `not`, `anyOf` and `oneOf`. Keep sending one batch to `plan_project_edit` or `edit_project`.
4. Inspect a copy of the saved project with `inspect_project` using `path`. For `plan_project_edit` and `edit_project`, use `project_path` and pass the inspected `revision` as `expected_revision`. Review timing and preview the proposed edit before saving. The plan's `prospective_revision` describes an unsaved candidate.

### Fix requests that relied on ignored fields

| Request | What to send in 2.0 |
| --- | --- |
| `create_project.clips` and `add_clip` | Pick one unit for each endpoint. `in_frame` and `out_seconds` can coexist. `out_frame` is inclusive and `out_seconds` is exclusive. Use at least 0.001 seconds for `out_seconds` and 0.04 seconds for still duration. |
| `add_filter` | Project filters take no selector. Track filters take `track`. Clip filters take either `item_ref` or both `track` and `item_index`. Use `shotcut_filter` or `properties["shotcut:filter"]` once. |
| `add_generator` | Text requires a nonempty `text` and accepts `properties`. Only text and color take `color`. Only tone takes `frequency` and `level`. Keep the displayed value in `text` and omit `properties.argument`. |
| `update_track`, `update_filter`, `update_marker` | Include a change alongside the identifier. An empty `properties` object alone makes no change. Use either `enabled` or `properties.disable`. |
| MLT properties and subtitle styles | Use strings, numbers or booleans. Write animations as MLT strings. Only `update_filter` accepts `null` to remove a property. Omit service and identity fields set by the creation operation. |
| Ranges and trims | Select `"all"` or a nonempty list of tracks. Shifting annotations requires ripple. Use `edge` with `delta` for a ripple trim across all unlocked tracks. |
| `set_subtitle_track` | Choose exactly one of `items`, `updates` or `srt_path`. Omit `style` when disabling `burn_in`. |
| Profile and color | For `set_profile`, pass `preserve_frame_numbers=true` and at least one profile field. Use colorspace 601 or 709 for SDR and 2020 with a supported 10-bit mode for HLG or PQ. |
| `render_contact_sheet` | Send `frames` alone for exact positions, or use `sampling`, `sample_count`, `in_frame` and `out_frame` for automatic selection. |

For example, a request that specifies both `in_frame` and `in_seconds` for the same clip must drop one. This valid operation starts at frame 12 and stops before the two-second mark.

```json
{"op":"add_clip","track":"V1","path":"scene.mp4","in_frame":12,"out_seconds":2}
```

When upgrading from a version before 1.8, keep the initial tracks and clips in `create_project` within 500 combined. Add more with `edit_project` in batches of at most 500 operations. Pass the revision returned by each successful write to the next batch.

### Optional smaller responses

Full results remain the default. Opt in to `detail="summary"` when you need a receipt or progress report. This example shows the `params` of a `tools/call` request for a new project.

```json
{"name":"create_project","arguments":{"project_path":"interview.mlt","detail":"summary"}}
```

To read that project back, use the following call. For subsequent pages include the first page's `revision` as `expected_revision` and pass `pagination.next_offset` as `offset`.

```json
{"name":"inspect_project","arguments":{"path":"interview.mlt","detail":"summary"}}
```

- `create_project` and `edit_project` omit `project` and return the saved revision, backup information, validation and operation results. Edits also return `item_bindings`. Pass that revision as `expected_revision` to `inspect_project` to fetch the parts you need.
- A budget-limited write receipt with `result_truncated=true` also confirms a successful commit. Never replay the write to retrieve missing details. A shortened plan or validation remains read-only.
- `render_status` returns progress, ETA, recovery guidance and verified artifacts with `log_tail=null` in summary mode. Request full detail for diagnostics. Older jobs may lack paths or frame ranges. Only share both artifacts when `delivery_complete=true`.

### Handle errors

Read `structuredContent` on protocol revisions 2025-06-18 and 2025-11-25. On earlier revisions, parse the first text block as JSON. Whitespace and human-readable summaries can change.

For a JSON-RPC error, read `error.code` and `error.data`. For a tool failure, check `result.isError` and read the tool payload. Both expose `error_code`, `recoverable`, `recommended_action`, `recommended_tool` and `details` when space permits. Follow the indicated action. On a revision conflict, inspect again and reconsider the edit. Never retry automatically with `force`.

Use short request IDs and smaller batches if a response cannot fit. A minimal size error may omit recovery data. Unexpected internal errors identify the exception type without exposing its raw message.
