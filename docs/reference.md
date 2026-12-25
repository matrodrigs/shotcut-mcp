# Technical reference

[Shotcut MCP](../README.md) · [Installation](installation.md) · [Workflow and examples](workflows.md)

Detailed capabilities, MCP tools, export presets, and runtime policy for client authors, integrators, and users who need more control.

[Features](#features) · [Tools](#mcp-tools) · [Rendering](#rendering) · [Configuration](#configuration) · [Safety](#transactional-safety) · [Limitations](#limitations)

## Features

| Area | Capabilities |
| --- | --- |
| Tracks | Add, remove, rename, reorder, lock, hide, mute, and configure composition for video and audio tracks |
| Timeline | Add, duplicate, replace, split, and move media or generators using revision-scoped item references and transaction-local aliases; insert gaps, overwrite, remove ranges, trim, roll, slip, slide, and apply constant or variable speed |
| Transitions | Shotcut-compatible nested crossfades with selectable MLT video services and optional audio mixing |
| Effects | Animate clip pan, zoom, rotation, opacity, and volume with structured creative values; add, update, reorder, and remove native MLT filters on a clip, track, or project when lower-level control is needed |
| Generators | Color, dynamic text, tone, and noise |
| Project data | Profiles, semantic SDR/HLG/PQ workflows, notes, editable markers, subtitles, assisted hash-based relinking, and unknown XML preservation |
| Sources and review | Bounded media discovery, compatibility doctor, source-quality and color analysis, scoped inspection, read-only edit plans/diffs, MLT validation, preview batches, contact sheets, and short audiovisual previews |
| Export | Atomic chapter files and restart-resilient full/range/marker renders with ETA/history, safe presets, and hardware-encoder smoke detection |
| Recovery | Per-project isolated backups, revision conflict detection, backup listing, and validated restore |

## MCP tools

| Tool | Purpose |
| --- | --- |
| `shotcut_status` | Discover Shotcut, Melt, FFmpeg, and FFprobe and report versions |
| `shotcut_doctor` | Verify the Shotcut/MLT stack, RNNoise, FFmpeg analyzer availability, and path policy |
| `shotcut_capabilities` | Return the complete edit catalog and context, or one focused operation schema and example |
| `discover_media` | Find media files in a folder with revision-aware pagination and optional compact metadata |
| `probe_media` | Inspect streams, codecs, dimensions, frame rate, audio, and duration |
| `analyze_media_quality` | Measure silence, black frames, freezes, interlacing, and EBU R128 loudness |
| `inspect_project` | Inspect saved project state with revision-scoped item references and bounded track, interval, and page selection |
| `diagnose_color_workflow` | Report normalized media color facts and supported HDR workflow constraints |
| `diagnose_missing_media` | Search bounded roots by Shotcut hash/basename and optionally render a visual candidate sheet |
| `plan_silence_cuts` | Find pauses in a mix or isolated track and preview the proposed cuts |
| `plan_project_edit` | Compare track timing and preview an edit before saving, with an optional snapshot and XML diff |
| `create_project` | Create a Shotcut-compatible multitrack MLT project |
| `edit_project` | Apply up to 500 timeline operations using stable item references and aliases in one validated transaction, then summarize and visually review relevant changes |
| `list_mlt_services` | List locally available MLT filters, transitions, producers, consumers, or links |
| `describe_mlt_service` | Return metadata for one installed MLT service |
| `validate_project` | Check first-frame playback, dependencies and optional export settings |
| `render_preview` | Render a selected frame to PNG, with optional managed output |
| `render_preview_batch` | Render up to 64 exact frames with bounded per-output outcomes |
| `render_source_contact_sheet` | Compare images and video samples before creating a project |
| `render_contact_sheet` | Sample the timeline evenly, around cuts or markers, or at exact frames |
| `render_review_clip` | Render a managed preview of up to 30 seconds with motion and audio for reviewing pacing and transitions |
| `detect_hardware_encoders` | Distinguish built, advertised, and smoke-tested FFmpeg hardware encoders |
| `open_in_shotcut` | Open a project or media path in the Shotcut GUI |
| `start_render` | After explicit export intent or approval, snapshot one revision and start a durable full-project, range, or marker render |
| `export_marker_chapters` | Atomically export point markers as Shotcut chapter text |
| `render_status` | Monitor meaningful progress to a terminal state and return media plus exact editable-project artifacts on completion |
| `list_render_jobs` | Return bounded newest-first render history with cursor pagination |
| `cancel_render` | Cancel a supervised render, including after an MCP server restart |
| `list_project_backups` | List retained project backups and revisions |
| `restore_project_backup` | Validate and atomically restore a selected backup |

Clients receive full JSON schemas, operation examples, revision requirements, stable item-reference guidance, and animation contracts at runtime. Integrators can consult the [behavioral specification](spec.md); the published tool schemas remain the source of truth for request parameters.

For `tools/list`, follow `nextCursor` as the next request's `cursor` until absent. If a single tool cannot fit the configured message limit, the error includes `minimum_bytes`. For an edit, pass its name as `operation` to `shotcut_capabilities` to get one example and all accepted fields.

See [migrating to 2.0](migration-v2.md) for combinations that now fail validation. Check `error.data` for JSON-RPC failures. For `result.isError=true`, read `structuredContent` or parse the first text block as JSON on older clients. Use `error_code` and `recommended_action` to choose a recovery step.

## Project inspection

`inspect_project` returns a bounded view of saved state. Use `track` to select a track by name or ID and `in_frame`/`out_frame` to select items overlapping a zero-based inclusive timeline interval. `offset` and `limit` select pages, with a default limit of 100 and a maximum of 500. Pass the inspected `expected_revision` on later pages to reject a changed project instead of combining revisions.

`pagination` reports `detail`, `offset`, `limit`, collection `totals`, `next_offset`, and the active `track_id`, `in_frame`, and `out_frame` filters. Follow `next_offset` until it is null. The shared offset applies independently to the flat list of matching timeline items, track metadata, and each top-level collection. Track metadata also accompanies every returned item, so a response can contain up to twice `limit` tracks. An empty track item list on one page does not mean that the track is empty. Track and frame filters apply to tracks/items; other collections, including markers, filters, and resources, remain project-wide.

The default `detail: "full"` keeps nested filter lists and their properties with each returned track or item. `detail: "summary"` preserves identifiers and timing while clearing notes, captions, property bags, and subtitle text. Use summary mode or a smaller page when a detailed inspection exceeds the message budget.

Successful `create_project` and `edit_project` calls include the updated project by default. Pass `detail="summary"` to skip building the snapshot and keep the saved revision, validation, backup information and operation results. Edits also keep `item_bindings`. Restores return revision, backup and validation details.

If a successful response would exceed the MCP message budget, the server returns a compact receipt with the tool's success flag (`created`, `edited`, or `restored`) set to true, the saved `revision`, `result_truncated: true`, and `recommended_tool: "inspect_project"`. Paths, backup details, and operation results are included only when they fit. Reinspect the relevant scope to obtain item references for the new revision; do not repeat the committed mutation because its snapshot was omitted.

For large projects, request `detail: "summary"` on `plan_project_edit` or `validate_project` to skip the full snapshot and XML diff. Look at `changes` for duration, gaps and entry positions by track. `affected_track_count` includes tracks beyond the first 50 rows. A full response that exceeds the message budget can return a summary marked `result_truncated: true`. These two calls never save changes.

## Media discovery

`discover_media` lists known video, audio, and image extensions in `folder_path`. It searches the immediate folder by default; set `recursive: true` for subfolders. Pages default to 50 files and accept up to 200. Reuse the returned `next_cursor` with the same search arguments; a changed listing requires restarting pagination. Extension-based kinds are a discovery hint, not proof that a file can be decoded.

Set `include_metadata: true` to probe the current page for compact duration, dimensions, frame rate, and audio facts. A failed or timed-out probe remains a per-file `probe_error` so other candidates stay usable. Traversal applies path policy, skips directory symlinks and junctions, and is bounded by 20,000 entries and 16 levels. Traversal and metadata probing share a 30-second budget. Narrow the folder when a scan limit is reached; use `probe_media` when you need complete stream details for a selected file.

The video fields `width` and `height` are coded dimensions. Choose a new profile using `display_width` and `display_height`, which account for pixel aspect ratio and quarter-turn rotation. An unsupported rotation leaves display dimensions unknown. Both discovery metadata and full probes include `rotation_degrees`.

Use `render_source_contact_sheet` before creating a project. Supply up to 64 frames across `requests`. Each request names a local `path` and optionally either `time_seconds` (default 0) or `samples` (1–12). Match `cells` to the original request by `request_index` and check `skipped` before drawing conclusions. The image lives in managed preview storage near the first suitable source. Normal discovery skips generated previews. If you select their folder directly, copy any desired preview to a permanent source path before editing with it.

## Captions

For `set_subtitle_track`, supply the track `name` and one source. `items` replaces all captions. `srt_path` imports numbered UTF-8 SRT cues from an authorized file up to 2 MiB. `updates` changes up to 500 individual cues by zero-based position in the current SRT. Inspect the full feed before correcting a cue. Each index can appear only once in an update. Times are inclusive `start_ms` and exclusive `end_ms`. Overlapping cues are rejected. A new track defaults to `por` and hidden captions. Omit `language`, `burn_in` or `style` on an existing track to retain those settings.

## Visual and audio review

Pass `review: {"frame": 12}` to `plan_project_edit` to see the saved frame on the left and proposed frame on the right. For motion and sound, pass `review: {"in_frame": 0, "out_frame": 24}` for the candidate timeline. Both are managed per-project artifacts, replaced by the next plan of the same kind.

Use `plan_silence_cuts` to analyze up to ten minutes. When background music masks pauses, set `analysis_track` to the narration name or ID. The default mix threshold is −60 dB for at least two seconds, with a margin of 0.15 seconds on each side. Review `skipped`, `affected_tracks`, `remaining_frames` and the preview around the longest cut. Fully silent windows and cuts touching transitions are skipped.

The analysis track controls what is measured. Cuts apply to all affected unlocked tracks. Markers and captions stay in place by default. Use `ripple_markers` and `ripple_subtitles` to align them with removals. This can shorten cues or delete those entirely inside a cut. Check the result against any locked tracks. Apply the returned `operations` unchanged with `expected_revision` after review.

For a moved media folder, `diagnose_missing_media` returns up to 500 ready-to-review relink operations with the saved revision. The bounded search must finish and each proposed path must have one verified match; ties and incomplete searches remain available as ranked candidates. Each proposed edit checks the replacement hash again before relinking.

Pass `expected_revision` to bind image previews to the inspected project. Use `render_preview` for one exact frame, `render_preview_batch` for several separate PNGs, and `render_contact_sheet` for one comparison image. Choose `sampling` of `even`, `cuts` or `markers` over an optional inclusive range, or supply exact `frames` alone. Omit the output path for managed storage and direct display of small images.

Use `render_review_clip` to assess movement and sound. Supply zero-based inclusive `in_frame` and `out_frame` values within the timeline and optionally the inspected `expected_revision`. The range must fit within 30 seconds. The result is a managed H.264/AAC MP4 at no more than 1280×720, preserving display aspect ratio without upscaling. This synchronous preview has a 180-second timeout and a 32 MiB output limit, and returns a media path/URI for clients that can display local video. If the output is too large, request a shorter range. It is a temporary review artifact: each successful review for the same project replaces its previous managed clip. Use `start_render` for a persistent delivery.

## Rendering

| Use | Presets |
| --- | --- |
| Delivery | `h264-high`, `h264-web`, `hevc`, `av1` |
| HDR delivery | `hdr-hlg-hevc`, `hdr-pq-hevc` |
| Intermediate | `prores`, `dnxhd` |
| Audio | `audio-flac`, `audio-mp3` |

Before starting a job, pass `export` to `validate_project` with the proposed `output_path` and optional preset, range and consumer options. Check `export.ok` separately from `valid` and `ready`. This checks advertised encoders without running the export. Use `detect_hardware_encoders` to test hardware availability.

Request a complete project, a precise frame range, or a named range marker. See the [workflow](workflows.md#recommended-workflow) for export authorization and progress updates. The durable supervisor lets you check progress or cancel after the MCP client restarts. By default, up to two durable renders can be active in the same user's shared job store. When capacity is reached, inspect `list_render_jobs` and wait or cancel a job before retrying; new requests are rejected rather than queued. This limit is separate from concurrent MCP calls.

`start_render` accepts the inspected `expected_revision` and captures the saved project once into a sibling `<project>.render-<job_id>.mlt` file before the worker starts. Melt reads only this immutable snapshot. FFprobe checks the staged output before publication. Wait for `render_status` to reach a terminal state. Use `detail="summary"` when polling for progress, ETA and verified artifacts. It sets `log_tail` to `null`. Use full detail for logs and diagnosis.

With `delivery_complete: true`, current clients receive links to the rendered media and editable project, and older clients receive paths. A historical `completed` job can lose delivery if either artifact changed, disappeared or predates identity tracking. Read `status_note` and `delivery_action`. Verify both paths and use a fresh destination for a new authorized export.

HDR presets use verified 10-bit software encoders; codec and hardware availability still depend on the local build. Preview and final outputs are written transactionally and replace their destination only after the new file completes successfully.

## Configuration

Common Shotcut installations are detected automatically, so most users can skip this section. Administrators and client integrators can override discovery or tighten runtime policy when needed:

| Environment variable | Purpose |
| --- | --- |
| `SHOTCUT_PATH` | Shotcut application |
| `SHOTCUT_MELT_PATH` | Melt executable |
| `SHOTCUT_FFMPEG_PATH` | FFmpeg executable |
| `SHOTCUT_FFPROBE_PATH` | FFprobe executable |
| `SHOTCUT_MCP_ALLOWED_ROOTS` | Optional `PATH`-separator list of canonical roots available to MCP tools |
| `SHOTCUT_MCP_REQUIRE_ABSOLUTE_PATHS` | Set to `1` to reject relative tool paths |
| `SHOTCUT_MCP_ALLOW_NETWORK_RESOURCES` | Set to `1` to allow network filesystem paths and network resources embedded in projects. Direct file arguments still require a filesystem path. |
| `SHOTCUT_MCP_ALLOW_UNSAFE_CONSUMER_PROPERTIES` | Set to `1` to allow arbitrary consumer properties and sidecar formats |
| `SHOTCUT_MCP_MAX_WORKERS` | Concurrent MCP tool requests, clamped to 1–8 (default 4) |
| `SHOTCUT_MCP_MAX_PENDING` | Maximum in-flight tool requests or legacy batch items, clamped to 1–256 (default 32) |
| `SHOTCUT_MCP_MAX_ACTIVE_RENDERS` | Active durable renders per shared user job store, clamped to 1–8 (default 2); excess starts return a capacity error |
| `SHOTCUT_MCP_MAX_PROJECT_BYTES` | Maximum saved MLT project size, clamped to 1–512 MiB (default 128 MiB) |
| `SHOTCUT_MCP_MAX_MESSAGE_BYTES` | Maximum inbound or outbound newline-delimited MCP message size, clamped to 1 KiB–16 MiB (default 4 MiB) |
| `SHOTCUT_MCP_MAX_INLINE_IMAGE_BYTES` | Maximum preview image embedded in an MCP result, clamped to the message budget (default 1 MiB; `0` disables) |

Network resources and unsafe consumer properties are denied by default. These variables are administrator policies: tools cannot override them per request. `shotcut_status` and `shotcut_doctor` report the active path policy; `shotcut_status` also reports discovery and concurrency environment overrides.

## Transactional safety

When editing an existing saved project, the server prepares the edit in memory before acquiring the write lock. It holds the lock through validation, backup and publication.

```mermaid
flowchart LR
    A["Load and check revision"] --> B["Apply batch in memory"]
    B --> C["Acquire lock and recheck revision"]
    C --> D["Stage sibling file and validate with Melt"]
    D --> E["Recheck revision"]
    E --> F["Create isolated backup"]
    F --> G["Recheck revision"]
    G --> H["Atomic replace"]
```

Revisions use SHA-256 and edits acquire a per-project `.shotcut-mcp.lock`. Even an explicitly forced edit must still match the revision it loaded when it publishes. If a new project's destination was initially absent, creation refuses to replace a file that appears there during preparation.

The 20 most recent backups are retained in an isolated project namespace. Use `list_project_backups` and `restore_project_backup` for recovery.

Existing preview and render destinations are rechecked for concurrent changes before atomic promotion. Render snapshot ownership is described under [rendering](#rendering); startup failures are covered in [troubleshooting](installation.md#troubleshooting-and-recovery).

## Limitations

- The MCP edits the latest project state saved to disk; it cannot see unsaved GUI changes.
- Unknown MLT XML is preserved, but edits are rejected when a target cannot be identified safely.
- Third-party filters, GPU/OpenGL services, codecs, and fonts vary by Shotcut installation.
- Quality analysis depends on filters present in the installed FFmpeg build. Checks run independently and report `unavailable` or `not_applicable` instead of failing the whole analysis.
- Speed maps accept wholly forward or wholly reverse non-zero ramps. Zero-crossing ramps and third-party/ambiguous chain links remain rejected.
- Replacing a speed map retains its selected source interval, including after trims or splits. Maps created by older versions without original source bounds, or changed outside the owned mapping, must be rebuilt from the original clip before replacement. Use a backup when needed; the server leaves the project unchanged when it cannot establish the source range safely.
- The tested MLT timeremap can return an invalid image when negative-speed integration lands on source frame zero. Such maps are rejected with `speed_map_reverse_boundary_unsupported`; no source frames are silently removed and no speed values are perturbed. For constant reversal, use `set_clip_speed`; otherwise choose a source range that stays above zero. This boundary needs an upstream MLT fix before it can be included in the verified interface.
- Ripple trim can affect only the target track or every unlocked track. Locked tracks are left unchanged, and a cross-track removal that intersects a transition is rejected rather than rewired speculatively.
- Changing project FPS preserves recognized timeline and marker frame numbers; it does not automatically retime the creative edit.
- If the dedicated render supervisor itself is forcibly killed while Melt survives, the job is reported as `orphaned` and its temporary output is retained rather than guessed at or promoted.
