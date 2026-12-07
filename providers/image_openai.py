"""
providers/image_openai.py — OpenAI-Compatible Image Generation & Editing Provider.

Covers OpenAI (gpt-image-1 / dall-e-3), Together AI (FLUX), LocalAI, and any
custom /v1/images/generations + /v1/images/edits endpoint using httpx.
"""
from __future__ import annotations

import base64
import io
from importlib.util import find_spec
from typing import Any

from .base import Field, ImageResult


def available() -> bool:
    return find_spec("httpx") is not None


def _check_cancel(cancel_event: Any) -> None:
    if cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)():
        raise InterruptedError("Image generation cancelled by user.")


def _pick_size(width: int, height: int, model: str) -> str:
    m = (model or "").lower()
    if "dall-e-3" in m:
        if width > height:
            return "1792x1024"
        if height > width:
            return "1024x1792"
        return "1024x1024"
    if "gpt-image" in m:
        if width > height:
            return "1536x1024"
        if height > width:
            return "1024x1536"
        return "1024x1024"
    return f"{max(256, min(2048, int(width)))}x{max(256, min(2048, int(height)))}"


class _OpenAIImageProvider:
    def __init__(self, cfg: dict):
        self._cfg = dict(cfg)
        base = str(cfg.get("base_url") or "").lower()
        is_local = any(h in base for h in ("127.0.0.1", "localhost", "::1"))
        self.caps = {
            "generate": True,
            "edit": True,
            "negative_prompt": False,
            "variations": True,
            "local": is_local,
        }

    def _base_and_headers(self) -> tuple[str, dict[str, str]]:
        base = str(self._cfg.get("base_url") or "https://api.openai.com/v1").strip().rstrip("/")
        key = str(self._cfg.get("api_key") or "").strip()
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        return base, headers

    def models(self, timeout: float = 8.0) -> list[str]:
        import httpx
        base, headers = self._base_and_headers()
        try:
            with httpx.Client(timeout=timeout) as client:
                r = client.get(f"{base}/models", headers=headers)
                if r.status_code == 200:
                    data = r.json().get("data") or []
                    ids = [str(x.get("id")) for x in data if x.get("id")]
                    img_ids = [i for i in ids if any(k in i.lower() for k in ("image", "dall-e", "flux", "sd", "diffusion"))]
                    return img_ids or ids[:25]
        except Exception:
            pass
        return ["gpt-image-1", "dall-e-3", "black-forest-labs/FLUX.1-schnell"]

    def probe(self) -> tuple[bool, str]:
        import httpx
        base, headers = self._base_and_headers()
        try:
            with httpx.Client(timeout=8.0) as client:
                r = client.get(f"{base}/models", headers=headers)
                if r.status_code == 200:
                    return True, f"Connected to {base}"
                if r.status_code == 401:
                    return False, "API key rejected (401 Unauthorized)."
                return False, f"HTTP {r.status_code}: {r.text[:120]}"
        except Exception as e:
            return False, f"Cannot reach {base}: {e}"

    def _decode_items(self, client, items: list[dict], cancel_event: Any) -> list[bytes]:
        out: list[bytes] = []
        for item in items:
            _check_cancel(cancel_event)
            if item.get("b64_json"):
                out.append(base64.b64decode(item["b64_json"]))
            elif item.get("url"):
                r = client.get(item["url"])
                r.raise_for_status()
                out.append(r.content)
        return out

    def generate(self, prompt: str, *, negative_prompt: str = "",
                 width: int = 1024, height: int = 1024, aspect_ratio: str = "1:1",
                 n: int = 1, timeout: float = 90.0, cancel_event: Any = None) -> ImageResult:
        import httpx
        _check_cancel(cancel_event)
        base, headers = self._base_and_headers()
        model = str(self._cfg.get("model") or "gpt-image-1").strip()
        size = _pick_size(width, height, model)
        full_prompt = prompt if not negative_prompt else f"{prompt}. Avoid: {negative_prompt}"
        count = max(1, min(4, int(n or 1)))

        # dall-e-3 accepts n=1 per call
        calls = count if "dall-e-3" in model.lower() else 1
        per_call_n = 1 if "dall-e-3" in model.lower() else count

        images: list[bytes] = []
        revised = ""
        with httpx.Client(timeout=timeout) as client:
            for _ in range(calls):
                _check_cancel(cancel_event)
                body: dict[str, Any] = {
                    "model": model,
                    "prompt": full_prompt,
                    "n": per_call_n,
                    "size": size,
                }
                if "gpt-image" not in model.lower():
                    body["response_format"] = "b64_json"
                r = client.post(f"{base}/images/generations", headers=headers, json=body)
                if r.status_code >= 400:
                    raise RuntimeError(f"Image API error ({r.status_code}): {r.text[:240]}")
                payload = r.json()
                data = payload.get("data") or []
                if data and not revised:
                    revised = str(data[0].get("revised_prompt") or "")
                images.extend(self._decode_items(client, data, cancel_event))

        if not images:
            raise RuntimeError("Image API returned no images.")
        return ImageResult(images=images, mime_type="image/png",
                           provider_id="image_openai", model=model, revised_prompt=revised)

    def edit(self, image_bytes: bytes, prompt: str, *, negative_prompt: str = "",
             width: int = 1024, height: int = 1024, aspect_ratio: str = "1:1",
             n: int = 1, timeout: float = 90.0, cancel_event: Any = None) -> ImageResult:
        import httpx
        from PIL import Image
        _check_cancel(cancel_event)
        base, headers = self._base_and_headers()
        headers.pop("Content-Type", None)
        model = str(self._cfg.get("model") or "gpt-image-1").strip()
        if "dall-e-3" in model.lower():
            model = "gpt-image-1"
        size = _pick_size(width, height, model)
        full_prompt = prompt if not negative_prompt else f"{prompt}. Avoid: {negative_prompt}"

        # Normalize input image to PNG RGBA for /images/edits compatibility
        pil_img = Image.open(io.BytesIO(image_bytes)).convert("RGBA")
        buf = io.BytesIO()
        pil_img.save(buf, format="PNG")
        png_bytes = buf.getvalue()

        with httpx.Client(timeout=timeout) as client:
            files = {"image": ("image.png", png_bytes, "image/png")}
            data = {
                "model": model,
                "prompt": full_prompt,
                "n": str(max(1, min(4, int(n or 1)))),
                "size": size,
            }
            r = client.post(f"{base}/images/edits", headers=headers, files=files, data=data)
            if r.status_code >= 400:
                raise RuntimeError(f"Image edit API error ({r.status_code}): {r.text[:240]}")
            payload = r.json()
            images = self._decode_items(client, payload.get("data") or [], cancel_event)

        if not images:
            raise RuntimeError("Image edit API returned no images.")
        return ImageResult(images=images, mime_type="image/png",
                           provider_id="image_openai", model=model)


def _make(cfg: dict) -> _OpenAIImageProvider:
    return _OpenAIImageProvider(cfg)


PROVIDER = {
    "id": "image_openai",
    "kind": "image",
    "label": "OpenAI-Compatible Image API",
    "hint": "OpenAI (gpt-image-1 / DALL·E 3) · Together FLUX · LocalAI",
    "requires": ("httpx",),
    "install": "httpx",
    "catalog": (
        {
            "id": "openai",
            "label": "OpenAI Images (GPT-Image / DALL·E)",
            "note": "Generate & edit via OpenAI API",
            "local": False,
            "values": {"base_url": "https://api.openai.com/v1", "model": "gpt-image-1"},
        },
        {
            "id": "together",
            "label": "Together AI (FLUX)",
            "note": "Fast cloud FLUX image generation",
            "local": False,
            "values": {"base_url": "https://api.together.xyz/v1",
                       "model": "black-forest-labs/FLUX.1-schnell"},
        },
        {
            "id": "localai",
            "label": "LocalAI (local server)",
            "note": "Runs on this machine",
            "local": True,
            "values": {"base_url": "http://127.0.0.1:8080/v1", "model": "stablediffusion"},
        },
        {
            "id": "custom",
            "label": "Custom /v1/images endpoint",
            "note": "Any OpenAI-compatible image server",
            "local": None,
            "values": {"base_url": "http://127.0.0.1:8080/v1", "model": ""},
        },
    ),
    "needs": (
        Field("base_url", "Base URL", default="https://api.openai.com/v1"),
        Field("model", "Model", default="gpt-image-1"),
        Field("api_key", "API key", kind="secret", required=False),
    ),
    "caps": {"generate": True, "edit": True, "negative_prompt": False, "variations": True},
    "factory": _make,
}
