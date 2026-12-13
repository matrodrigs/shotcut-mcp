# Shotcut MCP

<p><samp>Local video editing through the Model Context Protocol.</samp></p>

Create, edit, validate, preview, and render saved [Shotcut](https://www.shotcut.org/) projects through your AI assistant. The result stays an editable `.mlt` timeline, with transactional writes that protect the project as you work.

[Demonstration](#demonstration) · [Quick start](#quick-start) · [Documentation](#documentation) · [Migrating from 1.x](docs/migration-v2.md) · [Website](https://matrodrigs.github.io/shotcut-mcp/)

## Demonstration

Watch Shotcut MCP turn three clips into a 12-second teaser cut to the music.

https://github.com/user-attachments/assets/c7e2d63e-4fc8-4500-b7ec-e869aa424bbd

[Download the teaser project and media (ZIP, 40 MB)](docs/assets/parallax.zip)

## Quick start

You need **Python 3.10+**, **Shotcut** (recommended **26.11.15**, bundled MLT **7.43.0**), and an MCP client that supports local `stdio` servers. Shotcut includes the required media tools, codecs, and filters. No additional Python packages are required.

### 1. Connect your client

| Client | Installation |
| --- | --- |
| Claude Desktop / MCPB-compatible client | Follow the [MCPB installation and update guide](docs/installation.md#claude-desktop-and-mcpb). |
| Codex | Clone the repository and [register the local server](docs/installation.md#codex). |
| Claude Code | Run `/plugin marketplace add matrodrigs/shotcut-mcp`, then `/plugin install shotcut-mcp@matrodrigs` and `/reload-plugins`. [Details and manual setup](docs/installation.md#claude-code). |
| Other MCP client | Configure a [local stdio server](docs/installation.md#other-mcp-clients). |

The [installation guide](docs/installation.md) includes commands for Windows, macOS, and Linux. No `pip install` is required to run the server. For a source checkout, run both [installation checks](docs/installation.md#verify-the-installation). `--check` verifies Python and Shotcut. `--check-client` launches the exact client command, negotiates MCP and counts the tools before registration.

### 2. Check readiness

Ask your assistant:

> Run shotcut_status and shotcut_doctor. Report tool paths, versions, and failed runtime checks.

Resolve failed runtime checks before editing. See [troubleshooting](docs/installation.md#troubleshooting-and-recovery) for recovery steps.

### 3. Make your first edit

Provide the source folder and the destination for the saved project, then describe your edit:

```text
Create a 1920×1080, 30 fps Shotcut project from every video in this folder.
Put narration on A1, add 12-frame crossfades, and save it as documentary.mlt.
Generate a contact sheet so I can review the edit before exporting.
```

You can request adjustments in ordinary language. See the [editing workflow and example prompts](docs/workflows.md) for subtitles, quality analysis, effects, and delivery.

## Features

- **Choose footage.** Compare video samples and still images on one contact sheet before creating a project. Inspect rotated phone clips at their display dimensions.
- **Edit the timeline.** Arrange tracks, clips, transitions, titles and speed changes in batches of up to 500 operations. Import a UTF-8 SRT file or correct a single caption while preserving its styling.
- **Review proposed changes.** Compare durations by track, see a before-and-after frame or listen to a proposed cut. Isolate narration to find pauses under music and choose whether markers and subtitles move with the cuts.
- **Check the edit.** Sample around cuts and markers, inspect individual frames or play up to 30 seconds with audio. Request a summary for a large project.
- **Export and deliver.** Check proposed settings before starting a render. Receive the verified output and its exact editable project when both are available.

See the [full capability reference](docs/reference.md#features) for supported edit operations.

## Transactional safety

New projects use the Shotcut 26.8.1 / MLT 7.41.0 file format. Edits are checked against the inspected revision, validated with Melt, and backed up before atomically replacing the saved project. The editor preserves unknown XML and rejects ambiguous edits. Preview and render outputs also use temporary files and atomic promotion.

Each render uses an immutable project snapshot, so later timeline edits cannot change a running export. If export was not already requested, the client confirms the output, preset, range, and overwrite behavior first. An explicit export request does not need a second approval.

Read the [transaction and recovery details](docs/reference.md#transactional-safety) and [rendering behavior](docs/reference.md#rendering).

## Limitations

- The server sees only **saved project files**. Let an MCP edit finish before saving the same project in the GUI, then inspect it again.
- Available codecs, filters, fonts, and quality analyzers depend on your local installation.
- Some ambiguous transitions, speed maps and timecodes are rejected. Changing FPS preserves recognized frame numbers, so the duration in seconds may change.
- Network resources and unsafe consumer properties are denied by default. Administrators can restrict filesystem access through the [runtime configuration](docs/reference.md#configuration).

See [all limitations](docs/reference.md#limitations) for speed-map boundaries and recovery behavior.

## Documentation

| Guide | What you will find |
| --- | --- |
| [Installation](docs/installation.md) | Client setup, requirements, and readiness checks |
| [Migration to 2.x](docs/migration-v2.md) | Changes to client requests, compact responses and error handling |
| [Workflow and examples](docs/workflows.md) | From an edit request to visual review and delivery |
| [Technical reference](docs/reference.md) | Capabilities, tools, presets, configuration, and safety |
| [Behavioral specification](docs/spec.md) | Detailed contracts and compatibility boundaries |
| [Architecture](docs/architecture.md) | Module responsibilities and dependency direction |

### MCP tools

The [MCP tool catalog](docs/reference.md#mcp-tools) lists every tool with a concise purpose. Clients receive full schemas and operation guidance at runtime; most users can work entirely through natural-language prompts.

## Development

See [Contributing](CONTRIBUTING.md) for the shared quality gate, real integration tests, development, and release procedures, [Changelog](CHANGELOG.md) for release changes, [Issues](https://github.com/matrodrigs/shotcut-mcp/issues) for bugs and feature requests, and [Security](SECURITY.md) for private vulnerability reporting.

## License

Released under the [MIT License](LICENSE). This is an independent community project, not affiliated with or endorsed by Shotcut or the MLT project. Shotcut is a trademark of its respective owner; MLT is an independent open-source multimedia framework. This repository contains no Shotcut or MLT source code.

The demo and sample projects use edited excerpts of [“Aphelion” by Scott Buckley](https://www.scottbuckley.com.au/library/aphelion/) under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

<sub>Created by <a href="https://github.com/matrodrigs">matrodrigs</a>.</sub>
