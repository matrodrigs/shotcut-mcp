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
    Document --> Captions["subtitles.py<br>SRT cues"]
    Document --> XML["mlt_xml.py<br>shared decoding"]
```

The diagram follows runtime calls and worker launches. The import rules are:

```text
server -> protocol, tools
tools -> edit_contracts, platform, project, protocol, render, result_schemas, silence
silence -> platform, project, project_document, project_snapshot, storage
project -> missing_media, platform, project_document, project_snapshot, protocol, render, storage
missing_media -> platform, project_document, protocol
project_document -> media, mlt_xml, protocol, subtitles
project_snapshot -> mlt_xml, path_policy, project_document
render -> platform, project_snapshot, protocol, render_jobs, storage
render_worker -> platform, render_jobs, storage
render_jobs -> protocol, storage
platform -> media, path_policy, processes, project_snapshot, protocol, storage
media -> processes, protocol
path_policy -> mlt_xml
processes -> path_policy, protocol
storage -> path_policy, processes
edit_contracts -> project, protocol
result_schemas -> edit_contracts, protocol
subtitles -> protocol
```

Runtime modules may also import the shared `errors` module. Standard-library imports and imports guarded by `TYPE_CHECKING` are omitted. Tests verify this graph and reject runtime cycles.

Imports should continue downward through this graph. `project.py` and `platform.py` are stable public seams; internal modules may be reorganized without making MCP handlers depend on private mechanics.

## Ownership and sources of truth

| Concern | Owner | Public projection |
| --- | --- | --- |
| JSON-RPC lifecycle, concurrency, cancellation, progress | `server.py` | MCP transport |
| Tool names, input schemas, annotations, dispatch | `tools.py` | `tools/list` |
| Operation fields, examples and validation | `edit_contracts.py` | `shotcut_capabilities`, edit calls |
| Success, summary, receipt and error contracts | `result_schemas.py` | Version-gated `outputSchema` |
| SRT parsing, partial corrections and timing | `subtitles.py` | Subtitle operations in `project_document.py` |
| Transaction ordering, locks, revision checks | `project.py` | Project workflow functions |
| Timeline invariants and edit semantics | `project_document.py` | `ProjectDocument` through `project.py` |
| Item selectors and transaction-local alias semantics | `project_document.py` | Derived operation schemas in `edit_contracts.py` |
| Read-only project shape, scoped inspection, and timing | `project_snapshot.py` | `inspect_project`, render timing |
| Missing-resource search, scoring, and visualization | `missing_media.py` | `diagnose_missing_media` through `project.py` |
| Executable and MLT orchestration, bounded source discovery | `platform.py` | Stable platform functions |
| Executable discovery and child-process lifetime | `processes.py` | Re-exported through `platform.py` |
| FFprobe caching, media summaries, FFmpeg analyzer commands and parsers | `media.py` | Media tools through `platform.py` |
| Canonical path and network-resource policy | `path_policy.py` | All user-controlled data paths |
| Shared MLT properties and clock decoding | `mlt_xml.py` | Document and path-policy internals |
| Durable render-job lifecycle and audiovisual review | `render.py` | Render tools |
| Out-of-process render ownership and final promotion | `render_worker.py` | Launched by the render workflow |
| Persistent job metadata, admission limits, and bounded logs | `render_jobs.py` | Render and worker internals |
| Locks, backups, revisions, atomic output | `storage.py` | Transaction owners only |
| Schema validation and request-scoped cancellation/progress | `protocol.py` | Server and domain request context |
| Project baseline and tested runtime pairs | `shotcut_mcp/__init__.py` | Projects, doctor, capabilities, CI |

The operation selector/alias declaration is immutable and shared by edit execution and capability generation. Compatibility values are likewise declared once in the package and checked against the maintained public documentation during release validation.

Storage supplies native OS locks for project transactions and durable render admission. Project transactions hold a persistent `<project>.shotcut-mcp.guard` while acquiring, recovering, using, and releasing the existing JSON/PID lock. This serializes stale-lock recovery without changing the legacy lock contract. Render admission uses a persistent `admission.lock` in the job store. Closing the handle or exiting the process releases the native lock. Never delete or replace these persistent guard files while MCP processes are active: contenders could lock different files, allowing overlapping project writes or renders beyond the configured capacity.

## Consistency boundaries

- The server caches one immutable encoded tool catalog per protocol revision and decodes only the requested page. Edit validation reuses the operation definitions exposed by `shotcut_capabilities`, which returns a copy of each focused schema.
- A runtime check runs up to four version queries alongside MLT initialization. Each worker inherits the request's cancellation context. Successful checks can be reused while the executable identity and environment match. A failed check is retried on the next request.
- The document owns mutable XML and timeline timing. Appends reuse accumulated playlist durations. Other edits invalidate cached state before it can be reused. `timeline_items` excludes the empty-track placeholder from reads and range edits while keeping it in XML.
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
