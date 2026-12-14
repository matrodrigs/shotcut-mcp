# Installation

[Shotcut MCP](../README.md) · [Workflow and examples](workflows.md) · [Technical reference](reference.md)

Install a local Shotcut MCP server and connect it to your preferred MCP client.

> **MCPB package:** compatible clients can install the [latest packaged release](https://github.com/matrodrigs/shotcut-mcp/releases/latest).

## Requirements

- Python 3.10 or newer
- Shotcut, preferably 26.11.15 with bundled MLT 7.43.0
- Codex CLI, Claude Code, or another MCP client that supports local stdio servers

The project serialization baseline and tested runtime pairs evolve independently:

| Coverage | Versions and scope |
| --- | --- |
| New project baseline | Shotcut 26.8.1 / MLT 7.41.0 (7.41.x family); existing projects retain their metadata |
| Ordinary tests | Windows, macOS, and Linux with Python 3.10 and 3.14 |
| Real rendering integration | Windows with Python 3.10 on Shotcut 26.8.1 / MLT 7.41.0 and Shotcut 26.11.15 / MLT 7.43.0, including the extracted MCPB over stdio |
| Client GUI installation | Not exercised by the automated rendering suite |

The [CI workflow](../.github/workflows/shotcut-integration.yml) exercises these versions; it does not certify every filter, encoder, GPU, or client installation.

After an upgrade, run `shotcut_doctor`: an `untested` result is a version warning, so continue normal project validation and previews. For `failed`, follow the recovery guidance in `issues`. See the [diagnostic contract](spec.md#compatibility-boundary) for field details.

## Choose your client

| Client | Setup |
| --- | --- |
| [Codex](#codex) | Plugin or [manual setup](#manual-codex-setup) |
| [Claude Code](#claude-code) | Plugin marketplace |
| [Claude Desktop / MCPB](#claude-desktop-and-mcpb) | Packaged extension |
| [Other MCP clients](#other-mcp-clients) | Standard MCP `stdio` |

## Codex

Use one setup method. If you already registered a server named `shotcut` manually, Codex can prioritize that registration over the plugin. [Check your existing connection](#verify-the-installation) before installing another copy.

### Install the plugin

With Git and the Codex CLI installed, confirm that `python --version` reports Python 3.10 or newer. If only `py -3` or `python3` works, or your CLI lacks `codex plugin`, use [manual setup](#manual-codex-setup).

Run both commands in a terminal. The sparse checkout includes the marketplace and plugin files, scripts and server code. It skips the website and video assets.

```bash
codex plugin marketplace add matrodrigs/shotcut-mcp --sparse .claude-plugin --sparse .codex-plugin --sparse scripts --sparse shotcut_mcp
codex plugin add shotcut-mcp@matrodrigs
```

Open a new chat and [check your connection](#verify-the-installation). To refresh the marketplace, run `codex plugin marketplace upgrade matrodrigs`, then run `codex plugin add shotcut-mcp@matrodrigs` again and check the active version.

### Manual Codex setup

For a new installation, use the [lightweight checkout](#source-checkout). If you already have the repository, open its root folder in a terminal.

Run the block for your platform. It registers the server with Codex CLI only after checking Shotcut and testing the exact Python command over MCP stdio.

**Windows PowerShell**

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $server = (Resolve-Path -LiteralPath .\scripts\shotcut_mcp_server.py).Path
    $pythonExe = py -3 -c "import sys; print(sys.executable)"
    if ($LASTEXITCODE -ne 0 -or -not $pythonExe) { throw 'Check Python 3.10+.' }
    & $pythonExe $server --human --check
    if ($LASTEXITCODE -ne 0) { throw 'Fix the runtime before registration.' }
    & $pythonExe $server --human --check-client -- $pythonExe $server
    if ($LASTEXITCODE -ne 0) { throw 'Fix the connection before registration.' }
    codex mcp add shotcut -- $pythonExe $server
}
```

**macOS or Linux**

```bash
(
    set -e
    server="$PWD/scripts/shotcut_mcp_server.py"
    python_exe=$(python3 -c 'import sys; print(sys.executable)')
    "$python_exe" "$server" --human --check
    "$python_exe" "$server" --human --check-client -- "$python_exe" "$server"
    codex mcp add shotcut -- "$python_exe" "$server"
)
```

Use a Python 3.10+ executable. If `py` is unavailable or selects an older installation, use the interpreter's absolute path as described under [Python discovery](#python-discovery-on-windows).

## Claude Code

Run these commands inside Claude Code. No repository clone is required.

```text
/plugin marketplace add matrodrigs/shotcut-mcp
/plugin install shotcut-mcp@matrodrigs
```

Run `/reload-plugins` to activate the plugin and `/mcp` to check that Shotcut is connected. The plugin uses `${CLAUDE_PLUGIN_ROOT}` to find the server from any workspace. The client must be able to run Python 3.10+ as `python`. If only `py` or `python3` works, use the manual registration below with that interpreter.

<details>
<summary>Manual stdio registration</summary>

Run the block for your platform from the root of your [source checkout](#source-checkout). Both runtime and connection checks must succeed before the client command runs.

**Windows PowerShell**

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $server = (Resolve-Path -LiteralPath .\scripts\shotcut_mcp_server.py).Path
    $pythonExe = py -3 -c "import sys; print(sys.executable)"
    if ($LASTEXITCODE -ne 0 -or -not $pythonExe) { throw 'Check Python 3.10+.' }
    & $pythonExe $server --human --check
    if ($LASTEXITCODE -ne 0) { throw 'Fix the runtime before registration.' }
    & $pythonExe $server --human --check-client -- $pythonExe $server
    if ($LASTEXITCODE -ne 0) { throw 'Fix the connection before registration.' }
    claude mcp add --transport stdio --scope user shotcut -- $pythonExe $server
}
```

**macOS or Linux**

```bash
(
    set -e
    server="$PWD/scripts/shotcut_mcp_server.py"
    python_exe=$(python3 -c 'import sys; print(sys.executable)')
    "$python_exe" "$server" --human --check
    "$python_exe" "$server" --human --check-client -- "$python_exe" "$server"
    claude mcp add --transport stdio --scope user shotcut -- "$python_exe" "$server"
)
```

From a source checkout, Claude Code can also use the checked-in `.mcp.json` as project-scoped configuration when it is started from the repository root. Review and approve the server when prompted.

</details>

## Claude Desktop and MCPB

Install Python and Shotcut first. The MCPB contains this server; it does not bundle Python or Shotcut. On Windows, `python --version` must find a supported Python; on macOS, use `python3 --version`. If Windows opens the Microsoft Store, follow [Python discovery](#python-discovery-on-windows) before installing. No repository clone or `pip install` is needed for this route.

1. Use [Download .mcpb](https://matrodrigs.github.io/shotcut-mcp/#setup-desktop) or choose `shotcut-mcp-X.Y.Z.mcpb` from the [latest release](https://github.com/matrodrigs/shotcut-mcp/releases/latest).
2. In Claude Desktop, open **Settings → Desktop app** and click **Manage** beside **Extensions**. Some versions show **Extensions** directly in Settings.
3. Choose **Advanced settings → Install Extension…**, select the file and enable Shotcut MCP. Then [check your connection](#verify-the-installation).

These controls follow the [official Claude Desktop extension guide](https://support.claude.com/en/articles/10949351-getting-started-with-local-mcp-servers-on-claude-desktop). Organizations can restrict custom extensions; use the administrator's deployment route when the installation control is unavailable. Other MCPB clients provide their own package installer.

To update a manually installed package, download the new MCPB and install it through the same extension settings. Check the installed version in that panel and reconnect before running the readiness check. Updating a source checkout does not update an installed MCPB.

## Other MCP clients

Run both [installation checks](#check-a-source-checkout) from a [source checkout](#source-checkout) before configuring a local `stdio` server.

| Setting | Value |
| --- | --- |
| Name | `shotcut` |
| Command | Python path printed as `Command` after both checks pass |
| Argument | Server path printed as `Argument` |

Restart the MCP client or open a new task after registration.

## Source checkout

If you already have a checkout, open its root folder and skip the clone steps. For a new installation, choose a folder that does not already contain `shotcut-mcp`. Run each command only if the previous one succeeded. Git gets the latest server and scripts without the website or demo media. No `pip install` is required.

```bash
git clone --depth 1 --filter=blob:none --sparse https://github.com/matrodrigs/shotcut-mcp.git
git -C shotcut-mcp sparse-checkout set scripts shotcut_mcp
cd shotcut-mcp
```

Keep this folder in place after [connecting your client](#choose-your-client). The lightweight checkout omits the guides and sample project. Use the [online README](https://github.com/matrodrigs/shotcut-mcp#readme) to access them.

To update, run `git pull --ff-only` inside the folder and reconnect the client. Installed MCPB packages [update separately](#claude-desktop-and-mcpb).

For development or if your Git version lacks sparse checkout, use `git clone https://github.com/matrodrigs/shotcut-mcp.git` for a full checkout instead.

## Verify the installation

After connecting your client, open a new chat and ask your assistant.

> Run shotcut_status and shotcut_doctor. Tell me if I’m ready to edit and how to fix any failed checks.

If the checks pass, [create your first title](../README.md#3-create-your-first-title) without downloading any media. For a failed check, see [troubleshooting](#troubleshooting-and-recovery).

### Check a source checkout

Run the block for your platform from the repository root. Manual setup for Codex and Claude Code already includes these checks. Keep `--human` for a short summary, or omit it for the full JSON report or an older checkout that lacks the option. Both formats use the same exit codes.

**Windows PowerShell**

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $server = (Resolve-Path -LiteralPath .\scripts\shotcut_mcp_server.py).Path
    $pythonExe = py -3 -c "import sys; print(sys.executable)"
    if ($LASTEXITCODE -ne 0 -or -not $pythonExe) { throw 'Check Python 3.10+.' }
    & $pythonExe $server --human --check
    if ($LASTEXITCODE -ne 0) { throw 'Fix the runtime before registration.' }
    & $pythonExe $server --human --check-client -- $pythonExe $server
    if ($LASTEXITCODE -ne 0) { throw 'Fix the connection before registration.' }
    Write-Output "Command = $pythonExe"
    Write-Output "Argument = $server"
}
```

**macOS or Linux**

```bash
(
    set -e
    server="$PWD/scripts/shotcut_mcp_server.py"
    python_exe=$(python3 -c 'import sys; print(sys.executable)')
    "$python_exe" "$server" --human --check
    "$python_exe" "$server" --human --check-client -- "$python_exe" "$server"
    printf 'Command = %s\nArgument = %s\n' "$python_exe" "$server"
)
```

The `--check` JSON report includes the Python executable, version, detected media tools, diagnostic results and active path policy. Exit code `0` means `runtime_ready` is true. An untested version warning alone does not prevent registration.

The `--check-client` JSON report identifies the client working directory (`cwd`), executable, child exit code and the last 4 KiB of stderr. Compare `server_version` with the release you installed to catch a stale registration. Exit code `0` means the server negotiated MCP, returned the tool catalog and shut down cleanly. Register the verified executable and server path without either check flag.

If a client reports a closed connection, reproduce its command and arguments after `--`. Run the check from that client's working directory or specify it with `--cwd`. For example, this PowerShell command tests whether a registration using bare `python` can launch from the checkout.

```powershell
py -3 scripts/shotcut_mcp_server.py --check-client --cwd (Get-Location).Path -- python ./scripts/shotcut_mcp_server.py
```

The check inherits the terminal environment. If it fails, inspect `stage` and `stderr`. A failure at `launch`, `initialize` or `tools/list` identifies where the connection stopped. At `shutdown` the catalog loaded but the server failed to exit cleanly. Check `exit_code` and the last diagnostic lines before registering it. A WindowsApps alias with exit code `9009` usually means the client needs a different Python path. For macOS or Linux, use `python3` and pass the client's actual command after `--`.

The readiness check runs the version commands for Shotcut, Melt, FFprobe, and FFmpeg. If one fails, inspect its path and error in the JSON report.

`shotcut_status` reports executable paths and versions. `shotcut_doctor` diagnoses the Shotcut/MLT pair, repository startup, RNNoise, and optional FFmpeg analyzers.

## Python discovery on Windows

The `python` command can point to a Microsoft Store alias even when Python is installed. Check the interpreter independently in PowerShell:

```powershell
Get-Command python, py -ErrorAction SilentlyContinue
py -3 -c "import sys; print(sys.version); print(sys.executable)"
```

If `py` finds Python 3.10+, use the printed executable path in manual MCP registration. If only an absolute Python path works, use it to obtain `sys.executable` in the PowerShell blocks above instead of invoking `py -3`.

If neither command works, locate or install Python 3.10+ for the same Windows user who runs the MCP client. The MCPB and the Codex and Claude Code plugins launch `python` on Windows. If `python --version` fails, correct `PATH` or the Windows **App execution aliases**, then restart the MCP client. An unavailable `python` alias alone does not mean that Python is absent.

## Troubleshooting and recovery

| Symptom | Next step |
| --- | --- |
| Extension cannot start | Check [Python discovery](#python-discovery-on-windows) and the extension logs in Claude Desktop's Extensions settings; confirm that the latest MCPB is installed |
| Melt, FFmpeg, or FFprobe missing | Run `shotcut_doctor`; configure the corresponding executable path from the [configuration reference](reference.md#configuration) |
| Background render fails at startup | Inspect `render_status` for its structured error and bounded `log_tail`; these are worker diagnostics, separate from client startup logs |
| Render capacity reached | Use `list_render_jobs` to find active jobs; wait for completion or cancel an unwanted job before retrying |
| Project revision conflict | Run `inspect_project` again and reconsider the edit against the current revision |
| Missing media | Run `diagnose_missing_media`, review candidates, then explicitly relink the intended source |
| Speed map has unknown source bounds | Recover the original clip from a backup or reinsert the source before replacing the map; see [limitations](reference.md#limitations) |

Continue with the [editing workflow and example prompts](workflows.md). For custom executable paths or access policies, see [configuration](reference.md#configuration).
