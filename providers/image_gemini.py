"""
providers/image_gemini.py — Google Gemini Native Image & Imagen Provider.

Supports both:
- Text-to-image (Gemini 2.5 Flash Image & Imagen 3 / Imagen 4, with aspect ratios,
  variations, and negative prompts on Imagen).
- Natural-language image editing (Gemini native multimodal image generation,
  preserving unaffected regions of the input image).
"""
from __future__ import annotations

import io
from importlib.util import find_spec
from typing import Any

from .base import Field, ImageResult

_GEMINI_IMAGE_MODELS = (
    "gemini-2.5-flash-image",
    "gemini-2.0-flash-preview-image-generation",
)
_IMAGEN_MODELS = (
    "imagen-3.0-generate-002",
    "imagen-4.0-generate-001",
)
_ALL_MODELS = _GEMINI_IMAGE_MODELS + _IMAGEN_MODELS


def available() -> bool:
    return find_spec("google.genai") is not None


def _api_key_from(cfg: dict) -> str:
    k = str(cfg.get("api_key") or "").strip()
    if k:
        return k
    try:
        from core import gemini as _gem
        return _gem.api_key()
    except Exception:
        return ""


def _check_cancel(cancel_event: Any) -> None:
    if cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)():
        raise InterruptedError("Image generation cancelled by user.")


class _GeminiImageProvider:
    def __init__(self, cfg: dict):
        self._cfg = dict(cfg)
        self.caps = {
            "generate": True,
            "edit": True,
            "negative_prompt": True,
            "variations": True,
            "local": False,
        }

    def _client(self, timeout: float):
        from google import genai
        from google.genai import types
        key = _api_key_from(self._cfg)
        if not key:
            raise RuntimeError("No Gemini API key configured. Add it in ⚙ SETUP or here.")
        return genai.Client(
            api_key=key,
            http_options=types.HttpOptions(timeout=max(10_000, int(timeout * 1000))),
        )

    def models(self, timeout: float = 8.0) -> list[str]:
        return list(_ALL_MODELS)

    def probe(self) -> tuple[bool, str]:
        try:
            key = _api_key_from(self._cfg)
            if not key:
                return False, "No Gemini API key set."
            client = self._client(8.0)
            # Lightweight model metadata fetch (no image quota spent)
            m = str(self._cfg.get("model") or _GEMINI_IMAGE_MODELS[0]).strip()
            client.models.get(model=m)
            return True, f"Gemini image ready ({m})."
        except Exception as e:
            return False, str(e)[:140]

    def _generate_imagen(self, client, model: str, prompt: str, negative_prompt: str,
                         aspect_ratio: str, n: int, cancel_event: Any) -> ImageResult:
        from google.genai import types
        _check_cancel(cancel_event)
        cfg_kw: dict[str, Any] = {
            "number_of_images": max(1, min(4, int(n or 1))),
            "output_mime_type": "image/png",
        }
        if aspect_ratio and aspect_ratio in ("1:1", "3:4", "4:3", "9:16", "16:9"):
            cfg_kw["aspect_ratio"] = aspect_ratio
        if negative_prompt:
            cfg_kw["negative_prompt"] = negative_prompt
        resp = client.models.generate_images(
            model=model,
            prompt=prompt,
            config=types.GenerateImagesConfig(**cfg_kw),
        )
        _check_cancel(cancel_event)
        out: list[bytes] = []
        for gi in getattr(resp, "generated_images", None) or []:
            img_obj = getattr(gi, "image", None)
            raw = getattr(img_obj, "image_bytes", None)
            if raw:
                out.append(bytes(raw))
        if not out:
            raise RuntimeError(f"Imagen ({model}) returned no image data.")
        return ImageResult(images=out, mime_type="image/png",
                           provider_id="image_gemini", model=model)

    def _generate_gemini_native(self, client, model: str, contents: Any,
                                aspect_ratio: str, n: int, cancel_event: Any) -> ImageResult:
        from google.genai import types
        images: list[bytes] = []
        img_cfg = (types.ImageConfig(aspect_ratio=aspect_ratio)
                   if aspect_ratio in ("1:1", "3:4", "4:3", "9:16", "16:9", "21:9")
                   else None)
        gen_cfg = types.GenerateContentConfig(
            response_modalities=["IMAGE", "TEXT"],
            image_config=img_cfg,
        )
        count = max(1, min(4, int(n or 1)))
        for _ in range(count):
            _check_cancel(cancel_event)
            resp = client.models.generate_content(
                model=model,
                contents=contents,
                config=gen_cfg,
            )
            _check_cancel(cancel_event)
            found = False
            for cand in getattr(resp, "candidates", None) or []:
                content = getattr(cand, "content", None)
                for part in getattr(content, "parts", None) or []:
                    inline = getattr(part, "inline_data", None)
                    data = getattr(inline, "data", None) if inline else None
                    if data:
                        images.append(bytes(data))
                        found = True
                        break
                if found:
                    break
        if not images:
            raise RuntimeError(f"Gemini ({model}) returned no image output.")
        return ImageResult(images=images, mime_type="image/png",
                           provider_id="image_gemini", model=model)

    def generate(self, prompt: str, *, negative_prompt: str = "",
                 width: int = 1024, height: int = 1024, aspect_ratio: str = "1:1",
                 n: int = 1, timeout: float = 90.0, cancel_event: Any = None) -> ImageResult:
        client = self._client(timeout)
        chosen = str(self._cfg.get("model") or _GEMINI_IMAGE_MODELS[0]).strip()
        full_prompt = prompt if not negative_prompt else f"{prompt}\nAvoid: {negative_prompt}"

        ladder = [chosen] + [m for m in _ALL_MODELS if m != chosen]
        last_err: Exception | None = None
        for model in ladder:
            _check_cancel(cancel_event)
            try:
                if model.startswith("imagen"):
                    return self._generate_imagen(
                        client, model, prompt, negative_prompt, aspect_ratio, n, cancel_event
                    )
                return self._generate_gemini_native(
                    client, model, full_prompt, aspect_ratio, n, cancel_event
                )
            except InterruptedError:
                raise
            except Exception as e:
                last_err = e
                msg = str(e).lower()
                if "api key" in msg or "api_key_invalid" in msg:
                    raise RuntimeError(f"Gemini API key was rejected: {e}") from e
                continue
        raise RuntimeError(f"All Gemini image models failed: {last_err}")

    def edit(self, image_bytes: bytes, prompt: str, *, negative_prompt: str = "",
             width: int = 1024, height: int = 1024, aspect_ratio: str = "1:1",
             n: int = 1, timeout: float = 90.0, cancel_event: Any = None) -> ImageResult:
        from PIL import Image

        client = self._client(timeout)
        pil_img = Image.open(io.BytesIO(image_bytes))
        instruction = (
            f"Edit this image according to the instruction while preserving all unaffected "
            f"parts, composition, lighting, and identity as closely as possible.\n"
            f"Instruction: {prompt}"
        )
        if negative_prompt:
            instruction += f"\nAvoid: {negative_prompt}"

        chosen = str(self._cfg.get("model") or _GEMINI_IMAGE_MODELS[0]).strip()
        # Imagen generate-only models cannot perform multimodal generate_content edits
        ladder = ([chosen] if not chosen.startswith("imagen") else []) + [
            m for m in _GEMINI_IMAGE_MODELS if m != chosen
        ]
        last_err: Exception | None = None
        for model in ladder:
            _check_cancel(cancel_event)
            try:
                return self._generate_gemini_native(
                    client, model, [instruction, pil_img], aspect_ratio, n, cancel_event
                )
            except InterruptedError:
                raise
            except Exception as e:
                last_err = e
                continue
        raise RuntimeError(f"Gemini image edit failed: {last_err}")


def _make(cfg: dict) -> _GeminiImageProvider:
    return _GeminiImageProvider(cfg)


PROVIDER = {
    "id": "image_gemini",
    "kind": "image",
    "label": "Google Gemini / Imagen",
    "hint": "Gemini 2.5 Flash Image (generate + edit) · Imagen 3/4",
    "requires": ("google.genai",),
    "install": "google-genai",
    "catalog": (
        {
            "id": "gemini_image",
            "label": "Gemini Image (Generate & Edit)",
            "note": "Uses existing Gemini API key",
            "local": False,
            "values": {"model": _GEMINI_IMAGE_MODELS[0]},
        },
        {
            "id": "imagen",
            "label": "Google Imagen 3 / 4",
            "note": "High-res text-to-image + negative prompt",
            "local": False,
            "values": {"model": _IMAGEN_MODELS[0]},
        },
    ),
    "needs": (
        Field("model", "Model", kind="choice", default=_GEMINI_IMAGE_MODELS[0],
              choices=_ALL_MODELS),
        Field("api_key", "Gemini API key override", kind="secret", required=False,
              hint="Leave blank to reuse your main JARVIS Gemini API key"),
    ),
    "caps": {"generate": True, "edit": True, "negative_prompt": True, "variations": True},
    "factory": _make,
}
