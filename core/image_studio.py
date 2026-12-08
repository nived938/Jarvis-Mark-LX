"""
core/image_studio.py — Provider-independent AI Image Generation & Editing Engine.

Integrates with:
- providers/ (kind="image": image_gemini, image_openai, image_local)
- core/gemini.py (optional prompt enhancement via existing Adaptive AI Router)
- memory/config_manager.py (get_image_provider, get_plugin_config, gemini_api_key)
- core/paths.py (data("generated_images") storage)
- core/confirm.py / send2trash (safe cloud consent & recoverable deletes)

Zero Qt imports: safe on worker threads, tests, and remote dashboard.
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from core import paths
from memory.config_manager import (
    get_image_provider,
    get_plugin_config,
    get_provider_config,
    load_api_keys,
)

PLUGIN_NS = "generate_image"
MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MB
MAX_UPLOAD_PIXELS = 4096
MIN_GEN_DIM = 256
MAX_GEN_DIM = 2048
MAX_VARIATIONS = 4
ALLOWED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}

STYLES: dict[str, str] = {
    "photorealistic": "photorealistic, ultra-detailed, natural lighting, 8k photography, sharp focus",
    "cinematic": "cinematic still, dramatic lighting, anamorphic lens, film grain, rich atmosphere",
    "anime": "high-quality anime illustration, clean lineart, vibrant cel shading, Studio Ghibli / Makoto Shinkai aesthetic",
    "illustration": "detailed digital illustration, expressive brushwork, cohesive color palette",
    "3d": "3D octane render, physically based materials, volumetric lighting, Unreal Engine 5 quality",
    "concept art": "concept art, matte painting, atmospheric perspective, intricate environmental design",
    "watercolor": "delicate watercolor painting on textured paper, soft washes, artistic pigment bleeds",
    "pixel art": "crisp 16-bit pixel art, limited retro palette, clean pixel clusters",
    "oil painting": "classic oil painting on canvas, rich impasto brushstrokes, museum lighting",
    "minimalist": "clean minimalist graphic design, balanced negative space, crisp geometry",
    "cyberpunk": "cyberpunk neon aesthetic, rain-slicked reflections, high-tech dystopian atmosphere",
    "sketch": "detailed pencil and ink sketch on cream paper, fine crosshatching",
}

ASPECT_RATIOS: dict[str, tuple[int, int, str]] = {
    "1:1": (1024, 1024, "1:1"),
    "square": (1024, 1024, "1:1"),
    "16:9": (1344, 768, "16:9"),
    "landscape": (1344, 768, "16:9"),
    "wallpaper": (1344, 768, "16:9"),
    "widescreen": (1344, 768, "16:9"),
    "9:16": (768, 1344, "9:16"),
    "portrait": (768, 1344, "9:16"),
    "vertical": (768, 1344, "9:16"),
    "4:3": (1152, 896, "4:3"),
    "3:4": (896, 1152, "3:4"),
    "21:9": (1536, 640, "21:9"),
    "ultrawide": (1536, 640, "21:9"),
}

_TEXT_ONLY_KEYWORDS = (
    "ollama", "groq", "deepseek", "mistral", "openrouter", "cerebras",
    "minimax", "lm_studio", "lm studio", "llama.cpp", "llama_cpp", "vllm",
    "koboldcpp", "perplexity", "anthropic", "claude", "openai_compat",
    "stt_", "tts_", "piper", "whisper", "elevenlabs",
    "gemini-2.5-flash-lite", "gemini-3.5-flash", "gemini-live",
)

_PROVIDER_ALIASES: dict[str, str] = {
    "gemini": "image_gemini@gemini_image",
    "gemini_image": "image_gemini@gemini_image",
    "imagen": "image_gemini@imagen",
    "google": "image_gemini@gemini_image",
    "openai": "image_openai@openai",
    "dalle": "image_openai@openai",
    "dall-e": "image_openai@openai",
    "gpt-image": "image_openai@openai",
    "together": "image_openai@together",
    "flux": "image_openai@together",
    "localai": "image_openai@localai",
    "sd": "image_local@sd_webui",
    "sd_webui": "image_local@sd_webui",
    "automatic1111": "image_local@sd_webui",
    "forge": "image_local@sd_webui",
    "stable diffusion": "image_local@sd_webui",
    "comfyui": "image_local@comfyui",
    "comfy": "image_local@comfyui",
    "local": "image_local@sd_webui",
}


class UnsupportedImageProviderError(RuntimeError):
    """Raised when a user selects or routes image generation to a text-only model."""


def _slug(text: str, max_len: int = 36) -> str:
    s = re.sub(r"[^\w\-]+", "_", (text or "").strip().lower()).strip("_")
    return (s[:max_len].strip("_") or "image")


def resolve_dimensions(aspect_ratio: str = "", width: Any = None,
                       height: Any = None) -> tuple[int, int, str]:
    ar_key = str(aspect_ratio or "").strip().lower()
    if ar_key in ASPECT_RATIOS and not (width and height):
        return ASPECT_RATIOS[ar_key]
    try:
        w = int(width) if width else 1024
    except (TypeError, ValueError):
        w = 1024
    try:
        h = int(height) if height else 1024
    except (TypeError, ValueError):
        h = 1024
    w = max(MIN_GEN_DIM, min(MAX_GEN_DIM, w))
    h = max(MIN_GEN_DIM, min(MAX_GEN_DIM, h))
    if w > h * 1.6:
        ar = "16:9"
    elif h > w * 1.6:
        ar = "9:16"
    elif w > h * 1.15:
        ar = "4:3"
    elif h > w * 1.15:
        ar = "3:4"
    else:
        ar = "1:1"
    return w, h, ar


def validate_image_file(path_or_str: str | Path) -> tuple[bool, str]:
    """Validate format, existence, size limit, and readable pixel payload."""
    from PIL import Image
    p = Path(str(path_or_str or "").strip()).expanduser()
    if not p.exists() or not p.is_file():
        return False, f"Image file not found: {p}"
    ext = p.suffix.lower()
    if ext not in ALLOWED_IMAGE_EXTS:
        return False, f"Unsupported image format '{ext}'. Allowed: {', '.join(sorted(ALLOWED_IMAGE_EXTS))}"
    size = p.stat().st_size
    if size <= 0:
        return False, "Image file is empty."
    if size > MAX_UPLOAD_BYTES:
        mb = size / (1024 * 1024)
        return False, f"Image is too large ({mb:.1f} MB). Maximum allowed size is {MAX_UPLOAD_BYTES // (1024 * 1024)} MB."
    try:
        with Image.open(p) as im:
            im.verify()
        with Image.open(p) as im:
            w, h = im.size
        if w > MAX_UPLOAD_PIXELS or h > MAX_UPLOAD_PIXELS:
            return False, f"Image resolution {w}x{h} exceeds {MAX_UPLOAD_PIXELS}x{MAX_UPLOAD_PIXELS} limit."
    except Exception as e:
        return False, f"Invalid or corrupted image file: {e}"
    return True, "ok"


def detect_unsupported_provider(name_or_id: str) -> Optional[str]:
    """Return a plain-language explanation if `name_or_id` is a text/audio-only provider."""
    low = (name_or_id or "").strip().lower()
    if not low:
        return None
    if low.startswith("image_") or low in _PROVIDER_ALIASES:
        return None
    for tok in _TEXT_ONLY_KEYWORDS:
        if tok in low:
            return (
                f"'{name_or_id}' is a text/audio language model and cannot generate or edit images. "
                f"Select an image provider in ⚙ → ENGINE & PROVIDERS → IMAGE GENERATION "
                f"(Google Gemini/Imagen, OpenAI Images, Together FLUX, Automatic1111/Forge, or ComfyUI)."
            )
    return None


def is_local_provider(provider_id: str, cfg: dict | None = None) -> bool:
    if provider_id.startswith("image_local"):
        return True
    if provider_id.endswith("@localai"):
        return True
    base = str((cfg or {}).get("base_url") or "").lower()
    return any(h in base for h in ("127.0.0.1", "localhost", "::1"))


def _effective_provider_cfg(sid: str) -> dict:
    from providers import registry
    stored = dict(get_provider_config(sid))
    entry = registry.catalog_entry(sid)
    defaults = registry.defaults(sid)
    merged = {**defaults, **(entry.get("values") or {}), **stored}
    if sid.startswith("image_gemini") and not str(merged.get("api_key") or "").strip():
        main_key = str(load_api_keys().get("gemini_api_key") or "").strip()
        if main_key:
            merged["api_key"] = main_key
    return merged


def resolve_image_provider(requested: str = "") -> tuple[str, Any, dict]:
    """Resolve (service_id, built_provider_instance, effective_cfg) using JARVIS routing."""
    from providers import registry

    req = (requested or "").strip()
    if req:
        reason = detect_unsupported_provider(req)
        if reason:
            raise UnsupportedImageProviderError(reason)
        sid = _PROVIDER_ALIASES.get(req.lower(), req)
    else:
        sid = get_image_provider()
        if sid:
            reason = detect_unsupported_provider(sid)
            if reason:
                raise UnsupportedImageProviderError(reason)

    if not sid:
        gem_key = str(load_api_keys().get("gemini_api_key") or "").strip()
        if gem_key:
            sid = "image_gemini@gemini_image"
        else:
            # Check if a local SD WebUI or ComfyUI server is configured/running
            for cand in ("image_local@sd_webui", "image_local@comfyui"):
                cfg = _effective_provider_cfg(cand)
                inst = registry.build(cand, cfg)
                ok, _ = inst.probe()
                if ok:
                    return cand, inst, cfg
            raise RuntimeError(
                "No image provider is ready. Add a Gemini API key in ⚙ SETUP, or configure "
                "OpenAI / Automatic1111 / ComfyUI under ⚙ → ENGINE & PROVIDERS → IMAGE GENERATION."
            )

    decl = registry.get_declaration(sid)
    if decl is None or decl.get("kind") != "image":
        reason = detect_unsupported_provider(sid)
        if reason:
            raise UnsupportedImageProviderError(reason)
        raise UnsupportedImageProviderError(
            f"Provider '{sid}' does not support image generation. Choose an image provider in "
            f"⚙ → ENGINE & PROVIDERS → IMAGE GENERATION."
        )

    cfg = _effective_provider_cfg(sid)
    missing = registry.missing_fields(sid, cfg)
    if missing:
        raise RuntimeError(f"Image provider '{sid}' is missing: {', '.join(missing)}")

    inst = registry.build(sid, cfg)
    return sid, inst, cfg


def apply_style(prompt: str, style: str = "", enhance: bool = False) -> str:
    base = (prompt or "").strip()
    st = (style or "").strip().lower()
    styled = f"{base}, {STYLES[st]}" if st in STYLES else (f"{base}, {style} style" if st else base)
    if not enhance:
        return styled
    try:
        from core import gemini
        out = gemini.text(
            "Rewrite this image prompt into one vivid, concise image-generation prompt "
            "(under 60 words, no quotes, no preamble):\n" + styled,
            tier=gemini.FAST,
            timeout_ms=10_000,
        )
        if out and len(out.strip()) > 6:
            return out.strip()
    except Exception:
        pass
    return styled


# ── Output Directory & History Manager ───────────────────────────────────────

class ImageManager:
    """Manages generated/edited image storage and prompt history."""

    def __init__(self) -> None:
        self._lock = threading.RLock()

    def output_dir(self) -> Path:
        cfg = get_plugin_config(PLUGIN_NS) or {}
        raw = str(cfg.get("output_dir") or "").strip()
        d = Path(raw).expanduser() if raw else paths.data("generated_images")
        d.mkdir(parents=True, exist_ok=True)
        return d

    def history_file(self) -> Path:
        return self.output_dir() / "history.json"

    def load_history(self) -> list[dict[str, Any]]:
        hf = self.history_file()
        with self._lock:
            if not hf.exists():
                return []
            try:
                data = json.loads(hf.read_text(encoding="utf-8"))
                return data if isinstance(data, list) else []
            except Exception:
                return []

    def _save_history(self, items: list[dict[str, Any]]) -> None:
        hf = self.history_file()
        hf.parent.mkdir(parents=True, exist_ok=True)
        tmp = hf.with_name(hf.name + ".tmp")
        tmp.write_text(json.dumps(items[:200], indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, hf)

    def save_images(
        self,
        raw_images: list[bytes],
        *,
        mode: str,
        prompt: str,
        enhanced_prompt: str,
        negative_prompt: str,
        style: str,
        provider_id: str,
        model: str,
        aspect_ratio: str,
        width: int,
        height: int,
        source_image: str = "",
    ) -> dict[str, Any]:
        from PIL import Image

        out_dir = self.output_dir()
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        eid = uuid.uuid4().hex[:8]
        slug = _slug(prompt)
        tag = "edit" if mode == "edit" else "gen"
        saved_paths: list[str] = []

        for idx, raw in enumerate(raw_images, 1):
            fname = f"{stamp}_{tag}_{slug}_v{idx}.png"
            dest = out_dir / fname
            # Never overwrite an existing file or source image
            while dest.exists() or (source_image and dest.resolve() == Path(source_image).resolve()):
                fname = f"{stamp}_{tag}_{slug}_{eid}_v{idx}.png"
                dest = out_dir / fname
            with Image.open(io.BytesIO(raw)) as im:
                im.save(dest, format="PNG")
            saved_paths.append(str(dest))

        entry = {
            "id": eid,
            "mode": mode,
            "prompt": prompt,
            "enhanced_prompt": enhanced_prompt,
            "negative_prompt": negative_prompt,
            "style": style,
            "provider": provider_id,
            "model": model,
            "aspect_ratio": aspect_ratio,
            "width": width,
            "height": height,
            "source_image": source_image,
            "files": saved_paths,
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }
        with self._lock:
            items = []
            hf = self.history_file()
            if hf.exists():
                try:
                    loaded = json.loads(hf.read_text(encoding="utf-8"))
                    if isinstance(loaded, list):
                        items = loaded
                except Exception:
                    pass
            items.insert(0, entry)
            self._save_history(items)
        return entry

    def get_entry(self, entry_id: str = "") -> Optional[dict[str, Any]]:
        items = self.load_history()
        if not items:
            return None
        if not entry_id:
            return items[0]
        for item in items:
            if item.get("id") == entry_id:
                return item
        return None

    def export_image(self, src_path: str, dest_dir_or_file: str) -> Path:
        src = Path(src_path)
        if not src.exists():
            raise FileNotFoundError(f"Image not found: {src}")
        dst = Path(dest_dir_or_file).expanduser()
        if dst.is_dir() or not dst.suffix:
            dst.mkdir(parents=True, exist_ok=True)
            dst = dst / src.name
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.resolve() == src.resolve():
            return dst
        shutil.copy2(src, dst)
        return dst

    def delete_image(self, file_path: str) -> str:
        p = Path(file_path)
        if not p.exists():
            return f"File '{p.name}' does not exist."
        try:
            import send2trash
            send2trash.send2trash(str(p))
            msg = f"Moved '{p.name}' to Recycle Bin."
        except Exception:
            p.unlink()
            msg = f"Deleted '{p.name}'."
        with self._lock:
            items = self.load_history()
            updated = []
            for item in items:
                files = [f for f in (item.get("files") or []) if Path(f) != p]
                if files:
                    item["files"] = files
                    updated.append(item)
            self._save_history(updated)
        return msg


# ── Asynchronous Studio Controller ───────────────────────────────────────────

class ImageStudioController:
    """Thread-safe controller backing both the voice plugin and the HUD board."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.manager = ImageManager()
        self.status = "IDLE"          # IDLE, GENERATING, EDITING, COMPLETED, CANCELLED, FAILED
        self.mode = "generate"
        self.progress = 0.0
        self.stage = "Ready"
        self.provider_id = ""
        self.model = ""
        self.prompt = ""
        self.style = ""
        self.aspect_ratio = "1:1"
        self.source_image = ""
        self.files: list[str] = []
        self.selected_idx = 0
        self.compare_mode = False
        self.current_entry_id = ""
        self.error = ""
        self.started_at = 0.0
        self._cancel_event: Optional[threading.Event] = None
        self._job_seq = 0

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            elapsed = (time.monotonic() - self.started_at) if (
                self.started_at and self.status in ("GENERATING", "EDITING")
            ) else 0.0
            active_file = (
                self.files[self.selected_idx]
                if 0 <= self.selected_idx < len(self.files)
                else (self.files[0] if self.files else "")
            )
            return {
                "status": self.status,
                "mode": self.mode,
                "progress": self.progress,
                "stage": self.stage,
                "provider": self.provider_id,
                "model": self.model,
                "prompt": self.prompt,
                "style": self.style,
                "aspect_ratio": self.aspect_ratio,
                "source_image": self.source_image,
                "files": list(self.files),
                "selected_idx": self.selected_idx,
                "active_file": active_file,
                "compare_mode": self.compare_mode,
                "entry_id": self.current_entry_id,
                "error": self.error,
                "elapsed": elapsed,
            }

    def select_variation(self, idx: int) -> Optional[str]:
        with self.lock:
            if 0 <= idx < len(self.files):
                self.selected_idx = idx
                return self.files[idx]
            return None

    def toggle_compare(self, value: Optional[bool] = None) -> bool:
        with self.lock:
            if not self.source_image:
                self.compare_mode = False
                return False
            self.compare_mode = (not self.compare_mode) if value is None else bool(value)
            return self.compare_mode

    def load_entry(self, entry: dict[str, Any]) -> None:
        with self.lock:
            self.status = "COMPLETED"
            self.mode = entry.get("mode", "generate")
            self.progress = 1.0
            self.stage = "Loaded from history"
            self.provider_id = entry.get("provider", "")
            self.model = entry.get("model", "")
            self.prompt = entry.get("prompt", "")
            self.style = entry.get("style", "")
            self.aspect_ratio = entry.get("aspect_ratio", "1:1")
            self.source_image = entry.get("source_image", "")
            self.files = [f for f in (entry.get("files") or []) if Path(f).exists()]
            self.selected_idx = 0
            self.compare_mode = bool(self.source_image)
            self.current_entry_id = entry.get("id", "")
            self.error = ""

    def cancel(self) -> bool:
        with self.lock:
            ev = self._cancel_event
            if ev is not None and self.status in ("GENERATING", "EDITING"):
                ev.set()
                self.status = "CANCELLED"
                self.stage = "Cancelling..."
                return True
            return False

    def is_busy(self) -> bool:
        with self.lock:
            return self.status in ("GENERATING", "EDITING")

    def run_job(
        self,
        *,
        mode: str,
        prompt: str,
        style: str = "",
        negative_prompt: str = "",
        aspect_ratio: str = "1:1",
        width: Any = None,
        height: Any = None,
        variations: int = 1,
        provider: str = "",
        source_image: str = "",
        enhance_prompt: bool = False,
        timeout: float = 90.0,
        on_done=None,
        sync: bool = False,
    ) -> dict[str, Any]:
        """Run generation or editing asynchronously (or synchronously in tests)."""
        cancel_ev = threading.Event()
        w, h, ar = resolve_dimensions(aspect_ratio, width, height)
        n = max(1, min(MAX_VARIATIONS, int(variations or 1)))

        with self.lock:
            if self._cancel_event is not None:
                self._cancel_event.set()
            self._job_seq += 1
            job_id = self._job_seq
            self._cancel_event = cancel_ev
            self.status = "EDITING" if mode == "edit" else "GENERATING"
            self.mode = mode
            self.progress = 0.12
            self.stage = "Selecting provider..."
            self.prompt = prompt
            self.style = style
            self.aspect_ratio = ar
            self.source_image = source_image
            self.compare_mode = bool(source_image)
            self.error = ""
            self.started_at = time.monotonic()

        def worker() -> dict[str, Any]:
            try:
                if mode == "edit":
                    ok, msg = validate_image_file(source_image)
                    if not ok:
                        raise ValueError(msg)

                sid, inst, _cfg = resolve_image_provider(provider)
                with self.lock:
                    if self._job_seq == job_id:
                        self.provider_id = sid
                        self.model = str(_cfg.get("model") or "")
                        self.progress = 0.25
                        self.stage = f"Preparing prompt ({sid})..."

                final_prompt = apply_style(prompt, style=style, enhance=enhance_prompt)
                if cancel_ev.is_set():
                    raise InterruptedError("Generation cancelled by user.")

                with self.lock:
                    if self._job_seq == job_id:
                        self.progress = 0.45
                        self.stage = "Editing image..." if mode == "edit" else f"Generating {n} image(s)..."

                if mode == "edit":
                    raw_bytes = Path(source_image).read_bytes()
                    res = inst.edit(
                        raw_bytes,
                        final_prompt,
                        negative_prompt=negative_prompt,
                        width=w,
                        height=h,
                        aspect_ratio=ar,
                        n=n,
                        timeout=timeout,
                        cancel_event=cancel_ev,
                    )
                else:
                    res = inst.generate(
                        final_prompt,
                        negative_prompt=negative_prompt,
                        width=w,
                        height=h,
                        aspect_ratio=ar,
                        n=n,
                        timeout=timeout,
                        cancel_event=cancel_ev,
                    )

                if cancel_ev.is_set():
                    raise InterruptedError("Generation cancelled by user.")

                with self.lock:
                    if self._job_seq == job_id:
                        self.progress = 0.88
                        self.stage = "Saving images..."

                entry = self.manager.save_images(
                    res.images,
                    mode=mode,
                    prompt=prompt,
                    enhanced_prompt=final_prompt,
                    negative_prompt=negative_prompt,
                    style=style,
                    provider_id=res.provider_id or sid,
                    model=res.model or str(_cfg.get("model") or ""),
                    aspect_ratio=ar,
                    width=w,
                    height=h,
                    source_image=source_image,
                )

                with self.lock:
                    if self._job_seq == job_id:
                        self.status = "COMPLETED"
                        self.progress = 1.0
                        self.stage = f"Saved {len(entry['files'])} image(s)"
                        self.provider_id = entry["provider"]
                        self.model = entry["model"]
                        self.files = list(entry["files"])
                        self.selected_idx = 0
                        self.current_entry_id = entry["id"]
                        self.compare_mode = bool(source_image)

                if on_done:
                    on_done(True, entry, "")
                return {"ok": True, "entry": entry}

            except InterruptedError as e:
                with self.lock:
                    if self._job_seq == job_id:
                        self.status = "CANCELLED"
                        self.progress = 0.0
                        self.stage = "Cancelled"
                        self.error = str(e)
                if on_done:
                    on_done(False, None, str(e))
                return {"ok": False, "cancelled": True, "error": str(e)}

            except Exception as e:
                with self.lock:
                    if self._job_seq == job_id:
                        self.status = "FAILED"
                        self.progress = 0.0
                        self.stage = "Failed"
                        self.error = str(e)
                if on_done:
                    on_done(False, None, str(e))
                return {"ok": False, "error": str(e)}

        if sync:
            return worker()
        t = threading.Thread(target=worker, daemon=True, name="image-studio-worker")
        t.start()
        return {"ok": True, "async": True}


STUDIO = ImageStudioController()
