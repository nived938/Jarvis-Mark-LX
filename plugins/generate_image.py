"""
plugins/generate_image.py — JARVIS AI Image Generation & Editing Studio Plugin.

Turns JARVIS into an AI image creation studio via voice and text commands:
- Text-to-image with styles, custom dimensions/aspect ratios, negative prompts,
  and 1–4 variations.
- Natural-language image editing (background replacement, object removal/addition,
  recoloring, style transfer, outpainting/expansion) preserving original files.
- Integrated with providers/ (Gemini Imagen, OpenAI, Local SD WebUI / ComfyUI)
  and the dedicated HUD studio panel (plugins/_image_studio_panel.py).
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from core import confirm as confirm_gate
from core.image_studio import (
    PLUGIN_NS,
    STUDIO,
    STYLES,
    UnsupportedImageProviderError,
    is_local_provider,
    resolve_image_provider,
    validate_image_file,
)
from memory.config_manager import get_plugin_config

PLUGIN_SETTINGS = {
    "namespace": PLUGIN_NS,
    "title": "🎨  AI IMAGE STUDIO",
    "fields": [
        {"key": "output_dir", "label": "Output folder for generated images (blank = generated_images/)",
         "type": "text", "placeholder": "e.g. C:\\Users\\you\\Pictures\\JARVIS"},
        {"key": "default_style", "label": "Default style",
         "type": "choice", "options": ["", *sorted(STYLES.keys())], "default": ""},
        {"key": "default_aspect_ratio", "label": "Default aspect ratio",
         "type": "choice", "options": ["1:1", "16:9", "9:16", "4:3", "3:4", "21:9"], "default": "1:1"},
        {"key": "enhance_prompt", "label": "Enhance short prompts using JARVIS AI router",
         "type": "toggle", "default": False},
        {"key": "cloud_image_consent",
         "label": "Allow uploading local images to configured cloud providers when editing (otherwise asks each time)",
         "type": "toggle", "default": False},
        {"key": "auto_open_studio", "label": "Open Image Studio HUD panel automatically",
         "type": "toggle", "default": True},
        {"key": "timeout_sec", "label": "Generation timeout (seconds)",
         "type": "choice", "options": ["45", "90", "120", "180"], "default": "90"},
    ],
}

PLUGIN = {
    "name": "generate_image",
    "label": "AI Image Studio",
    "level": "basic",
    "tier": "core",
    "summary": "Generate and edit images by voice or text with live HUD preview, variations, and before/after comparison.",
    "setup": [
        "Works out of the box with your Gemini API key (Gemini Image / Imagen), or pick OpenAI / Automatic1111 / ComfyUI under ⚙ → ENGINE & PROVIDERS → IMAGE GENERATION.",
        "Say: 'Jarvis, generate a futuristic city', 'Create a cinematic wallpaper', 'Remove the background from this image', or 'Generate three variations'.",
    ],
    "description": (
        "AI Image Generation and Editing Studio. Use this tool whenever the user asks to generate, "
        "create, draw, or render an image/wallpaper/illustration/concept art, OR edit an uploaded/recent "
        "image (remove background, add/remove objects, recolor, expand, transform into 3D/anime), OR manage "
        "studio images (open studio, regenerate, compare before/after, pick variation, export, delete, cancel, "
        "view history, list image providers). "
        "Returns the exact saved file path when finished so desktop_control(action='wallpaper', path=...) can use it."
    ),
    "brief": (
        "Generate or edit images via voice/text ('generate', 'edit', 'regenerate', 'compare', "
        "'select', 'history', 'export', 'delete', 'cancel', 'open', 'providers')."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": [
                    "generate", "edit", "open", "close", "regenerate", "compare",
                    "select", "history", "export", "delete", "cancel", "providers",
                ],
                "description": "Studio action (default 'generate', or 'edit' if image_path is given).",
            },
            "prompt": {
                "type": "STRING",
                "description": "Natural-language image prompt or editing instruction.",
            },
            "style": {
                "type": "STRING",
                "description": "Visual style: photorealistic, cinematic, anime, illustration, 3d, concept art, watercolor, pixel art, oil painting, minimalist, cyberpunk, sketch.",
            },
            "aspect_ratio": {
                "type": "STRING",
                "description": "Aspect ratio: 1:1, 16:9 (wallpaper/landscape), 9:16 (portrait), 4:3, 3:4, 21:9.",
            },
            "width": {
                "type": "INTEGER",
                "description": "Optional pixel width (256-2048).",
            },
            "height": {
                "type": "INTEGER",
                "description": "Optional pixel height (256-2048).",
            },
            "variations": {
                "type": "INTEGER",
                "description": "Number of variations to generate (1-4).",
            },
            "negative_prompt": {
                "type": "STRING",
                "description": "Things to avoid in the generated image (where supported).",
            },
            "image_path": {
                "type": "STRING",
                "description": "Path to existing image for 'edit', 'export', or 'delete'. Defaults to uploaded file or latest studio image.",
            },
            "provider": {
                "type": "STRING",
                "description": "Optional image provider override (e.g. 'gemini', 'imagen', 'openai', 'together', 'sd_webui', 'comfyui').",
            },
            "variation_index": {
                "type": "INTEGER",
                "description": "1-based variation index for 'select' (e.g. 2 for second variation).",
            },
            "destination": {
                "type": "STRING",
                "description": "Target file or folder path for 'export'.",
            },
            "consent": {
                "type": "BOOLEAN",
                "description": "Explicit user consent to upload a local image to a cloud provider for editing.",
            },
        },
        "required": [],
    },
}


def _open_studio_ui(player) -> None:
    if player is None:
        return
    try:
        from plugins import _image_studio_panel as pnl
        pnl.show_studio(player)
    except Exception as exc:
        print(f"[ImageStudio] HUD open skipped: {exc}")


def _pick_source_image(params: dict, player) -> str:
    explicit = str(params.get("image_path") or params.get("path") or "").strip()
    if explicit:
        return explicit
    uploaded = str(getattr(player, "current_file", "") or "").strip() if player is not None else ""
    if uploaded:
        return uploaded
    snap = STUDIO.snapshot()
    return str(snap.get("active_file") or "")


def _announce_done(player, ok: bool, entry: dict | None, err: str) -> None:
    if player is None:
        return
    try:
        if ok and entry:
            files = entry.get("files") or []
            first = files[0] if files else ""
            msg = (
                f"Image ready ({len(files)} variation{'s' if len(files) != 1 else ''}). "
                f"Saved to {first}"
            )
            if hasattr(player, "write_log"):
                player.write_log(f"Image Studio: {msg}")
            if hasattr(player, "request_say"):
                player.request_say(
                    f"Done — generated {len(files)} image{'s' if len(files) != 1 else ''} "
                    f"using {entry.get('provider', 'the image engine')}. Saved at {first}"
                )
        else:
            if hasattr(player, "write_log"):
                player.write_log(f"Image Studio error: {err}")
            if hasattr(player, "request_say"):
                player.request_say(f"Image generation failed: {err[:140]}")
    except Exception:
        pass


def run(parameters: dict[str, Any], player=None, session_memory=None) -> str:
    p = parameters or {}
    cfg = get_plugin_config(PLUGIN_NS) or {}
    action = str(p.get("action") or "").strip().lower()
    prompt = str(p.get("prompt") or p.get("instruction") or "").strip()
    if not action:
        action = "edit" if (p.get("image_path") or p.get("path")) else "generate"

    try:
        if action == "open":
            _open_studio_ui(player)
            return "Opened the AI Image Studio panel on your HUD."

        if action == "close":
            try:
                from plugins import _live_panels_core as lb
                lb.close_all()
            except Exception:
                pass
            return "Closed the AI Image Studio panel."

        if action == "cancel":
            if STUDIO.cancel():
                return "Cancelled the active image generation job."
            return "No image generation job is currently running."

        if action == "compare":
            on = STUDIO.toggle_compare()
            _open_studio_ui(player)
            if not STUDIO.snapshot().get("source_image"):
                return "Comparison mode is only available for edited images with an original source."
            return "Enabled before/after comparison on the HUD." if on else "Turned off comparison mode."

        if action == "select":
            idx = int(p.get("variation_index") or 1) - 1
            picked = STUDIO.select_variation(idx)
            if not picked:
                return "That variation number is not available for the current image."
            _open_studio_ui(player)
            return f"Selected variation {idx + 1}: {picked}"

        if action == "history":
            items = STUDIO.manager.load_history()
            if not items:
                return "No generated images in history yet."
            lines = [
                f"- [{it.get('id')}] {it.get('mode')} | {it.get('provider')} | {it.get('created_at')}: {str(it.get('prompt', ''))[:60]}"
                for it in items[:8]
            ]
            return f"Recent Image Studio history ({len(items)} total):\n" + "\n".join(lines)

        if action == "providers":
            from providers import registry
            decls = registry.discover("image")
            lines = []
            for d in decls:
                for c in d.get("catalog") or ():
                    loc = "local" if c.get("local") else ("cloud" if c.get("local") is False else "custom")
                    lines.append(f"- {d['id']}@{c['id']} ({loc}): {c['label']}")
            return (
                "Available image providers (text-only LLMs like Ollama/Groq/DeepSeek cannot generate images):\n"
                + "\n".join(lines)
            )

        if action == "export":
            src = _pick_source_image(p, player)
            if not src:
                return "No image available to export."
            dest = str(p.get("destination") or "").strip()
            if not dest:
                from core.user_dirs import folder as _user_folder
                dest = str(_user_folder("pictures") or (Path.home() / "Pictures"))
            out = STUDIO.manager.export_image(src, dest)
            return f"Exported image to {out}"

        if action == "delete":
            src = _pick_source_image(p, player)
            if not src:
                return "No image specified or selected to delete."
            name = Path(src).name
            if player is not None:
                return confirm_gate.request(
                    key=f"img_del:{name}",
                    title="Delete Image",
                    detail=f"Move '{name}' to Recycle Bin?",
                    run=lambda: STUDIO.manager.delete_image(src),
                    player=player,
                )
            return STUDIO.manager.delete_image(src)

        if action == "regenerate":
            entry = STUDIO.manager.get_entry()
            if not entry:
                return "No previous image in history to regenerate."
            if cfg.get("auto_open_studio", True):
                _open_studio_ui(player)
            STUDIO.run_job(
                mode=entry.get("mode", "generate"),
                prompt=entry.get("prompt", ""),
                style=p.get("style") or entry.get("style", ""),
                negative_prompt=p.get("negative_prompt") or entry.get("negative_prompt", ""),
                aspect_ratio=p.get("aspect_ratio") or entry.get("aspect_ratio", "1:1"),
                width=entry.get("width"),
                height=entry.get("height"),
                variations=int(p.get("variations") or len(entry.get("files") or [1])),
                provider=str(p.get("provider") or entry.get("provider") or ""),
                source_image=entry.get("source_image", ""),
                enhance_prompt=bool(cfg.get("enhance_prompt", False)),
                timeout=float(cfg.get("timeout_sec") or 90),
                on_done=lambda ok, ent, err: _announce_done(player, ok, ent, err),
            )
            return f"Regenerating '{entry.get('prompt', '')[:60]}' in the background."

        if action not in ("generate", "edit"):
            return f"Unknown Image Studio action '{action}'."

        if not prompt:
            return (
                "Tell me what image to generate." if action == "generate"
                else "Tell me how you want to edit the image."
            )

        style = str(p.get("style") or cfg.get("default_style") or "").strip()
        aspect = str(p.get("aspect_ratio") or cfg.get("default_aspect_ratio") or "1:1").strip()
        variations = max(1, min(4, int(p.get("variations") or 1)))
        negative_prompt = str(p.get("negative_prompt") or "").strip()
        provider_req = str(p.get("provider") or "").strip()
        timeout_sec = float(cfg.get("timeout_sec") or 90)
        enhance = bool(cfg.get("enhance_prompt", False))

        # Validate provider upfront so unsupported text LLMs fail fast with clear advice
        try:
            sid, _inst, prov_cfg = resolve_image_provider(provider_req)
        except UnsupportedImageProviderError as ue:
            return str(ue)
        except Exception as e:
            return str(e)

        src_image = ""
        if action == "edit":
            src_image = _pick_source_image(p, player)
            if not src_image:
                return "Please upload or select an image first before asking me to edit it."
            ok_img, err_img = validate_image_file(src_image)
            if not ok_img:
                return err_img

            # Security: require explicit user consent before uploading a local image to a cloud API
            cloud_consent = bool(p.get("consent") or cfg.get("cloud_image_consent", False))
            if not is_local_provider(sid, prov_cfg) and not cloud_consent:
                def _launch_after_consent():
                    if cfg.get("auto_open_studio", True):
                        _open_studio_ui(player)
                    STUDIO.run_job(
                        mode="edit",
                        prompt=prompt,
                        style=style,
                        negative_prompt=negative_prompt,
                        aspect_ratio=aspect,
                        width=p.get("width"),
                        height=p.get("height"),
                        variations=variations,
                        provider=sid,
                        source_image=src_image,
                        enhance_prompt=enhance,
                        timeout=timeout_sec,
                        on_done=lambda ok, ent, err: _announce_done(player, ok, ent, err),
                    )
                    return f"Uploading '{Path(src_image).name}' to {sid} and editing it now."

                if player is not None:
                    return confirm_gate.request(
                        key=f"img_cloud_edit:{Path(src_image).name}",
                        title="Cloud Image Edit Consent",
                        detail=f"Upload '{Path(src_image).name}' to cloud provider ({sid}) for editing?",
                        run=_launch_after_consent,
                        player=player,
                    )
                return (
                    f"'{Path(src_image).name}' will not be uploaded to cloud provider '{sid}' without consent. "
                    f"Pass consent=True or enable cloud upload consent in AI Image Studio settings, or switch to a local provider."
                )

        if cfg.get("auto_open_studio", True):
            _open_studio_ui(player)

        STUDIO.run_job(
            mode=action,
            prompt=prompt,
            style=style,
            negative_prompt=negative_prompt,
            aspect_ratio=aspect,
            width=p.get("width"),
            height=p.get("height"),
            variations=variations,
            provider=sid,
            source_image=src_image,
            enhance_prompt=enhance,
            timeout=timeout_sec,
            on_done=lambda ok, ent, err: _announce_done(player, ok, ent, err),
        )

        verb = "Editing the image" if action == "edit" else f"Generating {variations} image{'s' if variations != 1 else ''}"
        return f"{verb} using {sid}. Live progress is on your HUD."

    except Exception as e:
        return f"Image Studio error: {e}"
