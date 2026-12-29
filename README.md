# superwhisper-miniskydive

[![CI](https://github.com/test-dev-qq/superwhisper-miniskydive/actions/workflows/ci.yml/badge.svg)](https://github.com/test-dev-qq/superwhisper-miniskydive/actions/workflows/ci.yml)

Voice integration between [Superwhisper](https://superwhisper.com) and [MiniSkydive](https://github.com/MiG-NJU/MiniSkydive) for macOS.

Speak a task, MiniSkydive performs it on your Mac, and Superwhisper shows the result and lets you reply by voice. The same conversation continues with follow-up instructions.

> **Independent community integration.** This project is not affiliated with, sponsored by, or endorsed by Superwhisper or MiniSkydive. It is not an official Superwhisper plugin or a MiniSkydive feature. See [Known limitations](#known-limitations) and [Verification status](#verification-status).

## Features

- Direct Superwhisper-to-MiniSkydive voice bridge: no Claude Code, Codex, OpenCode, or other intermediate agent.
- Uses MiniSkydive's existing local vision model and desktop automation. The bridge adds no AI provider, speech model, or API key.
- Result window in Superwhisper with a summary and full text; reply by voice or type a follow-up.
- Follow-ups keep the MiniSkydive session context instead of starting a new conversation.
- Explicit initial activation: a Superwhisper interaction window is opened only when you run `swms ask`.
- Explicit consent for real desktop actions: `swms ask` requires `--allow-desktop-actions` when MiniSkydive is not in dry-run mode.
- Cancellation through `swms cancel`, a macOS Shortcut, Ctrl+C, or SIGTERM. MiniSkydive's own Esc/Drive controls are left untouched.
- Text-only interaction. No TTS or additional audio service is enabled.
- Diagnostic command `swms doctor`; isolated session per voice conversation; no background daemon, LaunchAgent, or telemetry.
- Python standard library only (3.9+), MIT licensed.

## How it works

```mermaid
flowchart LR
    U[User] -->|voice| SW[Superwhisper interaction window]
    SW -->|transcript via local response file| B[swms local bridge]
    B -->|task text, HTTP 127.0.0.1| MS[MiniSkydive local API]
    MS -->|screenshots and actions| D[Configured vision model and desktop]
    MS -->|session events, WebSocket 127.0.0.1| B
    B -->|result and summary via local agent inbox| SW
    SW -->|spoken or typed follow-up| B
```

1. You run `swms ask` (from a terminal or a macOS Shortcut bound to a keyboard shortcut).
2. The bridge checks both applications, MiniSkydive's local API, and the real-action consent flag.
3. It opens an explicit Superwhisper interaction window. Superwhisper performs speech recognition and writes your transcript to a response file.
4. The bridge sends that text to `http://127.0.0.1:8790/v1/input/text` with `wait: false` in a fresh MiniSkydive API session.
5. It subscribes to MiniSkydive's local event stream, waits for the task to finish, and extracts MiniSkydive's user-facing reply.
6. The result is shown in a Superwhisper interaction window. A spoken or typed follow-up is sent to the same MiniSkydive session.
7. Dismissing the window, timing out, or cancelling ends the loop. The bridge stops the active MiniSkydive task (if any) and deletes its own API session.

### What runs where

- **Superwhisper** owns speech recognition and the interaction window. This project does not start, stop, or configure Superwhisper's recording automatically, and does not read its history, recordings, clipboard, or unrelated dictations.
- **MiniSkydive** owns visual understanding, planning, screenshots, mouse/keyboard automation, and the model configuration. The bridge talks only to MiniSkydive's local HTTP and WebSocket server on loopback.
- **swms** is a short-lived local process. It sends text, waits for events, stores a small PID/session registry while a task is active, and shows MiniSkydive's result back in Superwhisper. It does not handle audio or screenshots.

### Relation to official Superwhisper coding-agent integrations

Superwhisper's official Claude Code, Codex, OpenCode, Pi, Grok, and DeepSeek Harness integrations use a local agent inbox (`~/Library/Application Support/superwhisper/agent/inbox`) plus response files and the `superwhisper://agent-*` deep links. This project uses the same local mechanism, with its own agent id `miniskydive`.

There is no supported way to register an arbitrary third-party agent in Superwhisper. Therefore:

- MiniSkydive is **not** listed under **Settings → Advanced → Agents** in Superwhisper.
- The bridge never masquerades as Claude Code, Codex, OpenCode, Pi, Grok, or DeepSeek Harness.
- This is an independent use of the local protocol, not an officially supported Superwhisper feature. It may break if Superwhisper changes that protocol.
- The initial task prompt is presented through the same interaction window with status `completed`, because official integrations are agent-initiated and do not expose a separate start-a-new-task API.

MiniSkydive side: the bridge uses an isolated API session, not the desktop app's WebSocket UI session. The app's Drive-mode toggle, floating-bar task list, HUD, TTS, and Esc stop apply to the app's own session and do **not** control API sessions. `swms ask` therefore requires explicit consent for real actions, and `swms cancel` is the supported interrupt path. See [Privacy and data flow](#privacy-and-data-flow) and [Known limitations](#known-limitations).

## Requirements

- macOS 14 or newer. Apple Silicon is the primary target; Intel is untested.
- [Superwhisper](https://superwhisper.com/download) for macOS with agent-integration support. The official agent integrations state Superwhisper 2.13 or later; this bridge was developed and inspected against **Superwhisper 3.2.2**, and newer releases are recommended.
- [MiniSkydive](https://github.com/MiG-NJU/MiniSkydive/releases) for macOS, **v0.2.0 or newer**. Developed against v0.2.0 and the current main branch. Its local API on `127.0.0.1:8790` must be running.
- MiniSkydive must have a vision model configured and its normal macOS permissions granted: Screen Recording, Accessibility, and Microphone for its own voice UI where used. Superwhisper needs its standard Microphone and Accessibility permissions for dictation. The integration adds no permissions of its own and never grants them automatically.
- Python 3.9 or newer using only the standard library. On a Mac without `python3`, install the Xcode Command Line Tools (`xcode-select --install`).
- No additional AI account, API key, ASR service, or TTS service is required by this project.

## Installation

```bash
git clone https://github.com/test-dev-qq/superwhisper-miniskydive.git
cd superwhisper-miniskydive
./install.sh
```

Or as one command:

```bash
git clone https://github.com/test-dev-qq/superwhisper-miniskydive.git && cd superwhisper-miniskydive && ./install.sh
```

The installer:

- copies the package to `~/Library/Application Support/SuperwhisperMiniSkydive`;
- creates the `swms` command in `~/.local/bin`;
- refuses to overwrite an unrelated `swms` or a non-empty directory without its install marker;
- installs no LaunchAgent and starts no background service;
- does not use `sudo` and does not change Superwhisper, MiniSkydive, Gatekeeper, or TCC settings.

If `swms` is not found, add `~/.local/bin` to your shell path (for example, add the following line to `~/.zprofile`):

```sh
export PATH="$HOME/.local/bin:$PATH"
```

Then:

```bash
open -a Superwhisper
open -a MiniSkydive
swms doctor
```

`swms doctor` reports whether Superwhisper is installed, whether MiniSkydive's local API is reachable, and which health warnings need attention. Complete the Mac permission prompts for Superwhisper and MiniSkydive first. The bridge itself does not request Screen Recording, Accessibility, Microphone, or Automation permission.

Before relying on real desktop actions, run the [manual verification checklist](#manual-verification-checklist-on-the-mac).

## Configuration

No configuration file is required. The defaults use the standard application paths and MiniSkydive port.

### Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `SWMS_MINISKYDIVE_URL` | `http://127.0.0.1:8790` | MiniSkydive local API. Must be a numeric loopback URL (`127.0.0.1` or `::1`) over HTTP. |
| `SWMS_SUPERWHISPER_APP` | `/Applications/superwhisper.app` | Superwhisper application bundle. `~/Applications/superwhisper.app` is also checked. |
| `SUPERWHISPER_SCHEME` | `superwhisper` | URL scheme for the wake deep link. Use `superwhisper-debug` for debug builds only. |
| `SWMS_CAPTURE_TIMEOUT` | `300` | Seconds to wait for the initial spoken command. |
| `SWMS_TASK_TIMEOUT` | `1800` | Seconds to wait for MiniSkydive to finish one task before stopping it. |
| `SWMS_FOLLOWUP_TIMEOUT` | `1800` | Seconds to wait for a spoken/typed follow-up window. |

Development/test overrides: `SWMS_INBOX_DIR`, `SWMS_TMP_DIR`, `SWMS_STATE_DIR`, and `SWMS_OPEN_BIN`. These exist so automated tests can use temporary paths and a fake opener; ordinary installs should leave them unset.

### CLI options

- `swms ask --allow-desktop-actions` grants consent for MiniSkydive's API session to perform real desktop actions. Without it, `swms ask` refuses when MiniSkydive reports `dry_run: false`. If MiniSkydive is already in dry-run mode, no flag is needed and the bridge announces simulated mode.
- `--text COMMAND` is an explicit diagnostic fallback: it skips the initial voice window and uses COMMAND as the first task, then shows results and accepts follow-ups normally. It still requires the Superwhisper app, preflight checks, and the real-action consent flag. Because COMMAND is a command-line argument, it may appear in process listings or shell history; use this only for testing.
- `--capture-timeout`, `--task-timeout`, and `--followup-timeout` override the corresponding environment values for one run.
- `swms cancel` takes no options and stops the active tasks owned by this bridge.
- `swms --version` prints the bridge version.

The consent flag is required because API sessions are separate from MiniSkydive's desktop UI session and ignore its Drive-mode toggle and Esc stop. It is a one-time setting in a macOS Shortcut, not a per-command confirmation.

### MiniSkydive settings

- Configure the vision model, endpoint, and API token in MiniSkydive itself via **Settings → API & Model** or its existing configuration. The bridge does not read the API token and never calls MiniSkydive's configuration endpoints; `/health` returns model and endpoint metadata, and `swms doctor` prints the model and dialect.
- Keep the local brain on `127.0.0.1`. Do not expose it to a network; it has no login.
- For real actions, MiniSkydive's backend Python process must be allowed to capture the screen and inject input. `swms doctor` prints the backend's own permission report and warnings.
- Keep MiniSkydive open while using the bridge. Closing it stops the local API and ends the voice loop.

### Superwhisper settings

No Superwhisper configuration change is required. Your normal Superwhisper dictation shortcut (for example Option-Space) is used while the interaction window is focused. Do not install anything under Superwhisper's Agents settings for this project.

## Keyboard shortcut (macOS Shortcuts)

`swms` has no built-in global hotkey. Bind it with a macOS Shortcut, which keeps the integration free of a daemon and of extra accessibility permissions:

1. Open **Shortcuts** and create a new shortcut.
2. Add the **Run Shell Script** action and set the shell to `/bin/zsh`.
3. Enter:

   ```sh
   "$HOME/.local/bin/swms" ask --allow-desktop-actions
   ```

4. Name the shortcut (for example **MiniSkydive Voice**) and assign a keyboard shortcut in **Shortcut Details → Add Keyboard Shortcut**.
5. Optionally create a second shortcut named **MiniSkydive Cancel** with:

   ```sh
   "$HOME/.local/bin/swms" cancel
   ```

   and bind a separate key combination.

macOS may ask once whether the shortcut may run shell scripts. Allow it. The bridge does not modify Shortcuts, shell profiles, or macOS security settings for you. If your dictation has to be triggered separately, put your normal Superwhisper dictation shortcut next to the one that starts `swms ask`; see [Known limitations](#known-limitations).

## Usage

Start both applications, then:

```bash
swms doctor
swms ask --allow-desktop-actions
```

An explicit Superwhisper interaction window opens. Focus it, press your Superwhisper dictation shortcut (or type your command), and send it. The command is sent to MiniSkydive; MiniSkydive's actions are visible on the desktop as usual.

For a first test of the MiniSkydive and result-window path without the initial voice window, use the explicit diagnostic fallback:

```bash
swms ask --allow-desktop-actions --text "Open Safari and go to example.com"
```

Voice follow-up windows still work normally with this fallback, but the initial voice path should be tested separately from Terminal before relying on it from a Shortcut.

When MiniSkydive finishes, a second Superwhisper window shows the result. Reply by voice or type a follow-up. The bridge sends it to the same MiniSkydive session. Dismiss the window to finish; the bridge cleans up its own session and exits.

Examples:

- **Start a task:** say *“Open Safari, go to GitHub, and find the latest MiniSkydive release.”*
- **Follow up:** reply *“Now open the release notes.”* MiniSkydive continues with the existing conversation context.
- **Clarify:** if the result contains a question, reply with the answer or correction by voice or text; it becomes the next instruction in the same session.
- **Stop:** run `swms cancel` (or the cancel shortcut) while a task is running. In a terminal you can also press Ctrl+C. The window can be dismissed to end the conversation when no task is running.
- **Text only:** type into the interaction window instead of speaking. The bridge does not enable TTS or any spoken AI response.
- **Use the terminal for diagnosis:** run `swms ask` in Terminal the first time so that errors and warnings are visible. Running from Shortcuts hides the terminal output.

### Outcome messages

- **Completed:** MiniSkydive's last spoken reply is shown; if it produced no reply, its completion summary is shown; otherwise a neutral completion message appears.
- **Paused or step limit:** a short note invites you to reply and continue the session instead of presenting it as success.
- **Error:** a short, filtered error summary is shown when it is safe; raw planning text, action arguments, and stack traces are not shown.
- **Cancelled:** no result window is created. The loop ends, and the active task is stopped.

The result shown is MiniSkydive's user-facing message, not raw screenshots, action arguments, or hidden reasoning. Summaries are limited to about 200 characters; the full message is in the interaction window.

### What happens to the MiniSkydive session?

Each `swms ask` run creates a fresh isolated MiniSkydive API session for that conversation and deletes it when the voice loop ends. Follow-ups in the same window reuse it. This keeps unrelated conversations separate and avoids leaving API runtimes behind. MiniSkydive may still store its own task history and screenshots according to its own configuration; the bridge does not delete those files.

## Privacy and data flow

The bridge is intentionally narrow and local:

- **No audio or screenshots cross the bridge.** Superwhisper handles speech recognition; MiniSkydive captures the screen and sends it to the vision model configured inside MiniSkydive. `swms` only exchanges text and task metadata over loopback.
- **Sent to MiniSkydive:** the transcribed task or follow-up text, the generated session id, and a small amount of protocol metadata. The bridge calls only `/v1/input/text`, `/v1/control/stop`, `/health`, `/v1/stream`, and `/v1/sessions/{id}` (DELETE). It never calls `/v1/config` or `/v1/shutdown`.
- **Sent to Superwhisper:** MiniSkydive's user-facing reply text, a short summary, the session id, and paths to this prompt's temporary message/response files. The initial prompt message also contains usage instructions.
- **Read from Superwhisper:** only the response file this bridge requested, plus the application bundle version and whether the process is running. The bridge does not read Superwhisper history, recordings, clipboard, microphone, or unrelated dictations, and does not use Superwhisper's CLI or database.
- **No content in logs or state:** status messages contain no transcript or result text. The active-task registry stores only session id, PID, loopback URL, and a timestamp while a task is running. Bridge-created message, inbox-update, and state files are owner-only. The bridge removes its message file, its inbox update (if not already consumed), and the response file after each prompt; the response file itself is written by Superwhisper. On a timeout/error a best-effort dismiss payload is sent, which may remain in the inbox if Superwhisper is not running.
- **No telemetry:** no analytics, remote logging, cloud storage, package update check, or network request leaves the machine from the bridge.
- **No automatic approvals:** the bridge cannot approve permissions or sensitive actions and does not implement MiniSkydive's bypass behavior. It does not alter MiniSkydive's checks, permissions, model, or configuration.

### What the two applications do with data

This is important for evaluating privacy:

- **Superwhisper** performs speech recognition and may use cloud models or AI processing according to your Superwhisper settings. The prompt/result text is delivered to Superwhisper and may be retained in its local agent session store or history according to its settings.
- **MiniSkydive** sends screenshots and task text to the vision model you configured in MiniSkydive, which may be a cloud provider or a self-hosted endpoint. It also stores task text, action history, and screen frames in its local `runs/` history and can run its configured shell tool. MiniSkydive's permissions and safety behavior remain its own.
- **The workflow is not necessarily offline.** It is offline only if the providers you configured in both applications are local. The bridge itself never contacts a provider.

Do not dictate passwords, one-time codes, or other secrets unless you are comfortable with both applications' retention and provider policies. See MiniSkydive's own documentation and privacy issue tracker for its history and logging behavior.

### Local security

- MiniSkydive endpoints are accepted only on numeric loopback addresses (`127.0.0.1` or `::1`) over HTTP. `localhost` names, redirects, credentials, proxies, paths, queries, and non-loopback hosts are rejected.
- Superwhisper's inbox is written atomically with owner-only files. Message/response files use fresh, unpredictable names; response files are opened without following symlinks and checked for owner, regular-file type, and size.
- The bridge never interpolates a transcription into a shell, AppleScript, or command line. Task text is sent only as UTF-8 JSON. Very long or empty transcriptions are rejected.
- No task is retried automatically after an ambiguous submission, preventing duplicate desktop actions. A WebSocket loss or task timeout triggers a stop of the bridge's own MiniSkydive session.
- `swms cancel` stops only sessions recorded by this bridge in its user-private state directory. It does not stop arbitrary MiniSkydive sessions.
- `swms ask` requires `--allow-desktop-actions` before running real desktop actions. This is deliberate: MiniSkydive API sessions are separate from the app's Drive toggle and Esc stop.

## Compatibility and development baselines

| Component | Baseline used during development |
| --- | --- |
| Superwhisper for macOS | App bundle **3.2.2** (protocol inspected from the bundle and official integrations). |
| MiniSkydive | Release **v0.2.0** (`60a772b9879dafa553ead74ff1cd19eb12b4df34`) and main **f64c0325d63e551028caa061f39ce9ee43fbe7ef**. |
| Official Superwhisper integration references | `superwhisper-claude-code` b4d0983, `superwhisper-codex` e2a9a6d, `opencode-superwhisper` 47fd4e8, `superwhisper-dsh` 28a1752, `pi-superwhisper` cd7fc9a, `superwhisper-grok` 0219ab8. |
| Supported Python | 3.9+ using only the standard library (CI tests 3.9 and 3.12; macOS CI 3.12). |

These upstream interfaces are independent projects and can change. Re-run the development tests and the manual verification checklist after updating Superwhisper or MiniSkydive.

## Troubleshooting

Run `swms doctor` first. It verifies the app paths, the local API, and MiniSkydive's own health report without opening a voice window or changing state.

- **`swms` not found:** add `$HOME/.local/bin` to your PATH, or run `~/.local/bin/swms` directly.
- **Python not found / too old:** install Xcode Command Line Tools with `xcode-select --install`; the bridge requires Python 3.9+.
- **Superwhisper not found:** install it in `/Applications` or set `SWMS_SUPERWHISPER_APP` to the app bundle path.
- **MiniSkydive API unreachable:** open MiniSkydive, confirm it is connected, and ensure its local brain is on `127.0.0.1:8790`. The bridge does not start MiniSkydive for you.
- **`swms ask` refuses with a real-actions message:** MiniSkydive reports `dry_run: false`. Re-run with `--allow-desktop-actions` after reading [Privacy and data flow](#privacy-and-data-flow).
- **Task is simulated:** MiniSkydive reports `dry_run: true`. The bridge announces this and does not require the consent flag. Change MiniSkydive's own configuration if you want real actions.
- **No screen content or actions fail:** grant MiniSkydive **Screen Recording** and **Accessibility** in System Settings → Privacy & Security, then restart MiniSkydive and check `swms doctor`. The API session uses MiniSkydive's backend Python runtime; if the backend permission report remains false even though the app has permissions, the bridge cannot grant them. This is a known item to verify on each macOS build; use MiniSkydive's own UI for those actions or report the upstream issue.
- **Keyboard shortcut does nothing:** run the same command in Terminal to see the error. Shortcuts hide stdout/stderr. Ensure the Run Shell Script action is allowed to run.
- **Superwhisper interaction window does not open:** confirm Superwhisper is installed and running, check `swms doctor`, and try increasing `--capture-timeout` while testing. A timeout is reported in Terminal (not visible from Shortcuts).
- **Window opens but does not start recording:** focus the Superwhisper window and press your Superwhisper dictation shortcut; you can also type. This is a Superwhisper interaction-window behavior outside the bridge.
- **Window closes immediately:** the bridge treats an empty response as a dismissal. If this happens without you dismissing it, check your Superwhisper version and try again; the bridge does not replay the command automatically.
- **Esc does not stop the task:** MiniSkydive's app-level Esc and Drive controls do not apply to API sessions. Run `swms cancel` or use the cancel shortcut. Ctrl+C in Terminal also stops the task and cleans up.
- **MiniSkydive not shown in Superwhisper's Agents settings:** expected. It is not an officially registered agent. See [Relation to official Superwhisper coding-agent integrations](#relation-to-official-superwhisper-coding-agent-integrations).
- **A voice loop was killed abruptly:** its active-state file remains until cleanup. `swms cancel` uses that file to stop the recorded MiniSkydive session even if the bridge process is gone, then removes the stale entry.
- **No terminal output from a Shortcut:** run `swms ask` in Terminal for diagnostics.

## Manual verification checklist on the Mac

The automated suite cannot exercise macOS speech capture, Superwhisper's window rendering, MiniSkydive's TCC permissions, or a live vision model. Complete this checklist after installing. Use harmless commands and be ready to run `swms cancel`.

- [ ] **1. Superwhisper is available.** `swms doctor` finds the application and shows a version and running state. Targeting the Superwhisper app with a keyboard shortcut still works as before.
- [ ] **2. MiniSkydive is available.** MiniSkydive is open, connected, and reachable at `http://127.0.0.1:8790`. `swms doctor` shows the backend state, model, `dry_run`, screen/accessibility permissions, and no blocking warnings. Keep a harmless test command ready.
- [ ] **3. A voice command reaches MiniSkydive.** Run `swms ask --allow-desktop-actions` in Terminal. The Superwhisper interaction window appears, focus it, use your Superwhisper dictation shortcut (or type), and send a harmless command such as “Open Safari and go to example.com.” Confirm the transcript appears in the window before sending; no unrelated dictation is included.
- [ ] **4. MiniSkydive executes the task.** Safari opens and navigates to the requested page. Confirm MiniSkydive's own UI/API session performed the action (the API session may not appear in the desktop app's floating-bar task list).
- [ ] **5. The result is displayed.** A Superwhisper interaction window shows a concise summary and the full user-facing result. No raw action arguments, hidden planning, or stack trace are shown. The terminal reports completion without printing the transcript or result.
- [ ] **6. A follow-up command works.** Say or type “Now open the release notes” (or another sequential instruction) in the result window. Confirm MiniSkydive continues the same conversation context rather than redoing the original task. After the follow-up result, dismiss the window and confirm the `swms ask` process exits and cleans up (for example, `ps` shows no remaining bridge process).
- [ ] **7. Cancellation works.** Start a longer, harmless task (for example, ask MiniSkydive to open TextEdit and type slowly). While the task is running, run `swms cancel` from Terminal or invoke the cancel Shortcut. Confirm the MiniSkydive task stops, no completion window appears for the stopped task, and the bridge exits. Repeat with Ctrl+C to verify the same cleanup. Confirm that pressing MiniSkydive's app Esc does not need to be relied on for API-session tasks.
- [ ] **8. Unrelated dictations are unaffected.** With no `swms ask` running, use Superwhisper normally in another app (for example Notes) and confirm no MiniSkydive actions or bridge windows appear. While an `swms ask` session is open and waiting for a follow-up, dictate into another app and confirm that text is not sent to MiniSkydive. Only the response file created for the active prompt is read.
- [ ] **Optional:** dismiss the initial window without sending a command; confirm no task starts and no error is shown. Dismiss a result window; confirm follow-up is not sent. With a second terminal, run `swms cancel` when no task is active and confirm it reports no active task.

If any step fails, collect the Terminal output of that `swms` command and the `swms doctor` report before filing an issue. The bridge never writes transcripts or results to logs.

## Uninstallation

```bash
cd superwhisper-miniskydive
./uninstall.sh
```

The uninstaller removes only files created by this project: the `swms` launcher (after verifying its marker), the package directory `~/Library/Application Support/SuperwhisperMiniSkydive`, and the bridge's own temporary message/response files (recognized by their `swms-*-message.txt`, `swms-*-response.txt`, and `.swms-tmp-*` names). It does not remove or edit Superwhisper, MiniSkydive, their settings, their history, or macOS Shortcuts. Delete your Shortcuts manually if you created them, and delete the cloned checkout separately.

## Development and testing

The project uses only the Python standard library for runtime code and tests. No paid API keys, microphone, graphical desktop, model server, or real Mac are needed to run the test suite.

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 -m compileall -q src tests
bash -n install.sh uninstall.sh
```

Tests cover the bridge state machine, Superwhisper inbox/response handling, a loopback MiniSkydive HTTP and WebSocket fixture, multiline Unicode transcriptions, duplicate-submission prevention, session isolation, status and error handling, cancellation, stale responses, file safety, and install/uninstall behaviour. The MiniSkydive fixture returns scripted protocol events without a model or desktop; the Superwhisper fixture consumes the inbox and writes response files. Real applications are never started by the tests.

The CI workflow runs the suite on Ubuntu with Python 3.9 and 3.12 and on macOS with Python 3.12. A separate Ubuntu lint job runs ShellCheck for the installers and a focused `ruff` error check; `compileall` and `bash -n` run in every test job. See the workflow badge at the top of this file for the latest result. Local development runs: 98 tests passed on Python 3.9 and 3.12 (Linux).

To test the installers without affecting a real installation, run them with a temporary `HOME`; the installer refuses to overwrite unrelated files.

## Verification status

### What was verified during development

- The automated suite uses only synthetic fixtures: no real Superwhisper or MiniSkydive app, microphone, desktop, paid API key, or external model. On the Linux development machine, 98 tests passed in about 4 seconds with Python 3.12; CI is configured to run the same suite on Ubuntu with Python 3.9 and 3.12 and on macOS with Python 3.12.
- In addition, the implementation was exercised against the upstream MiniSkydive main backend in a temporary Linux environment with a synthetic stub model in dry-run mode. That covered health, WebSocket events, task submission, result extraction, follow-up in the same session, session deletion, external stop, task timeout, and Ctrl+C cleanup. It did not use real macOS screen capture, Quartz actions, or a real vision model.
- Superwhisper's side was exercised with a simulated inbox/response-file process. No real Superwhisper window or speech capture was involved.

### What still requires verification on a Mac

- A live Superwhisper interaction window for the custom agent id (initial prompt, voice recording/focus, response-file writing, dismissal).
- The standard MiniSkydive macOS DMG with a real vision model, real screenshots and desktop actions, and the API session's Screen Recording/Accessibility permissions.
- A real macOS installation, Shortcuts binding, cancellation Shortcut, and uninstallation.
- Actual macOS performance and behavior across Superwhisper/MiniSkydive updates.

Use the checklist below for these checks. Until they pass on your Mac, treat live-app behavior as unverified.

### Performance notes (Linux simulation)

The bridge adds no model or speech work. Local protocol overhead was measured on Linux with Python 3.12, loopback MiniSkydive, a synthetic zero-inference model in dry-run mode, and a simulated Superwhisper file responder:

| Measured operation | Median |
| --- | --- |
| Superwhisper prompt round trip (inbox write, wake call, response-file read) | 0.35 ms |
| MiniSkydive control round trip (WebSocket connect, submit, task events) | 4.33 ms |
| Full simulated turn with prompt files, result window, and empty-response dismissal | 70.7 ms |
| Fresh CLI process startup | 63.2 ms |

The full simulated turn includes a deliberate 50 ms settle window for detecting an empty response file. These numbers exclude Superwhisper's own speech recognition and window/UI latency, MiniSkydive's model inference and desktop actions, and small sample overhead; they were not measured on macOS. Real end-to-end latency will be dominated by speech recognition, the configured vision model, and desktop actions.

## Known limitations

- **Unofficial and version-sensitive.** This uses Superwhisper's local agent inbox protocol without official support for arbitrary agents. It may stop working after a Superwhisper update. MiniSkydive's local API is also an upstream interface and may change.
- **No Superwhisper Agents entry.** MiniSkydive is intentionally not registered as Claude Code, Codex, OpenCode, Pi, Grok, DeepSeek Harness, or any other supported agent, and does not appear in Settings → Advanced → Agents.
- **Initial prompt is an interaction window.** The bridge reuses a `completed`-style Superwhisper interaction window to request the initial command. It does not provide a native “new agent task” action.
- **Voice capture depends on Superwhisper's window.** In some Superwhisper/macOS combinations the window opens as a text field and does not start recording automatically. Focus it and press your dictation shortcut, or type. This project deliberately does not start unrelated dictation or monitor your microphone.
- **MiniSkydive API session vs. app session.** Tasks run in a separate API session. The Mac app's floating-bar task list, HUD, TTS, Drive toggle, and Esc stop do not control them. The local backend needs its own effective Screen Recording and Accessibility permissions. `swms cancel` and the explicit `--allow-desktop-actions` flag exist because of this separation.
- **No TTS.** Superwhisper reads the result text visually; MiniSkydive's say events are not spoken by this bridge and no audio service is configured.
- **No blocking clarification or permission-request protocol.** MiniSkydive does not expose a structured prompt for questions or tool permissions through this API. Its user-facing questions appear as replies; answer them by voice/typed follow-up in the same session. The bridge never auto-approves anything.
- **No background service or automatic startup.** The bridge runs only while a voice loop is active, so there is nothing to keep running at login. Automatic startup is intentionally not offered; a LaunchAgent is not installed. Completions of tasks started directly in MiniSkydive's own UI are not surfaced.
- **No resume after the loop ends.** Follow-ups are preserved within a single `swms ask` conversation. The API session is deleted when the loop ends. MiniSkydive's own history may retain previous task data, and the bridge does not offer a resume command.
- **One task at a time per loop.** Starting a second task in the same MiniSkydive session is avoided by waiting for each terminal event. Multiple `swms ask` processes use separate sessions, but concurrent Superwhisper interaction windows may be less reliable; use one voice loop at a time.
- **No custom notifications, summaries, or additional settings.** The interaction content and timeouts are intentionally small and predictable.
- **macOS only.** It relies on macOS app paths, Superwhisper for macOS, and macOS TCC behavior. Intel Macs, other macOS versions, and other MiniSkydive targets (Windows/Linux/Android) are not verified.
- **Python required.** The bridge needs Python 3.9+ standard library; macOS may require the Xcode Command Line Tools to provide `python3`. Superwhisper, MiniSkydive, and their models remain separate requirements.

## License and acknowledgements

Original code in this repository is released under the [MIT License](LICENSE). No upstream source code is copied into this project.

Superwhisper is a product of Superultra, Inc. MiniSkydive is an independent open-source project. Their names and any third-party marks belong to their respective owners. This community project is not affiliated with or endorsed by either project and uses no third-party branding assets.

Protocol research was based on the public local interfaces exposed by Superwhisper's official Claude Code, Codex, OpenCode, Pi, Grok, and DeepSeek Harness integrations and on MiniSkydive's public source. Thank you to the maintainers of both projects.
