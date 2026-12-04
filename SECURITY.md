# Security Policy

## Supported versions

agentic-harness is a small personal project. Only the **latest release** (the
most recent `vX.Y.Z` tag on `main`) receives security fixes. Please upgrade to
it before reporting an issue.

| Version        | Supported |
|----------------|-----------|
| Latest release | Yes       |
| Anything older | No        |

## Reporting a vulnerability

Please **do not open a public issue** for security problems.

Report privately through GitHub's private vulnerability reporting:

1. Go to the repository's **Security** tab.
2. Click **Report a vulnerability**.
3. Describe the issue, the affected version, and steps to reproduce.

This is maintained on a best-effort basis, so there is no guaranteed response
time. I aim to acknowledge reports within a couple of weeks and will keep you
updated on any fix. Please allow a reasonable amount of time for a fix before
disclosing publicly.

## Safe use

The harness is designed to run code on your machine. Keep these points in mind:

- **Specs and `.env` are trusted code.** The harness launches a coding agent
  that reads your specs and edits files, and it runs the gate commands
  configured in `.env` (and any commands a spec asks for) in a shell. Only run
  it on specs and configuration you wrote or have reviewed.
- **Isolate untrusted repositories.** If you run the harness against a
  repository you do not fully trust, do it inside a container or VM.
- **Never use `bypassPermissions` outside a sandbox.** That permission mode
  lets the agent run any command without confirmation; only use it in a
  disposable, isolated environment.
- **Telemetry is local-only.** Run data is written to a local directory and is
  never uploaded. It can contain spec text, logs and diffs from your project.
  Disable it with `HARNESS_TELEMETRY=0`.
