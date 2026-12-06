"""
plugins/media_downloader.py — High-Performance YouTube & Media Downloader for JARVIS.

Downloads videos in Full Quality (or selected resolution/audio) from YouTube, Instagram Reels,
TikTok, X/Twitter, Twitch, and 1,000+ sites using yt-dlp and ffmpeg, rendering an animated
sci-fi HUD board with real-time thumbnail preview, Arc Reactor progress, and playback controls.
"""
from __future__ import annotations

import ctypes
import os
import re
import subprocess
import threading
from pathlib import Path
from typing import Any, Optional, Dict

try:
    import yt_dlp
    _HAS_YTDLP = True
except ImportError:
    _HAS_YTDLP = False

try:
    from core.user_dirs import folder as _user_folder
    _VIDEOS_DIR = Path(_user_folder("Videos") or (Path.home() / "Videos"))
except Exception:
    _VIDEOS_DIR = Path.home() / "Videos"

_VIDEOS_DIR.mkdir(parents=True, exist_ok=True)


def _get_clipboard_url() -> Optional[str]:
    """Read URL from Windows clipboard using pure user32 ctypes."""
    CF_UNICODETEXT = 13
    u32 = ctypes.windll.user32
    k32 = ctypes.windll.kernel32
    if not u32.OpenClipboard(None):
        return None
    try:
        h = u32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return None
        p = k32.GlobalLock(h)
        if not p:
            return None
        try:
            text = ctypes.wstring_at(p).strip()
            if text.startswith("http://") or text.startswith("https://"):
                return text
        finally:
            k32.GlobalUnlock(h)
    except Exception:
        pass
    finally:
        u32.CloseClipboard()
    return None


PLUGIN = {
    "name": "media_downloader",
    "label": "YouTube & Media Downloader",
    "level": "basic",
    "tier": "core",
    "summary": "Full-quality video & audio downloader for YouTube, Reels, and 1,000+ sites using yt-dlp with animated HUD UI.",
    "setup": [
        "Uses system yt-dlp and ffmpeg.",
        "Say: 'Jarvis, download <url> this video in full quality', 'download this video', 'open video downloader', 'save this reel'.",
    ],
    "description": (
        "Universal video and audio downloader powered by yt-dlp and ffmpeg with live HUD animations. "
        "Use this tool WHENEVER the user asks to 'download video', 'download this video in full quality', "
        "'download reel', 'download from youtube', 'save this clip', 'extract audio from video', "
        "or asks to open/show the video downloader panel on the HUD. "
        "If no URL is spoken, it automatically grabs the link currently copied to the clipboard. "
        "Actions: "
        "'download' (download video in highest full quality or specified resolution), "
        "'open' or 'hud' (open the YouTube downloader board on the central HUD), "
        "'close' (close the downloader board on the HUD), "
        "'info' or 'inspect' (fetch thumbnail, title, channel, views, and duration to the HUD without downloading), "
        "'audio' (extract high-bitrate MP3/M4A audio only), "
        "'play' (play the latest downloaded video inside the HUD), "
        "'open_folder' (open the Videos folder in Windows Explorer), "
        "'cancel' (abort an active download task)."
    ),
    "brief": "Full-quality video & audio downloader for YouTube, Reels, and web links with live HUD UI.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["download", "open", "close", "info", "audio", "play", "open_folder", "cancel"],
                "description": "Action to perform (default 'download')."
            },
            "url": {
                "type": "STRING",
                "description": "Video or playlist URL. If omitted, checks the clipboard."
            },
            "quality": {
                "type": "STRING",
                "enum": ["best", "full", "4k", "1080p", "720p", "480p", "audio"],
                "description": "Desired video resolution/quality. Default is 'best' (Full Quality)."
            }
        },
        "required": []
    }
}


def _run_download_thread(url: str, quality: str, out_dir: Path, player=None) -> None:
    from plugins import _media_downloader_panel as pnl
    sampler = pnl._SAMPLER

    try:
        import yt_dlp
    except ImportError:
        sampler.set_status("FAILED")
        if player and hasattr(player, "request_say"):
            player.request_say("yt-dlp library is missing from the environment, sir.")
        return

    sampler.set_status("INSPECTING")
    sampler.set_quality(quality)

    # Format selector: Full quality merges highest video + highest audio
    q_norm = quality.lower()
    if q_norm in ("best", "full", "4k"):
        fmt = "bestvideo+bestaudio/best"
    elif q_norm == "1080p":
        fmt = "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best"
    elif q_norm == "720p":
        fmt = "bestvideo[height<=720]+bestaudio/best[height<=720]/best"
    elif q_norm == "480p":
        fmt = "bestvideo[height<=480]+bestaudio/best[height<=480]/best"
    elif q_norm in ("audio", "mp3"):
        fmt = "bestaudio/best"
    else:
        fmt = "bestvideo+bestaudio/best"

    out_template = str(out_dir / "%(title).100s [%(id)s].%(ext)s")

    def _progress_hook(d):
        if sampler.cancel_requested:
            raise RuntimeError("Download cancelled by user.")
        sampler.update_progress(d)

    ydl_opts = {
        "format": fmt,
        "outtmpl": out_template,
        "merge_output_format": "mp4",
        "progress_hooks": [_progress_hook],
        "quiet": True,
        "no_warnings": True,
    }

    if q_norm in ("audio", "mp3"):
        ydl_opts["postprocessors"] = [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": "320",
        }]

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            # 1. Extract metadata and display on HUD
            info = ydl.extract_info(url, download=False)
            sampler.update_info(info, url)

            # 2. Perform download with live progress hooks
            sampler.set_status("DOWNLOADING")
            info_downloaded = ydl.extract_info(url, download=True)
            title = info.get("title", "Video")

            # Find actual target file
            dest_name = ydl.prepare_filename(info)
            dest_path = Path(dest_name)
            if not dest_path.exists():
                # Check for mp4 or mp3 extension
                alt_mp4 = dest_path.with_suffix(".mp4")
                alt_mp3 = dest_path.with_suffix(".mp3")
                if alt_mp4.exists():
                    dest_path = alt_mp4
                elif alt_mp3.exists():
                    dest_path = alt_mp3

            sampler.mark_completed(dest_path)

            if player and hasattr(player, "request_say"):
                player.request_say(f"Download complete: {title}. Saved in full quality to your Videos folder.")
            if player and hasattr(player, "write_log"):
                player.write_log(f"Media Downloader: Successfully saved '{title}' to {dest_path}")

    except Exception as e:
        err_msg = str(e)
        if "cancelled" in err_msg.lower():
            sampler.set_status("CANCELLED")
            if player and hasattr(player, "request_say"):
                player.request_say("Video download was cancelled, sir.")
        else:
            sampler.set_status("FAILED")
            if player and hasattr(player, "request_say"):
                player.request_say(f"Video download failed: {err_msg[:90]}")


def _run_inspect_thread(url: str, player=None) -> None:
    from plugins import _media_downloader_panel as pnl
    sampler = pnl._SAMPLER

    try:
        import yt_dlp
    except ImportError:
        return

    sampler.set_status("INSPECTING")
    ydl_opts = {"quiet": True, "no_warnings": True}
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            sampler.update_info(info, url)
    except Exception:
        sampler.set_status("FAILED")


def run(parameters: dict[str, Any], player=None, session_memory=None) -> str:
    p = parameters or {}
    action = str(p.get("action") or "download").strip().lower()
    url = (p.get("url") or "").strip()
    quality = str(p.get("quality") or "best").strip().lower()

    if not url:
        url = _get_clipboard_url() or ""

    try:
        # ── 1. Open HUD Downloader Board ─────────────────────────────────────
        if action in ("open", "hud"):
            if player:
                try:
                    from plugins import _media_downloader_panel as pnl
                    pnl.show_downloader(player)
                except Exception:
                    pass
            return "YouTube & Media Downloader panel is active on your HUD display, sir."

        # ── Close HUD Panel ──────────────────────────────────────────────────
        if action in ("close", "hide"):
            if player:
                try:
                    from plugins import _live_panels_core as lb
                    lb.close_all()
                except Exception:
                    pass
            return "Closed media downloader panel, sir."

        # ── 2. Cancel Active Download ────────────────────────────────────────
        if action == "cancel":
            from plugins import _media_downloader_panel as pnl
            pnl._SAMPLER.cancel()
            return "Sent abort signal to cancel the active download, sir."

        # ── 3. Open Destination Folder ───────────────────────────────────────
        if action == "open_folder":
            from plugins import _media_downloader_panel as pnl
            snap = pnl._SAMPLER.snapshot()
            dest = snap.get("dest_file")
            if dest and os.path.exists(dest):
                subprocess.run(["explorer", "/select,", os.path.normpath(dest)], check=False)
                return f"Revealed downloaded video in Windows Explorer, sir."
            else:
                os.startfile(str(_VIDEOS_DIR))
                return f"Opened your Videos folder in Explorer, sir."

        # ── 4. Play Latest Download in HUD ───────────────────────────────────
        if action == "play":
            from plugins import _media_downloader_panel as pnl
            snap = pnl._SAMPLER.snapshot()
            dest = snap.get("dest_file")
            title = snap.get("title", "Video Playback")
            if dest and os.path.exists(dest):
                if player and hasattr(player, "show_video"):
                    player.show_video(dest, title=title, muted=False)
                    return f"Playing '{title}' directly on your central HUD display, sir."
                else:
                    os.startfile(dest)
                    return f"Playing '{title}' in your default media player, sir."
            return "No recently downloaded video found to play, sir."

        # ── 5. Inspect / Metadata Only ───────────────────────────────────────
        if action in ("info", "inspect"):
            if not url:
                return "Please provide a video URL or copy one to your clipboard first, sir."
            if player:
                try:
                    from plugins import _media_downloader_panel as pnl
                    pnl.show_downloader(player)
                except Exception:
                    pass
            t = threading.Thread(target=_run_inspect_thread, args=(url, player), daemon=True)
            t.start()
            return f"Inspecting video stream from {url}. Video details and thumbnail are loading on your HUD."

        # ── 6. Download Video / Audio (Default) ──────────────────────────────
        if action in ("download", "audio"):
            if action == "audio":
                quality = "audio"

            if not url:
                return "Please provide a video link or copy a link to your clipboard first, sir."

            # Open HUD Board immediately so user sees live animation
            if player:
                try:
                    from plugins import _media_downloader_panel as pnl
                    pnl.show_downloader(player)
                except Exception:
                    pass

            # Launch download on background daemon thread
            t = threading.Thread(target=_run_download_thread, args=(url, quality, _VIDEOS_DIR, player), daemon=True)
            t.start()

            q_label = "full quality" if quality in ("best", "full", "4k") else f"{quality} quality"
            return f"Downloading video from {url} in {q_label} to your Videos folder. Live progress is displayed on your HUD, sir."

        return f"Unknown media downloader action '{action}'."

    except Exception as e:
        return f"Media downloader encountered an error: {e}"
