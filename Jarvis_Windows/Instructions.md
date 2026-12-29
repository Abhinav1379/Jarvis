# JARVIS — Setup Instructions

Setup and command reference for the Windows tray application. The December changes connect the existing command modules, finish work-profile confirmation, and add persistent reminders and named routines.

## 1. Prerequisites

- **Windows** — required. Several modules (`wireless.py`, parts of `system_monitor.py`, `notificationss.py`) call Windows-specific APIs (`netsh`, PowerShell, WMI) and won't work on macOS/Linux.
- **Python 3.9+**
- Tkinter (included with the standard Windows Python installer)
- A working microphone, if you want voice input
- Wi-Fi/Bluetooth changes remain subject to Windows permissions and device policy. JARVIS reports failures and does not elevate itself.

## 2. Clone and install

Open PowerShell in `Jarvis_Windows`, the directory containing `jarvis_main.py`:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Use that same interpreter for the commands below. The requirements include desktop capture, web search, Spotify, and the existing AI dependencies. Optional features may be skipped in a manually managed installation; see section 4.

## 3. PyAudio (microphone input)

Microphone input additionally needs PyAudio:

```powershell
.\.venv\Scripts\python.exe -m pip install pyaudio
```

The [official PyAudio installation instructions](https://pypi.org/project/PyAudio/) describe Windows wheels with PortAudio included. If pip cannot find a matching wheel, check the Python version and architecture against the published files. [SpeechRecognition](https://pypi.org/project/SpeechRecognition/) requires PyAudio only for microphone input. Missing SpeechRecognition or PyAudio leaves tray-typed commands available; missing pyttsx3 disables spoken output.

## 4. Optional dependencies — what happens if they're missing

JARVIS is written to degrade gracefully rather than crash when an optional piece isn't available:

| Package | Used for | If missing |
|---|---|---|
| `pynvml` | NVIDIA GPU telemetry | Falls back to `GPUtil` |
| `GPUtil` | Alternative NVIDIA GPU telemetry | GPU stats show as unavailable |
| `WMI` | Extra Windows hardware/battery-health info | Monitor still works with `psutil`-only data |
| `psutil` | CPU, RAM and battery | These readings show as unavailable |
| `winotify` | Desktop notifications | Falls back to printing the notification to console instead |
| `SpeechRecognition`, `PyAudio` | Microphone commands | Typed commands remain available |
| `pyttsx3` | Spoken results | Results remain visible in the command window |
| `pywin32`, `PyAutoGUI`, `pyperclip`, `PyGetWindow` | Work-profile capture and app fallback | The affected command reports a dependency failure |
| `spotipy` | Spotify API commands | Spotify commands report a dependency failure |
| `requests`, `beautifulsoup4` | Existing web search module | Search commands report a dependency failure |

You don't need all of these installed for JARVIS to run — install what your setup supports and skip the rest.

## 5. Running JARVIS

```powershell
.\.venv\Scripts\python.exe -B jarvis_main.py
```

This starts `GUI_Tray.py`, the voice listener when available, and the system monitor. Look for the JARVIS icon in the Windows system tray. Optional voice or monitor startup failures are shown without closing the typed-command interface.

## 6. Using it

**Voice:** say the wake word ("Jarvis" — approximate matching also catches things like "jarvi" or "jervis"), wait for the greeting, then speak a command. You stay in command mode until you say "stop" or the command-mode timeout expires. Repeating the wake word is optional: both "confirm" and "Jarvis confirm" work. Muting speech also skips spoken results still waiting to start.

**Typed commands:** right-click the tray icon → "Type command..." — opens a window to type commands directly, no microphone needed. Successful commands are saved to local history (`command_history.json`, up to 300, duplicates ignored) and can be re-run from that list. History writes are atomic and serialized; a failed write leaves the previous saved file intact.

Background result bursts yield between UI updates so the window can process input. Exit stops queued UI actions and cancels queued profile prompts promptly.

The result area shows full success/failure messages, file-search matches, and routine results. Voice and typed commands use the same dispatch path. Unfinished handlers outside the December scope now report that they are not connected, rather than claiming success.

**Tray menu:**

- Type command...
- Convo... (see section 9 — optional, only if AI Gateway is set up)
- Controls... (enable/disable listening and speaking independently, or both)
- Monitor graphs... (opens the Tkinter system-monitor dashboard)
- Exit

## 7. System monitor data

Runs in the background regardless of whether you open the dashboard. Writes to `monitor_data.json` locally, sampling every 180 seconds, keeping the last 10 measurements per metric (CPU, RAM, GPU, battery). This file is generated at runtime — not something you need to create yourself.

`status`, `system status`, and `summary` report the latest collected CPU/RAM usage, available temperatures, GPU usage, and battery data. `battery` reports percentage, power state, remaining time and wear when available. Reports include the sample time and whether monitoring is running. A missing sensor is shown as unavailable instead of reusing an older reading. `start monitoring` / `stop monitoring` control collection; `wifi status` and `bluetooth status` query the existing wireless module. GPU initialization is deferred until collection, and WMI queries initialize COM in the calling thread. Monitor write, startup and shutdown errors are reported.

### 7.1 Connected app, file, web and music commands

| Example | Existing module |
|---|---|
| `open notepad`, `launch Visual Studio Code` | `App_launch.py` |
| `find report.pdf`, `scan for chemistry notes` | `Find_file.py` |
| `search for Windows shortcuts`, `browse Python docs` | `web_search.py` browser search |
| `smart search CPU telemetry`, `deep research battery health` | `web_search.py` research |
| `go to example.com` | Default browser, HTTP/HTTPS only |
| `play the usual`, `play Time by Pink Floyd` | `Spotify.py` |
| `pause music`, `resume spotify`, `next track`, `shuffle`, `volume up`, `now playing` | `Spotify.py` controls |
| `wifi on`, `wifi off`, `toggle bluetooth` | `wireless.py`, with existing permission checks |

App commands accept application names, not shell command lines or argument flags. File search reports paths; it does not automatically open matches. Browser navigation accepts HTTP/HTTPS addresses, including hostnames with valid ports; unsupported protocols and invalid ports are rejected. Web research uses the existing network services. Video-control placeholders remain unsupported.

Spotify configuration comes from the `SPOTIFY_*` variables in `.env.example`, including client ID, client secret and matching redirect URI. The first Spotify command may open the existing OAuth authorization flow; importing JARVIS does not authenticate. Playback still depends on the account/API permissions and an available Spotify device. `SPOTIFY_PLAYLIST_URI` configures `play the usual`. Keep the OAuth cache out of commits. See the [Spotipy documentation](https://spotipy.readthedocs.io/en/2.25.1/) for its authorization flow; JARVIS supplies its own `SPOTIFY_*` configuration names.

### 7.2 Work-profile workflow

`save work Project Alpha` captures the current desktop through `work_saver.py`. `resume profile Project Alpha` restores it and reports how many items opened. `pause work` saves the current session; `continue work` restores it. Pausing saves a snapshot and leaves apps open.

Saving an existing name captures a proposed replacement and waits for `confirm`, `yes`, or `overwrite` for up to 60 seconds. `cancel`, `no`, or `stop` discards that pending replacement. A new save replaces any pending request. Failed writes preserve the old profile and allow confirmation to be retried; changed or corrupt stored profiles are reported instead of overwritten. Existing list-style profiles remain readable.

Profiles are checked again after capture: a same-named profile created while capture or a prompt was in progress also requires confirmation.

Profile JSON files (`work_profiles.json`, `layout_work.json`, `session.json`) stay beside `work_saver.py`, independent of the launch directory. Existing capture uses foreground windows, keyboard shortcuts and the clipboard, can prompt for a Chrome profile, and can save open Notepad documents. At the Chrome prompt, enter a folder name from the displayed list (for example, `Default` or `Profile 1`); cancelling or entering an unknown name aborts capture without saving the profile. A malformed or unreadable `session_blocklist.json` also stops capture. Avoid interacting with the desktop during capture. Its existing Notepad-title and browser/layout limitations remain; partial restore is reported as a failure with counts.

### 7.3 Scheduled reminders

```text
remind me in 10 minutes to stretch
timer 5 minutes
remind me at 2026-12-20 09:30 to submit the report
list reminders
cancel reminder 1
cancel all reminders
```

Relative times accept seconds, minutes, hours and days, including decimals. Absolute dates use local time. A reminder must be in the future and within 365 days; at most 100 are stored. Cancellation numbers follow the due-date order in `list reminders`. Give a number for a single cancellation: `cancel reminder` alone asks for clarification and preserves saved reminders. `cancel reminders`, `cancel all reminders` and `clearreminders` cancel all.

Reminders persist across restarts. Due reminders are sent to the notification module before speech starts, and their results appear in the command window. JARVIS must be running for on-time delivery; overdue reminders are reported once as missed on the next start, in the background so delivery does not delay tray startup. Timers recheck the clock at least once a minute to handle long waits and clock changes. There are no recurring reminders. Completion is saved before notification to prevent duplicate delivery; a crash between those operations can lose that notification.

### 7.4 Named routines and persistent storage

```text
save routine morning check: system status; battery; search for weather; open chrome
list routines
show routine morning check
run routine morning check
delete routine morning check
```

Names are case-insensitive, with 1-60 letters, numbers, spaces, underscores or hyphens. Each routine stores 1-20 semicolon-separated commands; up to 100 routines are allowed. Saving does not execute it. Delete an existing routine before saving a replacement. Both saving and running check supported routes: app launch, file/web search, status/time, wireless status and Spotify. Work capture, wireless changes, nested routines and unfinished handlers are excluded. Execution stops on the first failure and reports that step; completed steps remain in effect.

`reminders.json` and `routines.json` live in `%LOCALAPPDATA%\Jarvis` by default, with `JARVIS_STATE_DIR` as an override. Writes use temporary files and atomic replacement. Lock files prevent another running instance from modifying those stores. If a store is corrupt or inaccessible, its commands report the error and preserve the file; other commands remain available. Close JARVIS before repairing or moving a damaged file. Keep personal state files, profile captures, `.env` and OAuth tokens out of Git.

Excessively nested JSON is treated as corrupt state without closing typed commands. Shutdown retains file ownership until any in-progress atomic state write has finished.

## 8. AI Gateway & Convo (optional)

Adds a persistent, multi-provider chat system — a ChatGPT/Claude-style **Convo** window in the tray, plus the same conversations reachable over Telegram. Fully separate from voice/typed commands; nothing here is required to run the rest of JARVIS, and skipping this section entirely is fine.

### 8.1 Install

Already covered by `pip install -r requirements.txt` (installs `litellm`). Two more are optional:

```bash
pip install python-dotenv      # auto-loads .env, see 8.3
pip install pyTelegramBotAPI   # only needed for the Telegram side, see 8.4
```

### 8.2 Get at least one provider API key

You only need **one** of these to use Convo — configuring more just gives you automatic fallback if one goes down or hits a rate limit.

| Provider | Get a key | Env var |
|---|---|---|
| OpenRouter | https://openrouter.ai/keys | `OPENROUTER_API_KEY` |
| Google Gemini | https://aistudio.google.com/apikey | `GEMINI_API_KEY` |
| Groq | https://console.groq.com/keys | `GROQ_API_KEY` |
| Ollama Cloud | https://ollama.com/settings/keys | `OLLAMA_API_KEY` |
| Local Ollama (Gemma 3) | https://ollama.com/download, then `ollama pull gemma3` | none — just needs to be running |
| FreeLLMAPI *(optional, self-hosted — not a signup page)* | https://github.com/S40014/freellmapi | `FREELLMAPI_API_BASE` (+ optional key) |

### 8.3 Configure

```bash
cp .env.example .env
```

Fill in whichever key(s) you got above. If `python-dotenv` isn't installed, export the same names as real environment variables instead — `.env` just won't be auto-loaded.

Default fallback order is `openrouter → gemini → groq → ollama_cloud → ollama_local`. Override it with:

```
AI_PROVIDER_ORDER=groq,gemini
```

Providers without a key set (or, for local Ollama, without anything reachable) are skipped automatically — you don't need to remove them from the order.

### 8.4 Telegram side (optional)

1. Message [@BotFather](https://t.me/BotFather) on Telegram, send `/newbot`, follow the prompts.
2. Put the token it gives you in `.env` as `TELEGRAM_BOT_TOKEN`.
3. Set `TELEGRAM_ALLOWED_USER_IDS` to a comma-separated list of trusted numeric Telegram **user** IDs, for example `123456789,987654321`. Use your own IDs; usernames and group/chat IDs are not substitutes.
4. `pip install pyTelegramBotAPI` if you haven't already.

The bot starts in the background when the token and a valid, nonempty user allowlist are configured. With no token it is not started. Missing or invalid allowed IDs prevent Telegram startup and produce a console error while the desktop remains usable. Every message and callback handler checks its sender; other users are ignored. Restart JARVIS to apply allowlist changes.

## 9. Using Convo

**Desktop:** right-click the tray icon → **Convo...**
- `+ New Chat` starts a fresh conversation
- Sidebar lists past chats, newest first — click one to switch; Rename/Delete above it
- Provider dropdown (top of the window) — leave on `auto` for the fallback chain, or pick one provider explicitly for that message
- Replies stream in as they arrive
- One desktop request runs at a time. A second submission stays in the input field until the current reply completes. Switching chats does not let an old reply overwrite the newly selected conversation.

**Telegram:** message your bot directly.
- `/newchat` — start a new conversation
- `/chats` — list and switch between existing ones (tap a button)
- `/rename <title>` — rename the current one
- `/delete` — delete the current one
- anything else you type is just sent as a message

Desktop and Telegram share the exact same conversations — start one on your phone, keep it going on desktop, or the other way around.

## 10. Convo storage

Each conversation is one JSON file under `ai_convo/chats/`, plus an `index.json` for the sidebar/search. These runtime files contain personal chat history; keep them out of commits. JARVIS recreates its storage when needed.

Chat IDs are validated before forming filenames. Message changes and sidebar updates share the same process lock. Malformed index/conversation data is preserved instead of being silently replaced; repair the affected file before changing it. Individual JSON replacements are atomic, but the conversation file and index are two separate files, so a crash between their writes can leave the sidebar out of date. Run one JARVIS process for a given chat directory; separate desktop/Telegram processes do not share the in-process lock.

## 11. Troubleshooting

- **Tray reports a Tcl/Tk error or cannot find `init.tcl`**: repair the Tcl/Tk component in the Windows Python installer and use that same interpreter to recreate the virtual environment. Verify it with `python -m tkinter`; the tray needs a working Tk installation even when voice is disabled.
- **Microphone not detected / speech recognition not working**: confirm `PyAudio` installed correctly (step 3), check Windows microphone permissions, and confirm you have internet access — the voice module uses Google's speech recognition API, which needs a network connection.
- **Speech service unavailable**: the console reports each service outage once until recognition recovers. Device/backend failures retry with a short delay; typed commands remain available.
- **Wi-Fi/Bluetooth toggle commands not working**: inspect the reported Windows permissions, device or policy error. JARVIS keeps the existing checks and does not bypass them.
- **No GPU stats showing**: GPU sensors may be unavailable; both the NVML and GPUtil paths target supported NVIDIA hardware. CPU/RAM/battery reports remain usable.
- **No desktop notifications**: `winotify` is likely missing or unsupported on your Windows version — JARVIS will print the notification text to the console instead of crashing.
- **Convo menu says "unavailable"**: `litellm` isn't installed — `pip install litellm` and restart JARVIS.
- **"AI error: no AI provider is configured"**: no API key is set for any provider — fill in at least one in `.env` (section 8.3) and restart.
- **Local Gemma 3 fallback never seems to trigger**: it only activates if something is actually listening on `http://localhost:11434` — install Ollama, make sure it's running, and `ollama pull gemma3` first.
- **Telegram bot doesn't respond**: confirm `pyTelegramBotAPI` is installed, `TELEGRAM_BOT_TOKEN` is correct, your numeric user ID is included in `TELEGRAM_ALLOWED_USER_IDS`, and check the console for `telegram_convo_bot: polling started.` on startup.

## 12. Development checks and December staging

From `Jarvis_Windows`:

```powershell
python -m pip install pytest
python -B -m pytest -p no:cacheprovider jarvis_git_test/tester.py -q
```

The expanded stress suite and optional native Tk checks run separately:

```powershell
python -B -m pytest jarvis_git_test/tester.py jarvis_git_test/test_stress.py -q -p no:cacheprovider -W error::pytest.PytestUnraisableExceptionWarning -W error::pytest.PytestUnhandledThreadExceptionWarning
python -B -m pytest jarvis_git_test/gui_stress.py -q -p no:cacheprovider -W error::pytest.PytestUnraisableExceptionWarning -W error::pytest.PytestUnhandledThreadExceptionWarning
```

See [TUNING_REPORT.md](TUNING_REPORT.md) for current results, reproduced defects, fixes and limits. The native checks use actual Tk widgets/mainloop with simulated providers, voice, command workers and tray-icon integration. No real account, microphone, wireless changes or desktop automation is used.

The focused suite uses fake command modules, sensor readings, voice capture, timers and tray widgets, plus temporary state/profile files. It covers failed atomic writes, concurrent history updates, capture cancellation, invalid sensors, reminder startup/shutdown failures and command-routing regressions. It does not launch apps, change wireless settings, use desktop automation, open a microphone, authenticate Spotify or call a network recognizer. Real tray interaction, device telemetry, desktop capture/layout, audio and Spotify authorization still need manual validation on the target Windows machine.

The earlier December virtual review recorded 195 tests and ten shuffled full-suite runs (1,950 test executions), with uncaught worker exceptions and resource errors treated as failures. Capacity/concurrency checks covered 100 reminders/routines, eight workers, repeated delivery attempts, cancellation, UI callback bursts and shutdown during state writes. Its separate virtual scheduler check passed 40 delivery/restart/shutdown cycles with 160 deliveries using isolated state and fake callbacks. These are historical results; the current stress pass is recorded in TUNING_REPORT.md.

The four-week scope is: existing integrations and monitoring; work-profile confirmation and cleanup; persistent timed reminders; saved command routines. For the agreed eight whole-file commits (two per week), use the following staging groups after reviewing the actual repository diff. Shared-file dependencies mean the complete set is the runnable result.

| Week | Commit | Files | Suggested message |
|---|---|---|---|
| 1 | 1 | `App_launch.py` | `fix(windows): validate app launch command input` |
| 1 | 2 | `system_monitor.py` | `feat(windows): expose monitor data and handle sensor failures` |
| 2 | 3 | `work_saver.py` | `feat(windows): complete work profile confirmation and restore` |
| 2 | 4 | `GUI_Tray.py`, `voice_main.py`, `notificationss.py` | `fix(windows): share command feedback and preserve typed startup` |
| 3 | 5 | `workflows.py` | `feat(windows): persist scheduled reminders and saved routines` |
| 3 | 6 | `jarvis_main.py` | `feat(windows): connect commands reminders and routine execution` |
| 4 | 7 | `jarvis_git_test/tester.py` | `test(windows): cover December integrations and stateful workflows` |
| 4 | 8 | `Instructions.md`, `requirements.txt`, `.env.example` | `docs(windows): document December commands setup and storage` |
