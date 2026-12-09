"""
JARVIS action — open an application, and know whether it actually opened.

WHAT WAS WRONG WITH THIS FILE
    It answered "Opened Spotify." whenever its launcher returned True, and on
    Windows the launcher returned True immediately after

        subprocess.Popen(app_name, shell=True)

    which succeeds because a SHELL started — not because an application did. A
    misspelling, an app that was never installed, an installer that moved:
    every one of them produced "Opened Spotify.", said out loud, while nothing
    appeared on screen.

    The same line was also a command injection. `shutil.which(name.split(".")[0])`
    passed "notepad.exe & whoami" because `which("notepad")` succeeds, and the
    whole string then went to a shell unquoted. Verified before it was changed.

WHAT IT DOES NOW
    * No shell, anywhere. Executables are resolved to a path and started as an
      argument vector; URI schemes go through the OS handler.
    * It watches the process table for a NEW process answering to the name, and
      only says `done` when one appears. When none does, it says `unverified`
      and the assistant tells the user it could not confirm — which is true,
      and is something they can act on.
    * It answers in milliseconds and verifies behind that, so asking to open
      something no longer costs the conversation one to four seconds.

WHY IT IS NOT A LIST OF APPLICATIONS
    Nothing here knows in advance what exists. Verification asks the running
    machine what appeared; matching compares against whatever is running. The
    alias map in core/appidentity.py covers the handful of names that differ
    BETWEEN OPERATING SYSTEMS and restricts nothing — every other name falls
    through untouched, which is what makes software nobody here has heard of
    work exactly as well as the software we have.
"""
import os
import platform
import re
import shutil
import subprocess
import threading
import time
from typing import Optional

from core import appidentity, installed_apps, outcome, verify
from core.lazyimport import LazyModule, installed
from memory.config_manager import get_assistant_name

_PYAUTOGUI = installed("pyautogui")
pyautogui = LazyModule("pyautogui")

_SYSTEM = platform.system()          # "Windows" | "Darwin" | "Linux"

# How long to keep watching for the application to appear. Chosen from the two
# ends of the range rather than the middle: a text editor is up in a fraction
# of a second, a game launcher can take ten, and a limit that suits the first
# reports the second as broken.
_LAUNCH_TIMEOUT = 12.0

# Nothing here is a keyword list. The Start-Menu / Spotlight fallback types the
# name and presses Enter, which is what a person does, and works in every
# language the desktop is running in.
_SEARCH_SETTLE = 0.8


# ─────────────────────────────────────────────────────────────────────────────
#  Per-OS launching — no shell on any path
# ─────────────────────────────────────────────────────────────────────────────
def _from_catalog(app_name: str) -> Optional[bool]:
    """Start the program the system's own list has under this name: True
    started, False listed but would not start, None not in the list (or no
    list could be read)."""
    app = installed_apps.find(app_name)
    if app is None:
        return None
    print(f"[open_app] {app_name!r} is {app.name!r} in the system's list")
    return installed_apps.launch(app)


def _last_resort(app_name: str) -> bool:
    """The desktop's search box - ONLY when the system's list of programs
    could not be read at all. With a list, a name it does not have is not a
    program here, and the search box would turn it into a web search
    (beta 2026-10-13: Enter opened the browser on "calculatorapp.exe")."""
    if installed_apps.catalog():
        return False
    return _desktop_search(app_name)


def _desktop_search(app_name: str) -> bool:
    """Type the name into the desktop's own search and press Enter.

    The last resort, and the only one that reaches Store apps, shortcuts and
    anything else with no executable on PATH. It is also the one that cannot be
    verified from its own return value — which is fine, because nothing here is
    trusted on its own any more; the process table decides.
    """
    if not _PYAUTOGUI:
        return False
    try:
        if _SYSTEM == "Darwin":
            pyautogui.hotkey("command", "space")
        else:
            pyautogui.press("win")
        time.sleep(_SEARCH_SETTLE)
        # Characters, not US-layout key presses: pyautogui.write sends the key
        # a US keyboard would use, so on another layout "-", ":" and others
        # arrive as different characters. core/screenact types Unicode on
        # every platform, whatever the layout.
        from core import screenact
        typed = screenact.type_text(app_name)
        if not typed.ok:
            pyautogui.write(app_name, interval=0.05)
        time.sleep(_SEARCH_SETTLE)
        pyautogui.press("enter")
        return True
    except Exception as exc:
        print(f"[open_app] desktop search failed: {exc}")
        return False


def _launch_windows(app_name: str) -> bool:
    """-> was a launch REQUESTED successfully. Never 'did it open'.

    Three routes, none of them a shell:

      1. an executable on PATH, started as a one-element argument vector. The
         old code passed the raw string with shell=True, which is what let
         "notepad.exe & whoami" run two things.
      2. a URI scheme such as `ms-settings:` — handed to the OS handler with
         os.startfile, which is what the shell would have called anyway,
         without a command line for anything to be appended to.
      3. the Start Menu, typed like a person would.
    """
    resolved = shutil.which(app_name)
    if resolved:
        try:
            subprocess.Popen(
                [resolved],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except Exception as exc:
            print(f"[open_app] Popen failed for {resolved!r}: {exc}")

    # A scheme, not a path: "ms-settings:", "spotify:", "steam://run/...".
    # Checked before ":" appears anywhere else — a Windows path has one too,
    # at index 1, and that is a file, not a scheme.
    # A scheme is a letter, then letters, digits, "+", "-" or "." (RFC 3986).
    # The old test (isalnum) refused "ms-settings:" for its hyphen, so "open
    # Settings" typed the address into the Start search instead - where it
    # arrived as "sm-settings" (beta 2026-10-12).
    scheme, _, rest = app_name.partition(":")
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9+.\-]+", scheme or "") and (rest or app_name.endswith(":")):
        try:
            os.startfile(app_name)               # noqa: S606 — no shell involved
            return True
        except Exception as exc:
            print(f"[open_app] startfile failed for {app_name!r}: {exc}")

    listed = _from_catalog(app_name)
    if listed is not None:
        return listed
    return _last_resort(app_name)


def _launch_macos(app_name: str) -> bool:
    for candidate in (app_name, f"{app_name}.app"):
        try:
            result = subprocess.run(
                ["open", "-a", candidate], capture_output=True, timeout=8
            )
            if result.returncode == 0:
                return True
        except Exception:
            pass

    binary = shutil.which(app_name) or shutil.which(app_name.lower())
    if binary:
        try:
            subprocess.Popen(
                [binary], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            return True
        except Exception:
            pass

    listed = _from_catalog(app_name)
    if listed is not None:
        return listed
    return _last_resort(app_name)


_LINUX_TERMINALS = [
    "x-terminal-emulator", "gnome-terminal", "konsole", "xfce4-terminal",
    "xterm", "lxterminal", "mate-terminal", "tilix", "alacritty", "kitty",
]


def _launch_linux(app_name: str) -> bool:
    # "terminal" means whichever one this distribution actually ships.
    if app_name in ("x-terminal-emulator", "gnome-terminal", "terminal"):
        for term in _LINUX_TERMINALS:
            path = shutil.which(term)
            if not path:
                continue
            try:
                subprocess.Popen(
                    [path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                )
                return True
            except Exception:
                continue

    binary = (
        shutil.which(app_name)
        or shutil.which(app_name.lower())
        or shutil.which(app_name.lower().replace(" ", "-"))
        or shutil.which(app_name.lower().replace(" ", "_"))
    )
    if binary:
        try:
            subprocess.Popen(
                [binary], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            return True
        except Exception:
            pass

    for name in (
        app_name.lower(),
        app_name.lower().replace(" ", "-"),
        app_name.lower().replace(" ", ""),
    ):
        try:
            result = subprocess.run(
                ["gtk-launch", name], capture_output=True, timeout=5
            )
            if result.returncode == 0:
                return True
        except FileNotFoundError:
            break
        except Exception:
            pass

    try:
        result = subprocess.run(
            ["xdg-open", app_name], capture_output=True, timeout=5
        )
        if result.returncode == 0:
            return True
    except Exception:
        pass

    listed = _from_catalog(app_name)
    if listed is not None:
        return listed
    return _last_resort(app_name)


_LAUNCHERS = {
    "Windows": _launch_windows,
    "Darwin": _launch_macos,
    "Linux": _launch_linux,
}


# ─────────────────────────────────────────────────────────────────────────────
#  HUD helpers — no-ops without a player, exactly as the whatsapp plugins do
# ─────────────────────────────────────────────────────────────────────────────
def _log(player, message: str) -> None:
    if player:
        try:
            player.write_log(message)
        except Exception:
            pass


def _say(player, instruction: str) -> None:
    if player and hasattr(player, "request_say"):
        try:
            player.request_say(instruction)
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────────────────────
#  Launch + verify, off the conversation's thread
# ─────────────────────────────────────────────────────────────────────────────
def _wait_for_visible_window(spoken: str, before: set[int],
                             before_snap: verify.Snapshot,
                             timeout: float = _LAUNCH_TIMEOUT):
    """Wait for *spoken* to produce a visible non-minimized desktop window.

    Returns ``(appeared_match, transition_result)``. Checking only the process
    table misses background/tray-only processes and misses apps (like browsers)
    that open a new window under an existing PID.
    """
    deadline = time.monotonic() + max(0.5, timeout)
    proc_budget = min(timeout, max(2.0, timeout * 0.7))
    appeared = appidentity.wait_for_launch(spoken, before, timeout=proc_budget)

    before_keys = {
        (int(w.get("hwnd") or 0), str(w.get("title") or ""))
        for w in before_snap.windows
    }
    saw_window = False
    while time.monotonic() < deadline:
        vis = [w for w in verify.find_visible_windows(spoken) if not w.get("minimized")]
        if vis:
            saw_window = True
            break
        cur = verify.capture_snapshot(with_uia=False, with_image=False)
        for w in cur.windows:
            if (int(w.get("hwnd") or 0), str(w.get("title") or "")) not in before_keys:
                if not w.get("minimized"):
                    saw_window = True
                    break
        if saw_window:
            break
        time.sleep(0.2)

    if saw_window:
        time.sleep(0.25)

    after_snap = verify.capture_snapshot(with_uia=False, with_image=True)
    result = verify.verify_transition(
        before_snap,
        after_snap,
        app_name=spoken,
        expect=f"Application window for {spoken} opened and is visible on screen",
        use_vision=False,
    )
    return appeared, result


def _launch_and_verify(player, spoken: str, launcher_name: str,
                       before: set[int],
                       before_snap: Optional[verify.Snapshot] = None) -> None:
    """The part that takes seconds. Speaks ONLY when something needs saying.

    Silence means it worked: the window is on the user's screen and a second
    announcement over the top of it is noise — the same reasoning
    whatsapp_call.py applies to a phone that is already ringing.
    """
    try:
        if before_snap is None:
            before_snap = verify.capture_snapshot(with_uia=False, with_image=True)

        launcher = _LAUNCHERS[_SYSTEM]
        requested = launcher(launcher_name)
        if not requested and launcher_name.lower() != spoken.lower():
            requested = launcher(spoken)

        appeared, trans = _wait_for_visible_window(
            spoken, before, before_snap, timeout=_LAUNCH_TIMEOUT
        )
        if trans.verified:
            label = appeared.label if appeared is not None else spoken
            _log(player, f"{get_assistant_name()}: {label} is open ({trans.summary}).")
            return

        if not requested:
            trouble = (f"{spoken} could not be started - nothing on this system "
                       f"answers to that name, so it may not be installed")
        elif appeared is not None:
            trouble = (f"{spoken} started a background process ({appeared.label}), "
                       f"but no visible window could be confirmed on screen within "
                       f"{int(_LAUNCH_TIMEOUT)} seconds — it may be in the tray or still loading")
        else:
            trouble = (f"{spoken} was asked to start but no visible application window "
                       f"appeared within {int(_LAUNCH_TIMEOUT)} seconds, so it "
                       f"is NOT confirmed open - it may be slow to load, or not "
                       f"installed under that name")

        _log(player, f"{get_assistant_name()}: {trouble}")
        _say(player, "Tell the user, in one short sentence in their own "
                     f"language: {trouble}")
    except Exception as exc:
        print(f"[open_app] {type(exc).__name__}: {exc}")
        _say(player, "Tell the user, in one short sentence in their own "
                     f"language: opening {spoken} failed - {exc}")


# ─────────────────────────────────────────────────────────────────────────────
#  Entry point
# ─────────────────────────────────────────────────────────────────────────────
def open_app(parameters=None, response=None, player=None,
             session_memory=None) -> str:
    spoken = ((parameters or {}).get("app_name") or "").strip()
    if not spoken:
        return outcome.failed("open_app", "no application name was given")

    if _SYSTEM not in _LAUNCHERS:
        return outcome.failed(
            "open_app", f"this operating system ({_SYSTEM}) is not supported",
            app=spoken,
        )

    # Already open? Then there is nothing to launch and nothing to wait for,
    # and saying so is more useful than a second copy. This is also the one
    # branch that can answer `done` immediately, because the evidence is
    # already in hand rather than somewhere in the next ten seconds.
    #
    # include_self, unlike the close path, and for the opposite reason. There
    # the assistant's own processes must never be a TARGET; here the question
    # is only "is this already running", and it is already running whether the
    # process belongs to us or not. Without this, asking to open the very
    # application the assistant lives inside reports `started` and goes off to
    # launch a second copy of it — seen exactly that way, against a packaged
    # build whose siblings the close guard had just learnt to protect.
    if not _startable(appidentity.launcher_name(spoken)) and not _startable(spoken):
        # No spelling of it is installed: the name may be in another language
        # than the system's, or a description. The system's own list decides,
        # before anything is looked for or started under the wrong name.
        meant = installed_apps.find_by_meaning(spoken)
        if meant is not None:
            print(f"[open_app] {spoken!r} means {meant.name!r} on this system")
            spoken = meant.name
    before_snap = verify.capture_snapshot(with_uia=False, with_image=True)

    listed = installed_apps.find(spoken)
    if listed is not None and _SYSTEM == "Windows":
        # Its window on the taskbar, minimised or behind others, by the name
        # the system shows for it: a store app's window belongs to the frame
        # host, not to its own process, so raising the process missed a
        # minimised Settings (2026-10-13). Checked: done only when visible.
        try:
            from core import screenact
            raised = screenact._from_taskbar(listed.name)
        except Exception:
            raised = None
        if raised is not None and raised.ok:
            time.sleep(0.12)
            after_snap = verify.capture_snapshot(with_uia=False, with_image=True)
            trans = verify.verify_transition(
                before_snap, after_snap,
                app_name=listed.name,
                expect=f"{listed.name} window came to the front and is visible",
            )
            if trans.verified:
                _log(player, f"{get_assistant_name()}: {listed.name} brought to the front.")
                return _then_screen_agent(outcome.done(
                    "open_app", app=spoken, matched=listed.name,
                    already_running=True, focused=True, verified=True,
                    evidence=trans.summary))
    existing = appidentity.running(spoken, include_self=True)
    if existing and listed is not None:
        # The system lists a program by this name, so "already running" means
        # THAT program's process - not any window whose title has the words in
        # it. Measured: "system settings" found a browser tab titled "system
        # settings - Search" and brought the browser forward.
        variants = appidentity.spelling_variants(spoken)
        existing = [m for m in existing
                    if any(appidentity._score(q, m.name, []) > 0 for q in variants)]
    if existing:
        best = existing[0]
        # ALREADY RUNNING IS NOT ALREADY DONE.
        #
        # This branch used to report "it was already open" and stop. That is
        # true and useless: an application running behind three other windows
        # is not on the user's screen, nothing changed when they asked, and
        # from where they are sitting the assistant did not open anything.
        # Reported as a bug in exactly those words — "it does not even open
        # applications" — with WhatsApp and Edge both running in the tray.
        #
        # Clicking a taskbar icon for a running app raises its window. So does
        # this. When there is no window to raise — a background service, or an
        # app that has gone to the tray — focus() says so and the launcher runs
        # below, which is what brings a tray app back.
        # Try every candidate, not just the best-scoring one.
        #
        # A modern application is many processes and only one of them owns the
        # window. Ranking puts the exact name match first, and on Windows that
        # is routinely a background service: measured here, `WhatsApp` and
        # `msedge` both scored 100 on processes with no window at all, so
        # focusing "the best match" focused nothing and the branch gave up.
        #
        # Store apps are the harder half of the same thing — their window
        # belongs to ApplicationFrameHost, not to the app's own process — which
        # is why failing all of these falls through to the launcher rather than
        # reporting failure. Typing the name into the Start Menu raises a
        # running Store app, and that is the path that ends up serving them.
        for candidate in existing[:8]:
            if appidentity.focus(candidate):
                time.sleep(0.15)
                after_snap = verify.capture_snapshot(with_uia=False, with_image=True)
                trans = verify.verify_transition(
                    before_snap, after_snap,
                    app_name=spoken,
                    expect=f"{candidate.label} window came to the front",
                )
                if trans.verified:
                    _log(player, f"{get_assistant_name()}: {candidate.label} brought to the front.")
                    return _then_screen_agent(outcome.done(
                        "open_app", app=spoken, matched=candidate.label,
                        already_running=True, focused=True, verified=True,
                        evidence=trans.summary,
                    ))
        print(f"[open_app] {best.label} is running but no window could be "
              f"raised — launching it instead, which is what brings back an "
              f"app that is only in the tray.")

    launcher_name = appidentity.launcher_name(spoken)
    if not _startable(launcher_name) and not _startable(spoken):
        # Said now, not twelve seconds later: the caller (a person, or the
        # screen agent deciding its next step) can choose a listed program
        # or another way at once.
        near = installed_apps.closest(spoken)
        return outcome.failed(
            "open_app", f"no program called {spoken!r} is installed here"
            + (f"; the closest names the system lists: {', '.join(near)}" if near else "")
            # Measured: asked for "Not Defteri" (Notepad's Turkish name) on an
            # English Windows, the model opened OneNote from this list and
            # said it had opened Notepad (2026-10-14).
            + ". Never open a different program instead. If the user named it in "
              "their own language, try once more with the name the program has "
              "on this system (usually its English name); otherwise tell the user",
            app=spoken)
    before = appidentity.snapshot()
    _log(player, f"{get_assistant_name()}: Opening {spoken}…")

    threading.Thread(
        target=_launch_and_verify,
        args=(player, spoken, launcher_name, before, before_snap),
        daemon=True, name=f"open-app-{spoken[:20]}",
    ).start()

    # Facts, not a sentence. Handing the model a finished English sentence is
    # an invitation to repeat it verbatim — whatsapp_call.py has the receipt:
    # a request made in Turkish came back in English, padded with an offer
    # nobody had made. The model writes the sentence, in the user's language.
    return _then_screen_agent(outcome.started("open_app", app=spoken))


def _startable(name: str) -> bool:
    """Can this name be started at all: on the PATH, a URI scheme, in the
    system's list of programs - or no list could be read (then the desktop's
    search is tried, as before)."""
    if not name:
        return False
    if shutil.which(name):
        return True
    scheme, _, rest = name.partition(":")
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9+.\-]+", scheme or "") and (rest or name.endswith(":")):
        return True
    if _SYSTEM == "Linux" and name in ("x-terminal-emulator", "gnome-terminal", "terminal"):
        return True
    if _SYSTEM == "Darwin":
        return True                    # `open -a` knows names the folders do not show
    return not installed_apps.catalog() or installed_apps.find(name) is not None


def _then_screen_agent(result: str) -> str:
    """Guide multi-step follow-up into ``screen_agent`` across all builds.

    "Open Blender and add a cylinder" used to open Blender and stop there;
    in-app work belongs to ``screen_agent`` so every step is visually checked.
    """
    return (f"{result} -- If the user asked only to open it, say it is opening. If they "
            f"asked for ANYTHING more in it (add, make, change, find, show how...), call "
            f"screen_agent NOW, in this same turn, with the whole task: it waits for the "
            f"program, looks at the screen and keeps going until the task is done.")


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "open_app",
    # The long description carries the launch-reporting protocol as well;
    # that rule now lives once in prompt.txt [EXECUTION], so this keeps only
    # what decides BETWEEN tools — which is the browser trap, measured to
    # produce a second Chrome profile and a "Who's using Chrome?" picker.
    "brief": ("Opens an application on this computer — the app itself, nothing "
              "inside it. A web page or anything in the browser is browser_control "
              "alone; opening the browser here first launches it twice. To CLOSE "
              "an app use computer_control with action='close_app'."),
    "description": (
        "Opens an application on this computer — and only that. Use it when "
        "the user wants a program opened and nothing more. When they also want "
        "something DONE in it after it opens (add a cube in Blender, make a "
        "playlist, change a setting, show them how to do something there), that "
        "is NOT this tool: call screen_agent once with the whole request — it "
        "opens the program itself and then does the rest by looking at the "
        "screen. Put the application's name in 'app_name' exactly as the user "
        "said it. "
        "This tool answers immediately and confirms the launch in the "
        "background: on status=started say only that it is opening, never that "
        "it is open. If it does not appear, you will be told separately - "
        "relay that plainly rather than claiming success. Never say you opened "
        "something without calling this tool. "
        "To CLOSE an application use computer_control with action='close_app', "
        "not this tool. "
        "DO NOT use this tool to reach a WEB PAGE. 'open Chrome and go to "
        "YouTube', 'open YouTube', 'search the web' are all browser_control "
        "alone - it opens the browser itself. Calling open_app for the browser "
        "first and browser_control after it launches the browser TWICE, the "
        "second copy on a different profile, which is what puts a 'Who's using "
        "Chrome?' picker on the screen. Use this tool only when the user wants "
        "the application and nothing in it."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "app_name": {
                "type": "STRING",
                "description": (
                    "The application's REAL name, not the user's shorthand. "
                    "Expand abbreviations and nicknames before passing them: "
                    "'wp' or 'whats' is 'WhatsApp', 'ig' is 'Instagram', 'vs "
                    "code' is 'Visual Studio Code'. A two-letter fragment "
                    "matches the wrong program - 'wp' finds WPS Office. A name "
                    "said in the user's language is the program's own name on "
                    "this system - usually its English name - not a translation "
                    "of it. Any application on the machine works; there is no "
                    "fixed list."
                ),
            }
        },
        "required": ["app_name"],
    },
    "handler": open_app,
}
