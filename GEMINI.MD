# GEMINI.MD — JARVIS (Mark LX / Mark 60)

Project guide and architectural reference for AI agents and contributors working on **JARVIS Mark LX**, a cross-platform (Windows, macOS, Linux) real-time voice, vision, and desktop automation assistant built with Python, PyQt6, and the Gemini Live API.

---

## 1. Execution Model & Entry Points

- **`main.py`** — Primary entry point.
  - Creates the single `QApplication` and window via `JarvisUI` (`ui.py`) on the **Qt main thread** (`ui.root.mainloop()`).
  - Runs `JarvisLive.run()` on an `asyncio` event loop in a **background thread**.
  - On Windows, monkey-patches `subprocess.Popen` with `CREATE_NO_WINDOW` and reconfigures `stdout`/`stderr` to UTF-8 (`errors="replace"`).
  - Installs combined system + `certifi` TLS roots via `core/tls.py`.
- **`clap_launcher.pyw`** — Standalone system-tray daemon using `core/clap.py` to launch `main.py` on a double clap. Supports `JARVIS_STANDBY=1` (pre-imports and builds a hidden window, then waits for `"go"` on `stdin` for ~0.1 s startup).
- **`setup.py`** — One-time installer for Python 3.11–3.13. Installs OS-filtered dependencies from `requirements.txt` and Playwright browsers.
- **`tools/make_release.py`** — Builds a clean publishable copy using `git ls-files -co --exclude-standard` and scans for leaked API keys, credentials, or local user paths.

### Threading & UI Boundary (Critical)
- **Qt Main Thread**: Owns `QApplication` and all widgets (`ui.py`, `gui/`).
- **Worker Threads**: All `actions/*.py` and `plugins/*.py` execute on worker threads.
- **Rule**: Code in `actions/` and `plugins/` must **never** import or touch `PyQt6.QtWidgets` / `PyQt6.QtGui` widgets, or spawn separate PyQt subprocesses. Always use thread-safe methods on `player` (`JarvisUI`), such as:
  - `player.write_log(text)`
  - `player.show_content(title, text)`
  - `player.show_quiz(topic, questions, grade=None)`
  - `player.show_review(title, summary, findings)`
  - `player.show_video(path_or_url, title)`

---

## 2. Repository Layout

| Path | Purpose |
|---|---|
| `main.py`, `ui.py` | Session orchestrator (`JarvisLive`), audio/video streaming, tool dispatch, and `JarvisUI` facade |
| `gui/` | PyQt6 HUD (`window.py`, `hud.py`, `widgets.py`, `overlays.py`, `providers_panel.py`, `lock_screen.py`, `theme.py`, `style.py`, `look.py`, `metrics.py`, `intro.py`, `reactor.py`, `nutrition_card.py`) |
| `actions/` | Auto-discovered built-in tools (`open_app`, `web_search`, `browser_control`, `computer_control`, `computer_settings`, `file_controller`, `file_processor`, `screen_processor`, `dev_agent`, `habits`, `persona`, `presence`, `reminder`, `routines`, `recall_conversation`, `voice_id`, `background_tasks`, `background_monitor`, etc.) |
| `plugins/` | Auto-discovered drop-in plugins (`PLUGIN` dict + `run()`). Files starting with `_` (e.g., `_template.py`, `_whatsapp_core.py`) are helper modules skipped by the loader |
| `core/` | Core subsystems (model routing, AEC, Voice ID, presence, intent gate, persona, habits, confirm/undo, avatar, Qt shim, tasks, routines) |
| `providers/` | Modular `STT -> LLM -> TTS` pipeline (`engine_pipeline.py`) that replaces Gemini Live when using local or third-party models |
| `memory/` | Persistent config (`config_manager.py`), long-term facts (`memory_manager.py`), conversation logs (`conversations.py`), and JSON/JSONL stores |
| `dashboard/` | Remote phone dashboard (`server.py` + `static/`) using FastAPI, self-signed TLS, and PBKDF2 + AES-256-GCM encryption |
| `agents/` | Markdown-defined background task agent profiles (`general.md`, `researcher.md`) |
| `config/` | Runtime settings & secrets (`api_keys.json` — gitignored, managed only via `memory/config_manager.py`), icons, WhatsApp web state |
| `locales/` | Internationalization strings (`en.json`, `names/`) |
| `models/` | Local ML assets (`face/`, `hands/`, `voice/` for CAM++ ONNX speaker embeddings) |
| `tools/` | Developer utilities (`make_release.py`, `test_window_control.py`) |

---

## 3. Key Subsystems (`core/` & `providers/`)

### Model Routing & Providers
- **`core/gemini.py`**: Centralizes all one-shot model calls (`gemini.text`, `gemini.as_json`, `gemini.call`) with tiers (`FAST`, `SMART`, `SEARCH`), explicit timeouts, cooldowns, and fallback ladders.
  - `LIVE` (`"live"`) leads the `FAST`/`SMART` ladders via throwaway Live sessions (using `output_transcription`) to preserve REST text-model quota.
  - Supports `"prov:<id>"` prefixes to route one-shot calls through `providers/`.
- **`providers/`**: Lazy-loaded (`registry.py`) alternative conversation engine:
  - `engine_pipeline.py` (`PipelineEngine`) implements the same interface as Gemini Live (`STT -> LLM -> TTS`) with adaptive energy/silence VAD, tool-loop guards (`_MAX_TOOL_ROUNDS = 4`), and warm connection prewarming.
  - Modules: `llm_openai.py`, `stt_whisper.py` (`faster-whisper`), `tts_piper.py` (`piper-tts`), `tts_system.py` (OS TTS), `tts_elevenlabs.py`.

### Audio, Interruption & Voice Identity
- **`core/aec.py`**: Partitioned-block frequency-domain Adaptive Echo Canceller (`EchoCanceller`, 16 kHz, 16 ms blocks) + `BargeIn` detector for real interruption while JARVIS is speaking.
- **`core/echo.py`**: `EchoGuard` fallback self-echo protection.
- **`core/viseme.py`**: `VisemeStream` extracts spectral formants (F1/F2) from 20 ms output PCM slices to drive language-independent avatar lip-sync.
- **`core/voiceid.py`**: Local CAM++ ONNX speaker verification (~25 ms/sentence on CPU; stored in `memory/voices.json`). Classifies speech as `known`, `unsure`, `stranger`, or `self`. Unknown/unsure voices trigger on-screen `CONFIRM` for `"guarded": True` tools.
- **`core/wake_word.py`**: Optional, zero-cost-when-off local `"Hey Jarvis"` detector via `openwakeword` on a dedicated background thread.

### Safety, Judgement & UX Gates
- **`core/intent.py`**: Lightweight ~0.7 s check (`asked()`) before guarded, screen, or camera tools run, preventing passing remarks or background chatter from triggering actions.
- **`core/confirm.py`**: Unforgeable on-screen `CONFIRM` / `CANCEL` banner (`TIMEOUT_SECONDS = 90.0`) for irreversible actions; never trusts a model-supplied `"confirmed"` flag.
- **`core/undo.py`**: Thread-safe `push_undo(label, undo_fn)` stack (`MAX_DEPTH = 10`) for immediate execution with voice-triggered rollback.
- **`core/phonegate.py`**: Compatibility shim for plugins shared with Torvis (falls back to `core/confirm.py`).

### Autonomy, Memory & Avatar
- **`core/presence.py`**: Detects user away/back state via OS idle timers (`GetLastInputInfo`, `HIDIdleTime`, `XScreenSaverQueryInfo`), screen lock state, and voice activity (ignoring synthetic input from `core/sensors.py`). Holds unprompted speech in an inbox while away.
- **`core/habits.py`**: Logs non-sensitive tool usage to `memory/habits.jsonl` and proposes routines once repeated across `min_days` within a time band or at startup.
- **`core/persona.py`**: Stores open-ended `aspect` / `how` personality wishes in `config/api_keys.json` (`persona`) and injects `prompt_block()` at the end of `core/prompt.txt`.
- **`core/tasks/`**: Checkpointed multi-round background task engine (`engine.py`, `store.py`, `brain.py`, `research.py`, `tools.py`, `web.py`, `agents.py`) supporting `steer()`, `cancel(finish=True)`, and crash recovery. Agents are defined as Markdown files in `agents/*.md`.
- **`core/routines/`**: Scheduler (`engine.py`, `rules.py`) for `time`, `startup`, and `idle` triggers with `say`, `prompt`, `task`, and `builtin` actions, quiet hours, and per-kind grace windows.
- **`core/avatar.py` & `core/avatar_mesh.py`**: Software-rendered (`QPainter` + `numpy`) 3D holographic head built from `core/face_model.obj` — no OpenGL or GPU required.
- **`core/qt/`**: Compatibility layer supporting `PyQt6` (default) and `PySide6` (`QT_API=pyside6`).

### Memory & Remote Dashboard
- **`memory/config_manager.py`**: Thread-safe, atomic (`os.replace`) reader/writer for `config/api_keys.json`.
- **`memory/memory_manager.py`**: Manages `memory/long_term.json` (`identity`, `preferences`, `projects`, `relationships`, `wishes`, `notes`), injecting a bounded core summary (`PROMPT_CORE_CHARS = 900`) into the system prompt and serving the rest via `search_memory()`.
- **`memory/conversations.py`**: Async background-thread logger to `memory/conversations/YYYY-MM-DD.jsonl` and `episodes.jsonl` with local stemmed/accent-folded search and configurable retention (default 90 days).
- **`dashboard/server.py`**: FastAPI server redirecting HTTP port `8000` -> HTTPS port `8001` with self-signed TLS, pairing-code rate limiting, and PBKDF2 (200k rounds) + AES-256-GCM encrypted WebSocket/command transport.

---

## 4. Development Conventions & Contracts

### Adding or Editing Actions (`actions/`) and Plugins (`plugins/`)
- **Discovery**:
  - `core/action_loader.py` discovers `actions/*.py` exporting `TOOL = {"name", "description", "parameters", "handler"}`.
  - `core/plugin_loader.py` discovers `plugins/*.py` (no leading `_`) exporting `PLUGIN = {"name", "description", "parameters"}` and `def run(parameters: dict, player=None, session_memory=None) -> str`.
  - Both support optional `"behavior"` (`"BLOCKING"` / `"NON_BLOCKING"`), `"scheduling"` (`"WHEN_IDLE"` / `"SILENT"` / `"INTERRUPT"`), `"tier"` (`"core"` / `"extra"`), and `"brief"`. `main.py` calls `strip_meta()` before sending declarations to Gemini.
  - Plugins may add `"guarded": True` (for Voice ID confirmation) and `PLUGIN_SETTINGS` for UI configuration.
- **Runtime Contract**:
  - Return a **short, speech-ready string** within a few seconds (offload slow work to `threading.Thread` and update via `player`).
  - **Never raise** out of `run()` — catch exceptions and return a clear sentence.
  - Handle `player=None` gracefully (used in tests and the phone dashboard).
  - Never edit `config/api_keys.json` directly or to "enable" a plugin; new plugins are enabled automatically.

### Modifying the GUI (`gui/` & `ui.py`)
- Add a `pyqtSignal` on `MainWindow` (`gui/window.py`), connect it to a slot in `__init__`, and expose a thin signal-emitting method on `JarvisUI` (`ui.py`).
- Use colors exclusively from `C` in `gui/theme.py` (for live re-theming) and fonts from `gui/style.py` (`hud_font`, `mono_font`, `px_font`).

### Model Calls, Subprocesses & Dependencies
- Route all one-shot LLM requests through `core.gemini` and always handle `None` / failure with a fallback.
- Never discard child process output to `DEVNULL` without logging it, and never report success without verifying the outcome.
- Keep dependencies within `requirements.txt` (all optional extras must be `try/except`-guarded at import).

---

## 5. Testing & Verification

Run the built-in test suites from the repository root (`f:\Jarvis\Mark 60`):

```powershell
python -m core._mark60_tests
python -m core._mark59_tests
python -m core._aec_tests
python -m core._clap_tests
python -m core._habits_tests
python -m core._voice_tests
python -m providers._tests
```

- Tests set `QT_QPA_PLATFORM=offscreen` where Qt is exercised.
- `core/_smoke_harness.py` (invoked by `core/code_checks.py`) validates changed modules and plugins in a throwaway process by running plugin `run()` on a worker thread while the main thread pumps a Qt event loop, with `core.gemini` stubbed.
