# Security policy

## Reporting a vulnerability

Use GitHub's private security-advisory reporting for vulnerabilities that could expose files, execute unintended processes, escape configured roots, or overwrite user data. Do not include sensitive reproduction data in a public issue. Use ordinary GitHub issues for non-sensitive bugs.

## Assets and trust boundary

Shotcut MCP protects saved `.mlt`/XML projects, source-media paths, preview/render outputs, project backups, and durable render-job metadata. It is a local stdio server: the connected MCP client can request reads, writes, previews, process launches, and renders with the permissions of the operating-system user running the server.

The MCP client and administrator-provided executable paths are trusted to express user intent. Project/media contents, embedded resource paths, tool arguments, process output, and concurrent filesystem changes are untrusted. Shotcut GUI state is a separate writer and is not coordinated by the MCP lock.

## Threats and mitigations

| Threat | Mitigation |
| --- | --- |
| Path traversal or access outside the intended workspace | Canonical resolution for every user-controlled data path, with optional allowed roots and absolute-path enforcement |
| Network filesystem paths and embedded MLT resources | Denied by default for data paths and recognized MLT properties, including remote `file:` authorities and decoded UNC paths. Trusted executable discovery has its own policy. |
| Shell or argument injection | Shotcut, Melt, FFmpeg, and FFprobe run from argument lists without a shell |
| Unsafe render sidecars or multi-file consumers | Consumer properties use a single-file-safe allowlist unless an administrator opts in |
| Lost updates from concurrent writers | Revision checks, project locks, destination-absence checks for creation, post-validation revision recheck, and output identity recheck |
| Partial or invalid project replacement | Sibling temporary file, complete MLT validation, `fsync` where supported, isolated backup, and atomic replace |
| Overwriting existing output | Explicit overwrite authorization, protected temporary output, and atomic publication that refuses a competing file at a previously absent destination |
| Shared-producer mutation affecting unrelated clips | Clone a shared producer before a clip-local edit |
| Resource exhaustion | Bounded messages, projects, operation batches, workers, pending work, active durable renders, process output, logs, caches, searches, diffs, and managed previews |
| Corrupt or forged backup/job metadata | Canonical project identity, owned backup filenames, validated job shapes, and bounded logs/history |

JSON-RPC and tool errors provide bounded recovery information. The server withholds unexpected exception messages, which can contain local paths and private inputs.

Limits cover both complete payloads and incomplete process-output lines. Project candidates are checked before backup or replacement so the server cannot write a project it would refuse to reopen. See [configuration](docs/reference.md#configuration) for administrator-controlled limits and the [specification](docs/spec.md) for protocol and parsing contracts.

Media discovery checks canonical file paths before returning or probing them and skips directory symlinks and junctions. Managed audiovisual previews have duration, resolution, output-size, and timeout limits; successful previews replace only the server-owned review artifact for that project.

Inspection preserves the resource name stored in the XML and returns an unknown existence status for media outside the permitted roots. The server checks project resources before passing an MLT or XML project to Shotcut or Melt. Unreadable project XML stops the operation. Backup directories are checked before use, and a backup becomes available for recovery only after its contents have been flushed.

## Temporary files and delivery

Authorized SRT files are read as UTF-8 up to 2 MiB and embedded in the project. Captions may therefore appear in project snapshots, backups and full inspection responses. Source contact sheets are written to managed preview storage beside a selected source. Clients may receive these images directly. The server never reads an arbitrary user-selected output back for inline display.

FFprobe checks the staged output before promotion. The job records device, file ID, size and modification time for the media and a SHA-256 revision for the editable project. Replacing a file or losing either artifact invalidates verified delivery. The media signature detects ordinary replacements without hashing an entire video on every poll. It cannot establish cryptographic integrity against deliberate in-place changes preserving metadata.

Run `--check-client` only with a trusted launch command. It starts that executable locally and includes a bounded stderr excerpt in its diagnostic. Review the report before sharing it.

## Administrator hardening

- Set `SHOTCUT_MCP_ALLOWED_ROOTS` to the smallest practical set of project, media, and output roots.
- Set `SHOTCUT_MCP_REQUIRE_ABSOLUTE_PATHS=1` when relative paths are unnecessary.
- Keep `SHOTCUT_MCP_MAX_PROJECT_BYTES` only as high as required for the expected project scale.
- Size `SHOTCUT_MCP_MAX_ACTIVE_RENDERS` for the host's capacity; the default is two active jobs across servers sharing the same user's render-job store.
- Keep `SHOTCUT_MCP_ALLOW_NETWORK_RESOURCES` and `SHOTCUT_MCP_ALLOW_UNSAFE_CONSUMER_PROPERTIES` disabled unless the added behavior was reviewed.
- Configure explicit trusted executable paths in controlled environments and restrict who can change the server process environment.
- Run the MCP as a non-administrator user with only the filesystem permissions it requires.
- Keep projects out of simultaneous Shotcut GUI and MCP editing; save/close GUI edits first.
- Review backups and durable render state using the public tools rather than editing their private stores manually.

## Residual risk

An authorized local client can intentionally modify or render any file allowed by the operating system and configured root policy. Tool results, metadata, and managed preview images are sent to that client, whose own processing and upload policies apply. External media decoders and the installed Shotcut/MLT/FFmpeg stack process untrusted media outside this Python package. Atomic writes protect saved filesystem state, but they cannot preserve unsaved Shotcut GUI edits or prevent another unrelated application from changing source media during a long-running render.
