# Changelog

## Unreleased

### Added

- Add `--human` to `--check` or `--check-client` for a short installation summary and next steps. Both checks still return JSON by default.
- Create an editable five-second title without source footage using the new starter prompt in the Codex plugin.

### Changed

- Center the website demo between the “How it works” heading and the workflow guide link and remove the caption below the player.
- Give the First Light sample a new stereo soundtrack with a softer launch, radio signals, breathing and a footstep on the Moon.

## 2.1.0 (2026-12-12)

### Added

- Check which version of Shotcut MCP your client launches. The `--check-client` report now includes `server_version`.

### Changed

- Speed up batch edits on long timelines, including trims, splits, clip removals, gap insertions and cuts proposed by `plan_silence_cuts`.
- Reduce the wait for `tools/list` and the first `shotcut_status` response.

### Fixed

- Preserve custom playlist elements and gap metadata when editing nearby clips.
- Reject non-finite numbers before running a tool and continue processing the next MCP request.
- Report a failed connection check if the server exits with an error after returning the tool catalog.

## 2.0.0 (2026-12-11)

### Migration

If you use Shotcut MCP through an AI assistant, update Shotcut MCP and reconnect your client. Your saved projects and backups need no conversion. The [migration guide](https://github.com/matrodrigs/shotcut-mcp/blob/v2.0.0/docs/migration-v2.md) covers each installation method and the following changes for custom integrations.

- Correct conflicting or ignored edit fields before retrying. The server now rejects ambiguous clip times, conflicting selectors, mismatched generator and color settings, and updates without changes. Use `shotcut_capabilities` with the operation name for an example and the accepted fields.
- Choose explicit contact sheet frames or sampling controls. Omit `sample_count`, `sampling`, `in_frame` and `out_frame` when sending `frames`.
- Parse legacy text results as JSON. Whitespace has changed. Keep using `structuredContent` on clients that support it.

### Added

- Request `detail="summary"` from `create_project` or `edit_project` for a saved revision, validation and operation results without the project snapshot. Edits retain item bindings. Full detail remains the default.
- Poll `render_status` with `detail="summary"` for progress, ETA, recovery and verified delivery links without logs or internal job data.

### Changed

- Reduce repeated instructions and catalog descriptions. Distinguish proposed timeline changes, saved edits, project readiness and export checks in the text clients display.
- Provide recovery guidance for JSON-RPC errors and cancellations. Preserve conflict revisions and the recommended action when large error details must be shortened. Keep unexpected exception messages private.
- Describe older render jobs accurately and require both verified artifacts for completed delivery.

## 1.8.0 (2026-12-11)

### Added

- Compare source images and video samples with `render_source_contact_sheet` before creating a project. Use `render_contact_sheet` to review cuts, markers or exact frames from a saved revision.
- Request `detail="summary"` from `plan_project_edit` and `validate_project`. Plans show timing changes by track. Validation can check proposed export settings without writing an output.
- Use `plan_silence_cuts` to detect pauses on an isolated track under background music. Optionally move markers and captions with the cuts.
- Import UTF-8 SRT files or correct individual cues with `set_subtitle_track` while preserving the existing overlay settings.

### Fixed

- Keep markers and subtitles in place when `remove_range` targets only an empty track. Preserve original timecodes when `update_marker` changes only text or color.
- Preserve supported SMPTE timing, unique XML identifiers, source ranges, track composition and display aspect ratio during edits. Respect track locks and adjacent transitions, limit cuts to the available range and keep later clips in place on non-ripple trims.
- Reject previews of empty timelines and out-of-range frames. Keep the original preview when `plan_project_edit` shortens a large response.
- Exclude generated previews from media discovery, refresh metadata when a file is replaced and restrict quality measurements to the requested interval.
- Validate rendered media before replacing an output and recover from interruptions during that replacement. `render_status` reports live progress and withholds delivery links if the export is replaced, even during verification of the editable project.
- Check the MCP client's actual launch command and verify the server path during installation.

### Changed

- Paginate large `tools/list` responses. Oversized plans and validations can return a summary with `result_truncated=true`.
- Limit `create_project` to 500 initial tracks and clips combined.

## 1.7.0 (2026-11-28)

### Added

- Preview an edit before saving it. Compare a frame from the saved and proposed timelines side by side, or play the proposed range with sound.
- Shorten pauses in a saved timeline. Review suggested cuts with configurable margins and listen to the largest change before applying the edits.
- Reconnect moved media with a reviewable batch of unique hash matches. Changed replacements are detected before saving.
- Inspect display dimensions and rotation for phone footage, and use those dimensions when choosing a project profile.
- Test the client's launch command and working directory to diagnose a failed MCP connection.

### Changed

- Inspect a small range of a large timeline without constructing every clip's detailed response.

### Fixed

- Keep a still JPEG on the timeline for the requested duration. A JPEG can also replace a trimmed clip while preserving its range.
- Preserve the source frame count when importing a video at the project's frame rate.
- Show both landscape and portrait candidates in missing-media contact sheets, including searches with more than 64 candidates.
- Missing-media searches reuse verified matches across repeated clips, count overlapping folders once, and keep the other matches if a file disappears during the search.
- Restore the picture or sound when unhiding or unmuting tracks saved by Shotcut. Changing one setting preserves the other.
- Offer recovery guidance when opening a project with a damaged frame rate.
- Report a failed installation check when FFprobe or FFmpeg is missing or its version command fails.

## 1.6.1 (2026-11-26)

### Changed

- Shotcut MCP recognizes Shotcut 26.11.15 with MLT 7.43.0 and Shotcut 26.8.1 with MLT 7.41.0 as tested installations. Shotcut 26.6.25 now shows an untested-version warning and can still be used when its runtime checks pass.

### Fixed

- Fix “Connection closed” when starting the Claude Code plugin from another workspace on Windows (#10).
- Preserve changes made by another program while an edit or backup is in progress, including deletion of the project. The edit confirmation identifies the revision that was saved.
- Allow two projects in the same Windows folder to be edited at the same time when their shared backup folder is first created.
- Preserve an export destination created by another program just before the export finishes. A failed save releases the project lock, and only fully written backups appear for recovery.
- Clean up temporary preview and export files on Windows when the source or destination is read-only.
- Respect configured access restrictions when inspecting media, using network paths, opening projects in Shotcut, and accessing backups. Report unreadable project XML before starting Shotcut or Melt.
- Honor cancellation during diagnostics and media inspection. On Windows, cancelling a command also stops its child processes.
- Fix a crash when creating a review clip with MLT 7.42.0.

## 1.6.0 (2026-10-17)

### Added

- Find video, audio, and image files in a folder or its subfolders. Optional metadata shows which files could be inspected and which failed.
- Preview up to 30 seconds of motion and audio before exporting.
- Check whether Python and Shotcut are ready before connecting a client with `scripts/shotcut_mcp_server.py --check`.

### Changed

- Inspect a large timeline by track or frame range, request a summary, or browse results a page at a time. Inspection reports if the project changes between pages.
- Run up to two background renders at once by default. Administrators can set the limit from 1 to 8 with `SHOTCUT_MCP_MAX_ACTIVE_RENDERS`.

### Fixed

- Return the saved revision after creating, editing, or restoring large projects so the client can confirm success.
- Correct the instructions for replacing a clip's source media.
- Keep managed previews inside the configured folders, including when a folder is redirected.
- Prevent simultaneous edits from overwriting each other during recovery of an abandoned project lock.

## 1.5.6 (2026-09-12)

### Changed

- Generate batched preview frames and contact sheets in one render, including repeated frames in the requested order.
- Reuse recent successful tool and effect queries to speed up repeated checks.
- Use less memory when showing the differences for a planned edit to a large project.

## 1.5.5 (2026-09-11)

### Changed

- Create new projects in the Shotcut 26.8.1 / MLT 7.41.0 format and preserve the format recorded in existing projects.
- Show a warning for an untested Shotcut/MLT combination and report a failure when a required tool or service fails its checks.

### Fixed

- Export chapters when imported markers share a frame and one has no identifier.
- Report unreadable media metadata and invalid saved render status with recovery guidance.

## 1.5.4 (2026-09-07)

### Fixed

- Reduce the time needed to prepare edits on large timelines while preserving the order of existing timeline elements.

## 1.5.3 (2026-09-05)

### Fixed

- Preserve a project created by another program while a new project is being prepared. When overwrite is authorized, back up the file being replaced.
- Keep surviving clip references usable after adding or removing a transition. Allow updating a track while keeping its name.
- Preserve source frames and requested speed precision when replacing a speed ramp, including after trimming or splitting a clip.
- Keep the client connected after a malformed cancellation request and allow individual calls in older batch requests to be cancelled.
- Continue reporting render progress after an unusually long log line.
- Apply network restrictions to remote file URLs and Windows network paths written with mixed separators.
- Preserve colors in PNG previews of speed-mapped clips on Windows.

### Changed

- Explain when an older speed map lacks the source bounds needed for replacement. Reject reverse ramps that land on frame zero and can produce an invalid image. Constant-speed reversal remains available.
- Allow the assistant to choose an unused project filename in a supplied folder and reuse authorization already given for the same action.

## 1.5.2 (2026-09-05)

### Fixed

- Start background renders when the MCP client opens outside the extension directory. Relative media paths continue to resolve from the client's working directory, and startup failures include diagnostics (#3).
- Prevent Windows render-status checks from stopping a running render (#3).
- Allow Claude Desktop to install the MCPB when a supported Python version is present (#2).

## 1.5.1 (2026-08-02)

### Added

- Deliver the rendered media together with the exact editable Shotcut project used to produce it.

### Changed

- Launch the MCPB with the appropriate Python executable on Windows, macOS, and Linux.
- Ask for export approval when the request covers editing or preview only. An explicit export request already supplies that approval.

### Fixed

- Render projects, frame ranges, and markers from a saved snapshot so later edits cannot change the export.

## 1.5.0 (2026-07-27)

### Added

- Refer to the same clip throughout a batch of edits, including after earlier operations move it. Newly created clips can also receive a name for use later in the batch.
- Animate pan, zoom, rotation, opacity, and volume with clip-relative keyframes using `animate_clip`.
- Show specific recovery actions for problems such as missing media streams, unavailable preview frames, and stale render-history pages.

### Changed

- Give Shotcut's effects and codecs more time to load on a cold start.
- Open projects up to 128 MiB by default. Administrators can configure a limit from 1 to 512 MiB with `SHOTCUT_MCP_MAX_PROJECT_BYTES`.
- Reduce the size of large responses sent to MCP clients that support structured results.

### Fixed

- Keep oversized responses and progress updates within the configured connection limit.
- Reject edits that would make a project too large for the server to reopen.

## 1.4.5 (2026-07-26)

### Added

- Show which FFmpeg analyzers are available. Project validation checks local media, required effects and services, and whether Melt can process the first frame.
- Create fully reversed speed ramps and ripple trims across unlocked tracks while preserving locked tracks and marker timing.

## 1.4.2 (2026-07-26)

### Added

- Install Shotcut MCP as a Codex or Claude Code plugin, including through the Claude Code marketplace.
- Set or animate clip opacity with clip-relative keyframes.

### Fixed

- Keep PNG and JPEG clips renderable after trimming, splitting, or replacing the source.
- Preserve the brightness of a clip when animating its opacity over another track.

## 1.4.1 (2026-07-25)

### Changed

- Prompt users to save recent edits in Shotcut before working with the project on disk.
- Guide the assistant to inspect source media before choosing project dimensions or frame rate when the user leaves them unspecified.

### Fixed

- Keep render status and cancellation available when Windows briefly locks the job's status file.

## 1.4.0 (2026-07-23)

### Changed

- Show the accepted parameters and a working example when requesting help for a specific edit operation.

### Fixed

- Require the current project revision or explicit permission to override it before editing or restoring a backup.
- Reject conflicting render ranges, invalid custom export settings, and zero values for trim changes or clip speeds.
- Validate marker updates using Shotcut's exclusive end frame.
- Return Melt's exit code and diagnostic message from project validation.

## 1.3.1 (2026-07-22)

### Added

- Show preview images directly in supported MCP clients.
- Analyze silence, black frames, frozen video, interlacing, and EBU R128 loudness with FFmpeg.
- Export a full project, a frame range, or a named range marker. Export markers as a chapter list.
- Duplicate clips, replace their source media, reorder filters, and update markers in a single edit. Clients can request progress updates during operations.

### Changed

- Generate single-frame previews and contact sheets without requiring an output filename.

### Fixed

- Keep render status up to date during temporary Windows file locks and report startup failures that previously left jobs marked as running.

## 1.2.0 (2026-07-22)

### Added

- Preview multiple exact frames, create contact sheets, check hardware encoders, and view render history and estimated completion time.
- Work with SDR, HLG, and PQ projects. Apply constant speed changes or forward speed ramps, and use roll, slip, slide, and same-track ripple trims.
- Inspect source color metadata and find missing media by Shotcut hash or filename. Review candidate matches in a contact sheet.

### Fixed

- Apply configured folder and network restrictions when editing media and opening embedded project resources.
- Use Shotcut 26.6's native 8-bit processing mode and update media hashes after relinking.
- Limit project and render-log sizes and release completed render processes even when the client stops polling.

## 1.1.0 (2026-07-22)

### Added

- Check the local Shotcut and MLT installation, RNNoise availability, and access settings with `shotcut_doctor`.
- Preview and validate proposed edits without saving them with `plan_project_edit`.
- Monitor or cancel background renders after restarting the client. Completed exports are moved to their destination automatically.
- Cancel in-flight requests and use clients that send batched requests.
- Restrict access to selected folders, require absolute paths, and control access to network resources and custom export properties.

### Fixed

- Preserve changes saved by another program during project validation.
- Keep backups separate for similarly named projects and restore only recognized backups for the selected project.
- Prevent previews from overwriting the project. Preserve existing output when a preview or render fails or another program changes the destination.
- Restrict custom export properties to a single output file by default. Embedded network resources require administrator opt-in.
- Apply a clip-local filter without changing other clips that share its source.
- Clean up unused generated project elements and reject ambiguous timelines or duplicate identifiers.
- Report project filters, MLT links, and color resources accurately. Refresh runtime checks when the MLT environment changes.

## 1.0.1 (2026-07-21)

### Added

- Install Shotcut MCP as a portable MCP Bundle in compatible clients.

### Changed

- Use English for tool responses.

### Fixed

- Keep clips visible on the timeline when reopening an edited project in Shotcut.

## 1.0.0 (2026-07-13)

### Added

- Create and edit multitrack Shotcut projects with 16 tools and 24 timeline operations. Edits are validated with MLT and backed up before saving.
- Preview frames and monitor renders with Shotcut 26.2.26 and MLT 7.37.0.
