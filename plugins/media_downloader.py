"""
plugins/media_downloader.py — High-Performance YouTube & Media Downloader for JARVIS.

Downloads videos and audio from YouTube, Instagram Reels, TikTok, X/Twitter, Twitch,
and 1,000+ sites using yt-dlp and ffmpeg, rendering an animated sci-fi HUD board with
real-time thumbnail preview, Arc Reactor progress, and playback controls.

Supports:
- Video resolutions (4K/full, 1080p, 720p, 480p) & containers (mp4, mkv, webm)
- Audio extraction (mp3, m4a, opus, flac, wav)
- Search-to-download (ytsearch:) when given a query instead of a URL
- Browser cookies / cookies.txt for age-restricted or private videos
- Subtitles & auto-captions (download + embed)
- SponsorBlock (remove or mark segments) & chapter splitting
- Metadata & thumbnail embedding
- Time-range / section clipping (start_time .. end_time)
- Playlist item selection & download archive deduplication
- Livestream recording (live_from_start, wait_for_video)
- Proxy, rate limiting, and concurrent fragment downloads
"""
from __future__ import annotations

import ctypes
import os
import platform
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Optional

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

_NS = "media_downloader"
_AUDIO_CODECS = ("mp3", "m4a", "opus", "flac", "wav")
_VIDEO_CONTAINERS = ("mp4", "mkv", "webm")


def _load_settings() -> dict[str, Any]:
    try:
        from memory.config_manager import get_plugin_config
        return get_plugin_config(_NS) or {}
    except Exception:
        return {}


def _get_clipboard_url() -> Optional[str]:
    """Read URL from the system clipboard (Windows, macOS, Linux)."""
    sys_name = platform.system()
    text = ""
    if sys_name == "Windows":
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
            finally:
                k32.GlobalUnlock(h)
        except Exception:
            return None
        finally:
            u32.CloseClipboard()
    elif sys_name == "Darwin":
        try:
            res = subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=2)
            text = (res.stdout or "").strip()
        except Exception:
            return None
    else:
        for cmd in (["wl-paste", "--no-newline"], ["xclip", "-o", "-selection", "clipboard"], ["xsel", "-ob"]):
            if shutil.which(cmd[0]):
                try:
                    res = subprocess.run(cmd, capture_output=True, text=True, timeout=2)
                    if res.returncode == 0 and res.stdout.strip():
                        text = res.stdout.strip()
                        break
                except Exception:
                    pass
    if text.startswith("http://") or text.startswith("https://"):
        return text
    return None


def _open_in_file_manager(target: Optional[Path], fallback_dir: Path) -> str:
    sys_name = platform.system()
    if sys_name == "Windows":
        if target and target.exists():
            subprocess.run(["explorer", "/select,", os.path.normpath(str(target))], check=False)
            return "Revealed downloaded media in Windows Explorer, sir."
        os.startfile(str(fallback_dir))
        return "Opened your downloads folder in Explorer, sir."
    if sys_name == "Darwin":
        if target and target.exists():
            subprocess.run(["open", "-R", str(target)], check=False)
        else:
            subprocess.run(["open", str(fallback_dir)], check=False)
        return "Opened your downloads folder in Finder, sir."
    subprocess.run(["xdg-open", str(target.parent if (target and target.exists()) else fallback_dir)], check=False)
    return "Opened your downloads folder, sir."


def _parse_time_seconds(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        pass
    parts = s.split(":")
    if len(parts) in (2, 3):
        try:
            nums = [float(p) for p in parts]
            if len(nums) == 2:
                return nums[0] * 60.0 + nums[1]
            return nums[0] * 3600.0 + nums[1] * 60.0 + nums[2]
        except ValueError:
            return None
    return None


def _parse_rate_limit(val: Any) -> Optional[int]:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return int(val)
    s = str(val).strip().upper()
    if not s:
        return None
    m = re.match(r"^(\d+(?:\.\d+)?)\s*([KMG]?)(?:B?/S)?$", s)
    if not m:
        return None
    num = float(m.group(1))
    mult = {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3}[m.group(2)]
    return int(num * mult)


def _resolve_target_url(raw: str, search_count: int = 1) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    if re.match(r"^(https?://|ytsearch\d*:)", s, re.I):
        return s
    n = max(1, min(20, int(search_count or 1)))
    return f"ytsearch{n}:{s}"


def _build_ydl_opts(
    *,
    quality: str = "best",
    out_dir: Path = _VIDEOS_DIR,
    container: str = "mp4",
    audio_format: str = "mp3",
    filename_template: str = "",
    subtitles: bool = False,
    subtitle_langs: str = "en",
    embed_subtitles: bool = False,
    split_chapters: bool = False,
    sponsorblock: str = "off",
    embed_metadata: bool = True,
    embed_thumbnail: bool = False,
    start_time: Any = None,
    end_time: Any = None,
    playlist: bool = False,
    playlist_items: str = "",
    download_archive: bool = False,
    live_from_start: bool = False,
    wait_for_video: Any = None,
    cookies_browser: str = "",
    cookie_file: str = "",
    proxy: str = "",
    rate_limit: Any = None,
    concurrent_fragments: int = 4,
    progress_hook=None,
    postprocessor_hook=None,
) -> dict[str, Any]:
    q_norm = (quality or "best").strip().lower()
    is_audio = q_norm in ("audio", *_AUDIO_CODECS)
    a_codec = q_norm if q_norm in _AUDIO_CODECS else (audio_format if audio_format in _AUDIO_CODECS else "mp3")
    v_container = container if container in _VIDEO_CONTAINERS else "mp4"

    if is_audio:
        fmt = "bestaudio/best"
    elif q_norm in ("best", "full", "4k"):
        fmt = "bestvideo+bestaudio/best"
    elif q_norm == "1080p":
        fmt = "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best"
    elif q_norm == "720p":
        fmt = "bestvideo[height<=720]+bestaudio/best[height<=720]/best"
    elif q_norm == "480p":
        fmt = "bestvideo[height<=480]+bestaudio/best[height<=480]/best"
    else:
        fmt = "bestvideo+bestaudio/best"

    out_dir.mkdir(parents=True, exist_ok=True)
    tmpl = filename_template.strip() if filename_template else "%(title).100s [%(id)s].%(ext)s"
    out_template = str(out_dir / tmpl)

    ydl_opts: dict[str, Any] = {
        "format": fmt,
        "outtmpl": out_template,
        "quiet": True,
        "no_warnings": True,
        "noplaylist": not (playlist or bool(playlist_items)),
        "concurrent_fragment_downloads": max(1, min(16, int(concurrent_fragments or 4))),
    }
    if not is_audio:
        ydl_opts["merge_output_format"] = v_container

    if progress_hook:
        ydl_opts["progress_hooks"] = [progress_hook]
    if postprocessor_hook:
        ydl_opts["postprocessor_hooks"] = [postprocessor_hook]

    if playlist_items:
        ydl_opts["playlist_items"] = str(playlist_items).strip()
    if download_archive:
        ydl_opts["download_archive"] = str(out_dir / ".yt_archive.txt")

    if cookies_browser:
        ydl_opts["cookiesfrombrowser"] = (cookies_browser.strip().lower(),)
    if cookie_file and Path(cookie_file).is_file():
        ydl_opts["cookiefile"] = str(cookie_file)

    if proxy:
        ydl_opts["proxy"] = proxy.strip()
    parsed_rate = _parse_rate_limit(rate_limit)
    if parsed_rate:
        ydl_opts["ratelimit"] = parsed_rate

    if live_from_start:
        ydl_opts["live_from_start"] = True
    if wait_for_video:
        try:
            w = int(wait_for_video)
            if w > 0:
                ydl_opts["wait_for_video"] = (w, max(w, 60))
        except Exception:
            pass

    s_sec = _parse_time_seconds(start_time)
    e_sec = _parse_time_seconds(end_time)
    if s_sec is not None or e_sec is not None:
        from yt_dlp.utils import download_range_func
        ydl_opts["download_ranges"] = download_range_func(
            None, [(s_sec or 0.0, e_sec if e_sec is not None else float("inf"))]
        )
        ydl_opts["force_keyframes_at_cuts"] = True

    postprocessors: list[dict[str, Any]] = []
    if is_audio:
        postprocessors.append({
            "key": "FFmpegExtractAudio",
            "preferredcodec": a_codec,
            "preferredquality": "320" if a_codec == "mp3" else "0",
        })

    if subtitles or embed_subtitles:
        langs = [x.strip() for x in (subtitle_langs or "en").split(",") if x.strip()]
        ydl_opts["writesubtitles"] = True
        ydl_opts["writeautomaticsub"] = True
        ydl_opts["subtitleslangs"] = langs or ["en"]
        if embed_subtitles and not is_audio:
            postprocessors.append({"key": "FFmpegEmbedSubtitle"})

    sb_mode = (sponsorblock or "off").strip().lower()
    if sb_mode in ("remove", "mark"):
        cats = ["sponsor", "selfpromo", "interaction", "intro", "outro", "preview", "music_offtopic"]
        postprocessors.append({
            "key": "SponsorBlock",
            "categories": cats,
            "when": "pre_process",
        })
        postprocessors.append({
            "key": "ModifyChapters",
            "remove_sponsor_segments": cats if sb_mode == "remove" else [],
        })

    if split_chapters:
        postprocessors.append({"key": "FFmpegSplitChapters", "force_keyframes": False})

    if embed_metadata:
        postprocessors.append({"key": "FFmpegMetadata", "add_chapters": True, "add_metadata": True})

    if embed_thumbnail and a_codec != "wav":
        ydl_opts["writethumbnail"] = True
        postprocessors.append({"key": "EmbedThumbnail"})

    if postprocessors:
        ydl_opts["postprocessors"] = postprocessors

    return ydl_opts


PLUGIN_SETTINGS = {
    "namespace": _NS,
    "title": "📥  YOUTUBE & MEDIA DOWNLOADER",
    "fields": [
        {"key": "output_dir", "label": "Default download folder (blank = Videos)",
         "type": "text", "placeholder": str(_VIDEOS_DIR)},
        {"key": "video_container", "label": "Default video container",
         "type": "choice", "options": list(_VIDEO_CONTAINERS), "default": "mp4"},
        {"key": "audio_codec", "label": "Default audio format",
         "type": "choice", "options": list(_AUDIO_CODECS), "default": "mp3"},
        {"key": "cookies_browser", "label": "Browser for cookies (age-restricted / private)",
         "type": "choice", "options": ["", "chrome", "edge", "firefox", "brave", "opera"], "default": ""},
        {"key": "cookie_file", "label": "Or Netscape cookies.txt path",
         "type": "text", "placeholder": r"e.g. C:\path\to\cookies.txt"},
        {"key": "sponsorblock", "label": "SponsorBlock",
         "type": "choice", "options": ["off", "remove", "mark"], "default": "off"},
        {"key": "subtitles", "label": "Download subtitles by default",
         "type": "toggle", "default": False},
        {"key": "subtitle_langs", "label": "Subtitle languages (comma-separated)",
         "type": "text", "default": "en"},
        {"key": "embed_metadata", "label": "Embed metadata & chapters",
         "type": "toggle", "default": True},
        {"key": "embed_thumbnail", "label": "Embed cover thumbnail",
         "type": "toggle", "default": False},
        {"key": "proxy", "label": "Proxy URL (optional)",
         "type": "text", "placeholder": "http://127.0.0.1:8080"},
        {"key": "rate_limit", "label": "Speed limit (e.g. 5M, 500K)",
         "type": "text", "placeholder": "unlimited"},
        {"key": "concurrent_fragments", "label": "Concurrent fragments (1-16)",
         "type": "choice", "options": ["1", "2", "4", "8", "16"], "default": "4"},
    ],
}

PLUGIN = {
    "name": "media_downloader",
    "label": "YouTube & Media Downloader",
    "level": "basic",
    "tier": "core",
    "summary": "Full-featured video & audio downloader for YouTube, Reels, and 1,000+ sites using yt-dlp with animated HUD UI.",
    "setup": [
        "Uses yt-dlp and ffmpeg.",
        "Supports URLs or search queries, playlists, clips (start/end), subtitles, SponsorBlock, chapters, cookies, and custom formats.",
    ],
    "description": (
        "Universal video and audio downloader powered by yt-dlp and ffmpeg with live HUD animations. "
        "Use this tool WHENEVER the user asks to 'download video', 'download this video in full quality', "
        "'download reel', 'download from youtube', 'save this clip', 'extract audio from video', "
        "'download playlist', 'download subtitles', or asks to open/show the video downloader panel on the HUD. "
        "Accepts either a direct URL or a search phrase (automatically uses ytsearch:), or grabs the clipboard URL if omitted. "
        "Actions: "
        "'download' (download video/playlist/clip), 'audio' (extract mp3/m4a/opus/flac/wav), "
        "'open'/'hud', 'close', 'info'/'inspect', 'play', 'open_folder', 'cancel'."
    ),
    "brief": "Full-featured YouTube & media downloader (video, audio, playlists, clips, subtitles, SponsorBlock, cookies, search).",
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
                "description": "Video/playlist URL or search query (e.g. 'lofi beats mix'). If omitted, checks the clipboard."
            },
            "quality": {
                "type": "STRING",
                "enum": ["best", "full", "4k", "1080p", "720p", "480p", "audio"],
                "description": "Desired video resolution or 'audio'. Default is 'best'."
            },
            "container": {
                "type": "STRING",
                "enum": ["mp4", "mkv", "webm"],
                "description": "Output video container (default 'mp4')."
            },
            "audio_format": {
                "type": "STRING",
                "enum": ["mp3", "m4a", "opus", "flac", "wav"],
                "description": "Audio codec when extracting audio (default 'mp3')."
            },
            "output_dir": {
                "type": "STRING",
                "description": "Custom destination folder path."
            },
            "filename_template": {
                "type": "STRING",
                "description": "Custom yt-dlp output template, e.g. '%(playlist_index)s - %(title)s.%(ext)s'."
            },
            "subtitles": {
                "type": "BOOLEAN",
                "description": "Download subtitles / auto-captions."
            },
            "subtitle_langs": {
                "type": "STRING",
                "description": "Comma-separated subtitle languages (default 'en')."
            },
            "embed_subtitles": {
                "type": "BOOLEAN",
                "description": "Embed subtitles into the video container."
            },
            "split_chapters": {
                "type": "BOOLEAN",
                "description": "Split video into separate files per chapter."
            },
            "sponsorblock": {
                "type": "STRING",
                "enum": ["off", "remove", "mark"],
                "description": "SponsorBlock mode: 'off', 'remove' segments, or 'mark' as chapters."
            },
            "embed_metadata": {
                "type": "BOOLEAN",
                "description": "Embed title/uploader/chapters metadata (default true)."
            },
            "embed_thumbnail": {
                "type": "BOOLEAN",
                "description": "Embed cover thumbnail into media file."
            },
            "start_time": {
                "type": "STRING",
                "description": "Clip start timestamp (seconds or HH:MM:SS)."
            },
            "end_time": {
                "type": "STRING",
                "description": "Clip end timestamp (seconds or HH:MM:SS)."
            },
            "playlist": {
                "type": "BOOLEAN",
                "description": "Allow downloading an entire playlist (default false)."
            },
            "playlist_items": {
                "type": "STRING",
                "description": "Specific playlist indices, e.g. '1-5,7'."
            },
            "download_archive": {
                "type": "BOOLEAN",
                "description": "Skip videos already recorded in .yt_archive.txt."
            },
            "live_from_start": {
                "type": "BOOLEAN",
                "description": "Record livestream from the beginning."
            },
            "wait_for_video": {
                "type": "INTEGER",
                "description": "Seconds to wait for a scheduled/upcoming livestream."
            },
            "cookies_browser": {
                "type": "STRING",
                "description": "Browser to read cookies from ('chrome', 'edge', 'firefox', 'brave', 'opera')."
            },
            "cookie_file": {
                "type": "STRING",
                "description": "Path to Netscape cookies.txt file."
            },
            "proxy": {
                "type": "STRING",
                "description": "HTTP/SOCKS proxy URL."
            },
            "rate_limit": {
                "type": "STRING",
                "description": "Max download speed, e.g. '5M' or '500K'."
            },
            "concurrent_fragments": {
                "type": "INTEGER",
                "description": "Parallel fragment downloads (1-16)."
            },
            "search_count": {
                "type": "INTEGER",
                "description": "Number of search results to download when url is a search query (default 1)."
            }
        },
        "required": []
    }
}


def _first_entry_info(info: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(info, dict):
        return {}
    entries = info.get("entries")
    if entries:
        for e in entries:
            if isinstance(e, dict):
                return e
    return info


def _run_download_thread(url: str, quality: str, out_dir: Path, opts_kw: dict[str, Any], player=None) -> None:
    from plugins import _media_downloader_panel as pnl
    sampler = pnl._SAMPLER

    if not _HAS_YTDLP:
        sampler.set_status("FAILED")
        if player and hasattr(player, "request_say"):
            player.request_say("yt-dlp library is missing from the environment, sir.")
        return

    sampler.set_status("INSPECTING")
    sampler.set_quality(quality)

    final_files: list[Path] = []

    def _progress_hook(d):
        if sampler.cancel_requested:
            raise RuntimeError("Download cancelled by user.")
        sampler.update_progress(d)

    def _pp_hook(d):
        if d.get("status") == "finished":
            fp = (d.get("info_dict") or {}).get("filepath")
            if fp:
                final_files.append(Path(fp))

    ydl_opts = _build_ydl_opts(
        quality=quality,
        out_dir=out_dir,
        progress_hook=_progress_hook,
        postprocessor_hook=_pp_hook,
        **opts_kw,
    )

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            display_info = _first_entry_info(info)
            sampler.update_info(display_info, url)

            sampler.set_status("DOWNLOADING")
            info_dl = ydl.extract_info(url, download=True)
            title = (info or {}).get("title") or display_info.get("title") or "Media"

            dest_path: Optional[Path] = final_files[-1] if final_files else None
            if dest_path is None or not dest_path.exists():
                dl_entry = _first_entry_info(info_dl)
                req_dls = dl_entry.get("requested_downloads") or []
                if req_dls and req_dls[0].get("filepath"):
                    dest_path = Path(req_dls[0]["filepath"])
                else:
                    dest_path = Path(ydl.prepare_filename(dl_entry))
                    for ext in (f".{opts_kw.get('container', 'mp4')}", f".{opts_kw.get('audio_format', 'mp3')}", ".mp4", ".mp3"):
                        if not dest_path.exists() and dest_path.with_suffix(ext).exists():
                            dest_path = dest_path.with_suffix(ext)
                            break

            sampler.mark_completed(dest_path)

            if player and hasattr(player, "request_say"):
                player.request_say(f"Download complete: {title}. Saved to {out_dir.name}.")
            if player and hasattr(player, "write_log"):
                player.write_log(f"Media Downloader: Saved '{title}' to {dest_path}")

    except Exception as e:
        err_msg = str(e)
        if "cancelled" in err_msg.lower():
            sampler.set_status("CANCELLED")
            if player and hasattr(player, "request_say"):
                player.request_say("Video download was cancelled, sir.")
        else:
            sampler.set_status("FAILED")
            if "could not copy chrome cookie" in err_msg.lower() or "cookie" in err_msg.lower():
                hint = "Browser cookies are locked; close the browser or provide a cookies.txt file."
            else:
                hint = err_msg[:110]
            if player and hasattr(player, "request_say"):
                player.request_say(f"Video download failed: {hint}")


def _run_inspect_thread(url: str, opts_kw: dict[str, Any], player=None) -> None:
    from plugins import _media_downloader_panel as pnl
    sampler = pnl._SAMPLER

    if not _HAS_YTDLP:
        return

    sampler.set_status("INSPECTING")
    ydl_opts: dict[str, Any] = {"quiet": True, "no_warnings": True, "noplaylist": True}
    if opts_kw.get("cookies_browser"):
        ydl_opts["cookiesfrombrowser"] = (opts_kw["cookies_browser"].strip().lower(),)
    if opts_kw.get("cookie_file") and Path(opts_kw["cookie_file"]).is_file():
        ydl_opts["cookiefile"] = str(opts_kw["cookie_file"])
    if opts_kw.get("proxy"):
        ydl_opts["proxy"] = opts_kw["proxy"].strip()

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            sampler.update_info(_first_entry_info(info), url)
    except Exception:
        sampler.set_status("FAILED")


def _merge_call_options(p: dict[str, Any], cfg: dict[str, Any]) -> tuple[Path, dict[str, Any]]:
    raw_dir = (p.get("output_dir") or cfg.get("output_dir") or "").strip()
    out_dir = Path(raw_dir).expanduser() if raw_dir else _VIDEOS_DIR

    def _bool(key: str, default: bool) -> bool:
        if key in p and p[key] is not None:
            return bool(p[key])
        if key in cfg and cfg[key] is not None:
            return bool(cfg[key])
        return default

    opts_kw = {
        "container": str(p.get("container") or cfg.get("video_container") or "mp4").strip().lower(),
        "audio_format": str(p.get("audio_format") or cfg.get("audio_codec") or "mp3").strip().lower(),
        "filename_template": str(p.get("filename_template") or "").strip(),
        "subtitles": _bool("subtitles", False),
        "subtitle_langs": str(p.get("subtitle_langs") or cfg.get("subtitle_langs") or "en").strip(),
        "embed_subtitles": _bool("embed_subtitles", False),
        "split_chapters": _bool("split_chapters", False),
        "sponsorblock": str(p.get("sponsorblock") or cfg.get("sponsorblock") or "off").strip().lower(),
        "embed_metadata": _bool("embed_metadata", True),
        "embed_thumbnail": _bool("embed_thumbnail", False),
        "start_time": p.get("start_time"),
        "end_time": p.get("end_time"),
        "playlist": _bool("playlist", False),
        "playlist_items": str(p.get("playlist_items") or "").strip(),
        "download_archive": _bool("download_archive", False),
        "live_from_start": _bool("live_from_start", False),
        "wait_for_video": p.get("wait_for_video"),
        "cookies_browser": str(p.get("cookies_browser") or cfg.get("cookies_browser") or "").strip(),
        "cookie_file": str(p.get("cookie_file") or cfg.get("cookie_file") or "").strip(),
        "proxy": str(p.get("proxy") or cfg.get("proxy") or "").strip(),
        "rate_limit": p.get("rate_limit") or cfg.get("rate_limit") or "",
        "concurrent_fragments": int(p.get("concurrent_fragments") or cfg.get("concurrent_fragments") or 4),
    }
    return out_dir, opts_kw


def run(parameters: dict[str, Any], player=None, session_memory=None) -> str:
    p = parameters or {}
    cfg = _load_settings()
    action = str(p.get("action") or "download").strip().lower()
    raw_url = (p.get("url") or "").strip()
    quality = str(p.get("quality") or "best").strip().lower()
    search_count = int(p.get("search_count") or 1)

    if not raw_url and action in ("download", "audio", "info", "inspect"):
        raw_url = _get_clipboard_url() or ""

    url = _resolve_target_url(raw_url, search_count=search_count)
    out_dir, opts_kw = _merge_call_options(p, cfg)

    try:
        if action in ("open", "hud"):
            if player:
                try:
                    from plugins import _media_downloader_panel as pnl
                    pnl.show_downloader(player)
                except Exception:
                    pass
            return "YouTube & Media Downloader panel is active on your HUD display, sir."

        if action in ("close", "hide"):
            if player:
                try:
                    from plugins import _live_panels_core as lb
                    lb.close_all()
                except Exception:
                    pass
            return "Closed media downloader panel, sir."

        if action == "cancel":
            from plugins import _media_downloader_panel as pnl
            pnl._SAMPLER.cancel()
            return "Sent abort signal to cancel the active download, sir."

        if action == "open_folder":
            from plugins import _media_downloader_panel as pnl
            snap = pnl._SAMPLER.snapshot()
            dest = snap.get("dest_file")
            return _open_in_file_manager(Path(dest) if dest else None, out_dir)

        if action == "play":
            from plugins import _media_downloader_panel as pnl
            snap = pnl._SAMPLER.snapshot()
            dest = snap.get("dest_file")
            title = snap.get("title", "Video Playback")
            if dest and os.path.exists(dest):
                if player and hasattr(player, "show_video"):
                    player.show_video(dest, title=title, muted=False)
                    return f"Playing '{title}' directly on your central HUD display, sir."
                if platform.system() == "Windows":
                    os.startfile(dest)
                elif platform.system() == "Darwin":
                    subprocess.run(["open", dest], check=False)
                else:
                    subprocess.run(["xdg-open", dest], check=False)
                return f"Playing '{title}' in your default media player, sir."
            return "No recently downloaded video found to play, sir."

        if action in ("info", "inspect"):
            if not url:
                return "Please provide a video URL, search query, or copy a link to your clipboard first, sir."
            if player:
                try:
                    from plugins import _media_downloader_panel as pnl
                    pnl.show_downloader(player)
                except Exception:
                    pass
            t = threading.Thread(target=_run_inspect_thread, args=(url, opts_kw, player), daemon=True)
            t.start()
            return f"Inspecting stream for {url}. Details and thumbnail are loading on your HUD."

        if action in ("download", "audio"):
            if action == "audio":
                quality = opts_kw["audio_format"]

            if not url:
                return "Please provide a video link, search query, or copy a link to your clipboard first, sir."

            if player:
                try:
                    from plugins import _media_downloader_panel as pnl
                    pnl.show_downloader(player)
                except Exception:
                    pass

            t = threading.Thread(
                target=_run_download_thread,
                args=(url, quality, out_dir, opts_kw, player),
                daemon=True,
            )
            t.start()

            q_label = "full quality" if quality in ("best", "full", "4k") else f"{quality} quality"
            return f"Downloading {url} in {q_label} to {out_dir}. Live progress is displayed on your HUD, sir."

        return f"Unknown media downloader action '{action}'."

    except Exception as e:
        return f"Media downloader encountered an error: {e}"
