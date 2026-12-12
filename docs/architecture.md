# Shotcut MCP architecture

Shotcut MCP is a dependency-free Python MCP server organized around deep public seams: MCP transport, tool contracts, project transactions, runtime orchestration, and durable rendering. The lower-level modules own XML, path, process, media, and storage mechanics so callers do not need to coordinate those details themselves.

## Runtime flow

```mermaid
flowchart LR
    Client["MCP client"] --> Server["server.py<br>MCP lifecycle"]
    Server --> Tools["tools.py<br>contracts and routing"]
    Tools --> Edits["edit_contracts.py<br>operations and examples"]
    Tools --> Results["result_schemas.py<br>response contracts"]
    Tools --> Project["project.py<br>transactions"]
    Tools --> Platform["platform.py<br>runtime orchestration"]
    Tools --> Render["render.py<br>durable jobs"]
    Project --> Document["project_document.py<br>edit semantics"]
    Project --> Snapshot["project_snapshot.py<br>read projection"]
    Project --> Storage["storage.py<br>atomic persistence"]
    Project --> Missing["missing_media.py<br>bounded discovery"]
    Platform --> Media["media.py<br>probe and analysis"]
    Platform --> Paths["path_policy.py<br>authorization"]
    Platform --> Processes["processes.py<br>process supervision"]
    Render --> Jobs["render_jobs.py<br>bounded job state"]
    Render --> Worker["render_worker.py<br>final promotion"]
    Document --> Trim["clip_trim.py<br>trim ranges and offsets"]
    Document --> Playlist["playlist.py<br>cut positions and XML ordering"]
    Document --> Speed["clip_speed.py<br>source time mapping"]
    Document --> Tracks["track_layout.py<br>track order and visibility"]
    Document --> Transitions["transitions.py<br>routing and overlaps"]
    Transitions --> Tracks
    Document --> Producers["producers.py<br>media and generators"]
    Document --> Markers["markers.py<br>marker ranges and ripple"]
    Document --> Animation["clip_animation.py<br>keyframes and filter properties"]
    Document --> Filters["filters.py<br>filter editing and order"]
    Document --> Captions["subtitles.py<br>SRT cues"]
    Document --> XML["mlt_xml.py<br>MLT properties, timing and resources"]
```

The diagram follows runtime calls and worker launches. The graph below lists direct runtime imports relative to `shotcut_mcp`. Each row names a module followed by its dependencies.

```text
platform -> project_snapshot, path_policy, processes, storage, media, protocol
project -> edit_values, project_document, project_snapshot, storage, missing_media, platform, protocol, render
server -> protocol, tools
tools -> edit_contracts, result_schemas, silence, platform, project, protocol, render
edit_contracts -> project, protocol
result_schemas -> edit_contracts, protocol
clip_animation -> edit_values, protocol
clip_speed -> edit_values, mlt_xml, protocol
clip_trim -> edit_values
filters -> clip_animation, edit_values, mlt_xml, protocol
markers -> edit_values, mlt_xml
producers -> edit_values, mlt_xml, media, protocol
project_document -> clip_animation, clip_speed, clip_trim, edit_values, filters, markers, playlist, producers, subtitles, track_layout, transitions, mlt_xml, media, protocol
project_snapshot -> project_document, mlt_xml, path_policy
subtitles -> protocol
track_layout -> edit_values, mlt_xml
transitions -> edit_values, track_layout, mlt_xml, protocol
path_policy -> mlt_xml
processes -> path_policy, protocol
storage -> path_policy, processes
media -> processes, protocol
missing_media -> project_document, platform, protocol
silence -> edit_values, project_snapshot, storage, platform, project
render -> project_snapshot, storage, platform, protocol, render_jobs
render_jobs -> storage, protocol
render_worker -> storage, platform, render_jobs
```

Runtime modules may also import the shared `errors` module. Standard-library imports and imports guarded by `TYPE_CHECKING` are omitted. Tests verify this graph and reject runtime cycles.

Use `shotcut_mcp.project` and `shotcut_mcp.platform` for their documented public imports.

## Ownership and sources of truth

All module paths below are relative to `shotcut_mcp/`.

| Concern | Owner | Public projection |
| --- | --- | --- |
| JSON-RPC lifecycle, concurrency, cancellation, progress | `server.py` | MCP transport |
| Tool names, input schemas, annotations, dispatch | `tools.py` | `tools/list` |
| Operation fields, examples and validation | `edit_contracts.py` | `shotcut_capabilities`, edit calls |
| Success, summary, receipt and error contracts | `result_schemas.py` | Version-gated `outputSchema` |
| SRT parsing, partial corrections and timing | `subtitles.py` | Subtitle operations in `project_document.py` |
| Transaction ordering, locks, revision checks | `project.py` | Project workflow functions |
| Operation dispatch, XML identities, shared producer isolation and timeline invariants | `project_document.py` | `ProjectDocument` through `project.py` |
| Track names, order, visibility and changes to XML indices | `track_layout.py` | `TrackRef` through `project.py` and track edits |
| Track mixing, composite routing and clip overlaps | `transitions.py` | Track and transition edits |
| Clip ranges on import, generators, media replacement and relinking | `producers.py` | Media and generator edits |
| Marker identity, times and ripple shifts | `markers.py` | Marker, trim and range edits |
| Filter properties, ordering and MCP-owned animation filters | `filters.py` | Filter and animation edits |
| Direct MLT properties, time decoding and resource references | `mlt_xml.py` | Document edits, read projections and resource policy |
| Frame lookup, gap metadata and playlist XML ordering | `playlist.py` | Timeline edits in `project_document.py` |
| Trim boundaries, speed maps and animation properties | `clip_trim.py`, `clip_speed.py`, `clip_animation.py` | Clip operations in `project_document.py` |
| Scalar validation for edits | `edit_values.py` | Project, clip and silence operations |
| Item selectors and transaction-local alias semantics | `project_document.py` | Derived operation schemas in `edit_contracts.py` |
| Read-only project shape, scoped inspection, and timing | `project_snapshot.py` | `inspect_project`, render timing |
| Missing-resource search, scoring, and visualization | `missing_media.py` | `diagnose_missing_media` through `project.py` |
| Executable and MLT orchestration, bounded source discovery | `platform.py` | Stable platform functions |
| Executable discovery and child-process lifetime | `processes.py` | Re-exported through `platform.py` |
| FFprobe caching, media summaries, FFmpeg analyzer commands and parsers | `media.py` | Media tools through `platform.py` |
| Canonical path and network-resource policy | `path_policy.py` | All user-controlled data paths |
| Durable render-job lifecycle and audiovisual review | `render.py` | Render tools |
| Out-of-process render ownership and final promotion | `render_worker.py` | Launched by the render workflow |
| Persistent job metadata, admission limits, and bounded logs | `render_jobs.py` | Render and worker internals |
| Locks, backups, revisions, atomic output | `storage.py` | Transaction owners only |
| Schema validation and request-scoped cancellation/progress | `protocol.py` | Server and domain request context |
| Project baseline and tested runtime pairs | `__init__.py` | Projects, doctor, capabilities, CI |

The operation selector/alias declaration is immutable and shared by edit execution and capability generation. Compatibility values are likewise declared once in the package and checked against the maintained public documentation during release validation.

Storage supplies native OS locks for project transactions and durable render admission. Project transactions hold a persistent `<project>.shotcut-mcp.guard` while acquiring, recovering, using, and releasing the existing JSON/PID lock. This serializes stale-lock recovery without changing the legacy lock contract. Render admission uses a persistent `admission.lock` in the job store. Closing the handle or exiting the process releases the native lock. Never delete or replace these persistent guard files while MCP processes are active: contenders could lock different files, allowing overlapping project writes or renders beyond the configured capacity.

## Consistency boundaries

- The server caches one immutable encoded tool catalog per protocol revision and decodes only the requested page. Edit validation reuses the operation definitions exposed by `shotcut_capabilities`, which returns a copy of each focused schema.
- The document owns XML mutations. Clip calculations use inclusive source ranges. A trim measures its timeline position before merging gaps only when it needs to move markers or other tracks. A simple trim changes the entry in place.
- Within one edit batch, appends, ripple trims and splices can update track lengths by the known frame change. Splits preserve the total. Reuse requires explicit entry end frames because inherited ends can change with their producer. Track layout changes and edits without a known duration change invalidate the totals. The transaction measures the complete timeline again before validation.
- Range edits search from the nearer boundary and reuse the first cut when locating the second. `timeline_items` excludes the empty-track placeholder from reads and range edits while keeping it in XML. Adjacent gaps can merge when at least one is plain. The merged gap keeps the annotated element.
- A runtime check runs up to four version queries alongside MLT initialization. Each worker inherits the request's cancellation context. Successful checks can be reused while the executable identity and environment match. A failed check is retried on the next request.
- A projection may reuse a path lookup only within a single read. A preview takes its timing and source bytes from the same revision. Project writes and output promotion perform their own checks at publication time.
- The transaction layer reads authorized SRT files. The subtitle module handles timing and cue text without filesystem access. The document updates only the selected feed and requested style fields.
- The server reads a managed image at most once per response. To fit the message budget it can drop the image, shorten a read-only result or issue a successful mutation receipt. A shortened plan remains distinct from a committed edit.
- The render worker owns output verification and publication. Each `render_status` call checks the editable project before comparing the current export with its recorded signature. A replacement during the project check invalidates delivery for that job.

## Repository layout

```text
shotcut-mcp/
|-- .claude-plugin/           # Claude Code adapter and marketplace metadata
|-- .codex-plugin/            # Codex adapter
|-- .github/workflows/        # Cross-platform CI and verified publishing
|-- docs/                     # Architecture, behavior, and project website
|-- scripts/                  # Server entry point and release/check tooling
|-- shotcut_mcp/              # Dependency-free runtime package
`-- tests/                    # Tests grouped by project, protocol, platform, media, and render seams
```

Codex and Claude Code packaging remain adapters over the same MCP entry point. See [Contributing](../CONTRIBUTING.md) for tests and releases and the [behavioral specification](spec.md) for compatibility and preservation contracts.
