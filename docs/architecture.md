# Shotcut MCP architecture

Shotcut MCP is a local Python server with no third-party runtime dependencies. The package root contains the MCP entry points, protocol, shared errors and public project and platform interfaces. Five subpackages group the code that implements tool contracts, edits, media analysis, rendering and infrastructure.

## Runtime flow

```mermaid
flowchart LR
    Client["MCP client"] --> Server["server.py<br>MCP lifecycle"]
    Server --> Tools["tools.py<br>contracts and routing"]
    Tools --> Edits["contracts/edit_contracts.py<br>operations and examples"]
    Tools --> Results["contracts/result_schemas.py<br>response contracts"]
    Tools --> Project["project.py<br>transactions"]
    Tools --> Platform["platform.py<br>runtime orchestration"]
    Tools --> Render["rendering/render.py<br>durable jobs"]
    Project --> Document["editing/project_document.py<br>edit semantics"]
    Project --> Snapshot["editing/project_snapshot.py<br>read projection"]
    Project --> Storage["infrastructure/storage.py<br>atomic persistence"]
    Project --> Missing["media/missing_media.py<br>bounded discovery"]
    Platform --> Media["media/analysis.py<br>probe and analysis"]
    Platform --> Paths["infrastructure/path_policy.py<br>authorization"]
    Platform --> Processes["infrastructure/processes.py<br>process supervision"]
    Render --> Jobs["rendering/render_jobs.py<br>bounded job state"]
    Render --> Worker["rendering/render_worker.py<br>final promotion"]
    Document --> Trim["editing/clip_trim.py<br>trim ranges and offsets"]
    Document --> Playlist["editing/playlist.py<br>cut positions and XML ordering"]
    Document --> Speed["editing/clip_speed.py<br>source time mapping"]
    Document --> Tracks["editing/track_layout.py<br>track order and visibility"]
    Document --> Transitions["editing/transitions.py<br>routing and overlaps"]
    Transitions --> Tracks
    Document --> Producers["editing/producers.py<br>media and generators"]
    Document --> Markers["editing/markers.py<br>marker ranges and ripple"]
    Document --> Animation["editing/clip_animation.py<br>keyframes and filter properties"]
    Document --> Filters["editing/filters.py<br>filter editing and order"]
    Document --> Captions["editing/subtitles.py<br>SRT cues"]
    Document --> XML["infrastructure/mlt_xml.py<br>MLT properties, timing and resources"]
```

The diagram follows runtime calls and worker launches.

## Runtime imports

The graph lists direct runtime imports relative to `shotcut_mcp`. Each row names a module followed by its dependencies.

```text
platform -> editing.project_snapshot, infrastructure.path_policy, infrastructure.processes, infrastructure.storage, media.analysis, protocol
project -> editing.edit_values, editing.project_document, editing.project_snapshot, infrastructure.storage, media.missing_media, platform, protocol, rendering.render
server -> protocol, tools
tools -> contracts.edit_contracts, contracts.result_schemas, media.silence, platform, project, protocol, rendering.render
contracts.edit_contracts -> project, protocol
contracts.result_schemas -> contracts.edit_contracts, protocol
editing.clip_animation -> editing.edit_values, protocol
editing.clip_speed -> editing.edit_values, infrastructure.mlt_xml, protocol
editing.clip_trim -> editing.edit_values
editing.filters -> editing.clip_animation, editing.edit_values, infrastructure.mlt_xml, protocol
editing.markers -> editing.edit_values, infrastructure.mlt_xml
editing.producers -> editing.edit_values, infrastructure.mlt_xml, media.analysis, protocol
editing.project_document -> editing.clip_animation, editing.clip_speed, editing.clip_trim, editing.edit_values, editing.filters, editing.markers, editing.playlist, editing.producers, editing.subtitles, editing.track_layout, editing.transitions, infrastructure.mlt_xml, media.analysis, protocol
editing.project_snapshot -> editing.project_document, infrastructure.mlt_xml, infrastructure.path_policy
editing.subtitles -> protocol
editing.track_layout -> editing.edit_values, infrastructure.mlt_xml
editing.transitions -> editing.edit_values, editing.track_layout, infrastructure.mlt_xml, protocol
infrastructure.path_policy -> infrastructure.mlt_xml
infrastructure.processes -> infrastructure.path_policy, protocol
infrastructure.storage -> infrastructure.path_policy, infrastructure.processes
media.analysis -> infrastructure.processes, protocol
media.missing_media -> editing.project_document, platform, protocol
media.silence -> editing.edit_values, editing.project_snapshot, infrastructure.storage, platform, project
rendering.render -> editing.project_snapshot, infrastructure.storage, platform, protocol, rendering.render_jobs
rendering.render_jobs -> infrastructure.storage, protocol
rendering.render_worker -> infrastructure.storage, platform, rendering.render_jobs
```

The table omits standard-library imports, package constants, type-only branches and the shared `errors` module. [Architecture tests](../tests/test_architecture.py) check direct dependencies and include `errors` when checking cycles. They also check the Python files shipped in the MCPB, including both launchers, for imports outside the package and the standard library.

Use `shotcut_mcp.project` and `shotcut_mcp.platform` for their documented public imports. Import internal modules directly from their owning subpackages. Subpackage initializers stay empty so importing a package does not load unrelated modules.

## Ownership and sources of truth

All module paths below are relative to `shotcut_mcp/`.

| Concern | Owner | Public projection |
| --- | --- | --- |
| JSON-RPC lifecycle, concurrency, cancellation, progress | `server.py` | MCP transport |
| Tool names, input schemas, annotations, dispatch | `tools.py` | `tools/list` |
| Operation fields, examples and validation | `contracts/edit_contracts.py` | `shotcut_capabilities`, edit calls |
| Success, summary, receipt and error contracts | `contracts/result_schemas.py` | Version-gated `outputSchema` |
| SRT parsing, partial corrections and timing | `editing/subtitles.py` | Subtitle operations in `editing/project_document.py` |
| Transaction ordering, locks, revision checks | `project.py` | Project workflow functions |
| Operation dispatch, XML identities, shared producer isolation and timeline invariants | `editing/project_document.py` | `ProjectDocument` through `project.py` |
| Track names, order, visibility and changes to XML indices | `editing/track_layout.py` | `TrackRef` through `project.py` and track edits |
| Track mixing, composite routing and clip overlaps | `editing/transitions.py` | Track and transition edits |
| Clip ranges on import, generators, media replacement and relinking | `editing/producers.py` | Media and generator edits |
| Marker identity, times and ripple shifts | `editing/markers.py` | Marker, trim and range edits |
| Filter properties, ordering and MCP-owned animation filters | `editing/filters.py` | Filter and animation edits |
| Direct MLT properties, time decoding and resource references | `infrastructure/mlt_xml.py` | Document edits, read projections and resource policy |
| Frame lookup, gap metadata and playlist XML ordering | `editing/playlist.py` | Timeline edits in `editing/project_document.py` |
| Trim boundaries, speed maps and animation properties | `editing/clip_trim.py`, `editing/clip_speed.py`, `editing/clip_animation.py` | Clip operations in `editing/project_document.py` |
| Scalar validation for edits | `editing/edit_values.py` | Project, clip and silence operations |
| Item selectors and transaction-local alias semantics | `editing/project_document.py` | Derived operation schemas in `contracts/edit_contracts.py` |
| Read-only project shape, scoped inspection, and timing | `editing/project_snapshot.py` | `inspect_project`, render timing |
| Missing-resource search, scoring, and visualization | `media/missing_media.py` | `diagnose_missing_media` through `project.py` |
| Executable and MLT orchestration, bounded source discovery | `platform.py` | Stable platform functions |
| Executable discovery and child-process lifetime | `infrastructure/processes.py` | Re-exported through `platform.py` |
| FFprobe caching, media summaries, FFmpeg analyzer commands and parsers | `media/analysis.py` | Media tools through `platform.py` |
| Canonical path and network-resource policy | `infrastructure/path_policy.py` | All user-controlled data paths |
| Durable render-job lifecycle and audiovisual review | `rendering/render.py` | Render tools |
| Out-of-process render ownership and final promotion | `rendering/render_worker.py` | Launched by the render workflow |
| Persistent job metadata, admission limits, and bounded logs | `rendering/render_jobs.py` | Render and worker internals |
| Locks, backups, revisions, atomic output | `infrastructure/storage.py` | Transaction owners only |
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
|-- shotcut_mcp/              # MCP entry points and public Python interfaces
|   |-- contracts/            # Operation definitions and result schemas
|   |-- editing/              # Project documents, timelines and read projections
|   |-- infrastructure/       # MLT XML, paths, processes and safe storage
|   |-- media/                # Source analysis, missing media and silence planning
|   `-- rendering/            # Render workflows, job records and worker
`-- tests/                    # Matching domain suites and cross-domain checks
```

Codex and Claude Code packaging remain adapters over the same MCP entry point. See [Contributing](../CONTRIBUTING.md) for tests and releases and the [behavioral specification](spec.md) for compatibility and preservation contracts.
