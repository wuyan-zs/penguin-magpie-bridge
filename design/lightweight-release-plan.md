# Lightweight release plan

## Goal and completion checks

Remove web login and check-in flows that Penguin Go no longer exposes, and deliver a self-contained Windows executable that is materially smaller than the current Electron portable release.

Done means:

- The account UI contains no login, daily check-in, or web-session language or controls.
- The existing DPAPI settings file decrypts without exposing keys and its configured accounts remain present after a build.
- The output is one Windows EXE, smaller than 10 MB, which opens a fresh spring-green UI in the default browser and remains available from a tray menu after the browser closes.
- The packaged `/v1/models` and `/v1/chat/completions` routes accept loopback calls without an authorization header; stopping the app releases its loopback ports.
- All relevant tests pass.

## Baseline captured before changes

- Existing Electron portable EXE: 135,671,044 bytes (about 129.4 MiB).
- Existing Python one-file backend: 25,821,617 bytes (about 24.6 MiB).
- The current DPAPI file decrypts to two accounts and a local bridge key. API key values are not recorded here.
- The old UI and desktop shell contain web login, Gemini web-session state, and check-in workflows.

## Phases

1. Remove obsolete web-login and check-in UI, desktop-only code, and persisted web-session metadata while preserving API-key account and proxy behavior.
2. Turn the local Python service into the app launcher: serve the UI, open the system browser, expose Open/Exit actions in the Windows tray, and store encrypted settings beside the executable.
3. Replace the Electron build with a PyInstaller one-file Windows build; verify exclusions, configuration compatibility, UI controls, and executable size.
4. Run the full test suite and smoke-test the packaged EXE, management API, OpenAI model list, tray lifecycle, and port cleanup.

## Decision trail

| Phase | Hypothesis | Verification | Result |
|---|---|---|---|
| 0. Baseline | Chromium is the main source of package size; the app-local DPAPI file can be reused without exposing API keys. | File-size measurements and DPAPI decryption metadata. | Verified: EXE is 135.7 MB, Python backend is 25.8 MB, and three accounts plus bridge key load correctly. |
| 1. Minimal bridge | Use only standard-library HTTP and native Windows tray APIs, and remove obsolete login, check-in, and special-credit UI. | Unit suite, one-file build and source checks. | Verified: 27 unit tests pass; one-file EXE is 8.98 MB; obsolete credit and login controls were removed. |
| 2. URL-only connection | Magpie should call the loopback OpenAI routes without a local Authorization header. | Packaged EXE smoke test with a temporary DPAPI account; fetch `/v1/models` and stream a short chat completion. | Verified against Penguin Go: 21 models returned; `deepseek-flash` replied “测试成功”; local SSE ended with `[DONE]`; test process exited. |
| 3. Fresh interface | Apply a soft green and warm-white palette, reduce navigation noise, and remove the stale special-balance column. | Open isolated preview in Edge and inspect the rendered account screen. | Visually checked in Edge at desktop width; three summary cards and five account columns render without the old dark theme. |
| 4. Readable UI refresh | Keep every navigation tab visible at compact widths, improve small text and control spacing, and ship the refreshed assets in a new standalone build. | Inspect the isolated preview in Edge, run 27 unit tests and source checks, rebuild the one-file EXE, validate the existing DPAPI file, then start and exit the new EXE in a fresh profile. | Verified at desktop size: account, model, and proxy views render; proxy setup clearly says to leave Magpie's API Key blank. Build is 8,977,687 bytes; existing two-account DPAPI config still decrypts; packaged startup and clean exit pass. |
