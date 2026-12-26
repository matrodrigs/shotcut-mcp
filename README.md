[![Shotcut MCP — Edit video with words](docs/assets/share.jpg)](#demonstration)

<p align="center">Turn a prompt into an editable Shotcut timeline with Claude, Codex or another MCP client.</p>

<p align="center">
  <samp><a href="#quick-start">Quick start</a> · <a href="#demonstration">Demo</a> · <a href="#documentation">Documentation</a> · <a href="https://matrodrigs.github.io/shotcut-mcp/">Website</a></samp>
</p>

## Quick start

You need **Python 3.10+**, **[Shotcut](https://www.shotcut.org/)** and an MCP client that supports local `stdio` servers. Shotcut includes the media tools and codecs. No extra Python packages are required.

### 1. Connect your client

| Client | Setup |
| --- | --- |
| Codex | [Install the plugin](https://matrodrigs.github.io/shotcut-mcp/#setup-codex) or [configure it manually](docs/installation.md#codex). |
| Claude Code | [Install from the marketplace](docs/installation.md#claude-code), then run `/reload-plugins`. |
| Claude Desktop | [Install the MCPB extension](docs/installation.md#claude-desktop-and-mcpb). |
| Other MCP clients | [Register a local server](docs/installation.md#other-mcp-clients). |

We recommend Shotcut **26.11.15** with MLT **7.43.0**. If you cloned this repository, run both [installation checks](docs/installation.md#check-a-source-checkout) before registering the server.

### 2. Check your setup

Start a new chat and ask your assistant to verify the installation.

> Run shotcut_status and shotcut_doctor. Tell me if I’m ready to edit and how to fix any failed checks.

Resolve any [failed checks](docs/installation.md#troubleshooting-and-recovery) before editing.

### 3. Create your first title

Choose an empty folder and try this prompt. You can start without footage.

> Make a new 5-second Shotcut project. Fade in “Hello, Shotcut” in white on black. Preview it and keep the title editable.

Open the saved `.mlt` file in Shotcut. Change the words or adjust the fade directly on the timeline.

## Demonstration

Watch how three clips become a 12-second teaser with cuts timed to the music.

https://github.com/user-attachments/assets/c7e2d63e-4fc8-4500-b7ec-e869aa424bbd

[Download the project and media (ZIP, 40 MB)](docs/assets/parallax.zip). Extract the archive and open `result/teaser.mlt` in Shotcut to explore the edit before [setting up the server](#quick-start).

## Features

| Task | What you can ask for |
| --- | --- |
| Choose footage | Compare stills and video samples on a contact sheet, including rotated phone clips. |
| Edit the timeline | Arrange clips, tracks, titles and transitions. Adjust speed or import UTF-8 SRT captions. |
| Review a cut | Compare frames, listen for pauses under the music or preview up to 30 seconds with audio. |
| Export | Check the preset and range, render the video and keep a copy of the exact project used. |

You can batch up to 500 operations in one edit. Explore [example prompts](docs/workflows.md) and the [full list of supported operations](docs/reference.md#features).

## Transactional safety

**Save your project in Shotcut before asking for edits.** Wait for the assistant to finish before saving in the editor again. Ask it to inspect the latest save before the next edit. The server only sees files saved on your computer.

Before replacing a file, the server checks the project revision, validates the edit with Melt and creates a backup. Exports use a fixed snapshot, so later edits leave a running render untouched.

<details>
<summary>File format, recovery and export behavior</summary>

New projects use the Shotcut 26.8.1 / MLT 7.41.0 file format. The server preserves unknown XML and rejects ambiguous edits. Project updates, previews and renders use temporary files and atomic replacement.

Unless you already requested an export, the client confirms the destination, preset, range and overwrite behavior with you first.

[Transactions and recovery](docs/reference.md#transactional-safety) · [Rendering](docs/reference.md#rendering)

</details>

## Limitations

- Your local installation determines the available codecs, filters, fonts and quality analyzers.
- Some transitions, speed maps and timecodes are ambiguous. Changing the frame rate preserves recognized frame numbers, which can change the duration in seconds.
- The default configuration blocks network resources and unsafe consumer properties. Administrators can [restrict file access](docs/reference.md#configuration).

[See all limitations](docs/reference.md#limitations)

## Documentation

| Guide | What it covers |
| --- | --- |
| [Installation](docs/installation.md) | Requirements, client setup and readiness checks |
| [Migration to 2.x](docs/migration-v2.md) | Client requests, compact responses and error handling |
| [Workflows](docs/workflows.md) | Example prompts from the first cut to delivery |
| [Technical reference](docs/reference.md) | Capabilities, presets, configuration and [MCP tools](docs/reference.md#mcp-tools) |
| [Behavioral specification](docs/spec.md) | Contracts and compatibility |
| [Architecture](docs/architecture.md) | Module responsibilities and dependencies |

### MCP tools

The [tool catalog](docs/reference.md#mcp-tools) lists each command. Clients receive tool schemas at runtime, so you can describe most edits in plain language.

## Development

[Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [Issues](https://github.com/matrodrigs/shotcut-mcp/issues) · [Report a vulnerability privately](SECURITY.md)

## License

Released under the [MIT License](LICENSE). This independent community project has no affiliation with or endorsement from Shotcut or the MLT project. Shotcut is a trademark of its respective owner. MLT is an independent open-source multimedia framework. This repository contains no Shotcut or MLT source code.

The demo and sample projects use edited excerpts of [“Aphelion” by Scott Buckley](https://www.scottbuckley.com.au/library/aphelion/) under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

<sub>Created by <a href="https://github.com/matrodrigs">matrodrigs</a>.</sub>
