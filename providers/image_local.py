"""
providers/image_local.py — Local Self-Hosted Image Generation & Editing Providers.

Supports:
- Automatic1111 / Forge / SD.Next WebUI (/sdapi/v1/txt2img & img2img)
- ComfyUI (/upload/image, /prompt, /history, /view)

All inference stays 100% local on the user's own hardware.
"""
from __future__ import annotations

import base64
import io
import time
import uuid
from importlib.util import find_spec
from typing import Any

from .base import Field, ImageResult


def available() -> bool:
    return find_spec("httpx") is not None


def _check_cancel(cancel_event: Any) -> None:
    if cancel_event is not None and getattr(cancel_event, "is_set", lambda: False)():
        raise InterruptedError("Image generation cancelled by user.")


def _align8(n: int) -> int:
    return max(256, min(2048, (int(n) // 8) * 8))


class _LocalImageProvider:
    def __init__(self, cfg: dict):
        self._cfg = dict(cfg)
        self._backend = str(cfg.get("backend") or "sd_webui").strip().lower()
        self.caps = {
            "generate": True,
            "edit": True,
            "negative_prompt": True,
            "variations": True,
            "local": True,
        }

    def _base(self) -> str:
        default = "http://127.0.0.1:8188" if self._backend == "comfyui" else "http://127.0.0.1:7860"
        return str(self._cfg.get("base_url") or default).strip().rstrip("/")

    def models(self, timeout: float = 6.0) -> list[str]:
        import httpx
        base = self._base()
        try:
            with httpx.Client(timeout=timeout) as client:
                if self._backend == "comfyui":
                    r = client.get(f"{base}/object_info/CheckpointLoaderSimple")
                    if r.status_code == 200:
                        info = r.json()
                        ckpts = (info.get("CheckpointLoaderSimple", {})
                                 .get("input", {})
                                 .get("required", {})
                                 .get("ckpt_name", [[]])[0])
                        return [str(c) for c in ckpts]
                else:
                    r = client.get(f"{base}/sdapi/v1/sd-models")
                    if r.status_code == 200:
                        return [str(m.get("model_name") or m.get("title")) for m in r.json() if m]
        except Exception:
            pass
        return []

    def probe(self) -> tuple[bool, str]:
        import httpx
        base = self._base()
        try:
            with httpx.Client(timeout=5.0) as client:
                path = "/system_stats" if self._backend == "comfyui" else "/sdapi/v1/sd-models"
                r = client.get(f"{base}{path}")
                if r.status_code == 200:
                    return True, f"Connected to {self._backend} at {base}"
                return False, f"HTTP {r.status_code} from {base}"
        except Exception as e:
            return False, f"Local server unreachable at {base}: {e}"

    def _sd_generate(self, prompt: str, negative_prompt: str, width: int, height: int,
                     n: int, timeout: float, cancel_event: Any,
                     init_b64: str = "") -> ImageResult:
        import httpx
        _check_cancel(cancel_event)
        base = self._base()
        steps = max(1, min(80, int(self._cfg.get("steps") or 24)))
        cfg_scale = float(self._cfg.get("cfg_scale") or 7.0)
        denoising = float(self._cfg.get("denoising_strength") or 0.65)
        body: dict[str, Any] = {
            "prompt": prompt,
            "negative_prompt": negative_prompt or "blurry, low quality, distorted, watermark",
            "width": _align8(width),
            "height": _align8(height),
            "batch_size": max(1, min(4, int(n or 1))),
            "steps": steps,
            "cfg_scale": cfg_scale,
        }
        model = str(self._cfg.get("model") or "").strip()
        if model:
            body["override_settings"] = {"sd_model_checkpoint": model}

        endpoint = "/sdapi/v1/txt2img"
        if init_b64:
            endpoint = "/sdapi/v1/img2img"
            body["init_images"] = [init_b64]
            body["denoising_strength"] = denoising

        with httpx.Client(timeout=timeout) as client:
            r = client.post(f"{base}{endpoint}", json=body)
            _check_cancel(cancel_event)
            if r.status_code >= 400:
                raise RuntimeError(f"SD WebUI error ({r.status_code}): {r.text[:240]}")
            imgs = [base64.b64decode(b) for b in (r.json().get("images") or [])[:4]]

        if not imgs:
            raise RuntimeError("SD WebUI returned no images.")
        return ImageResult(images=imgs, mime_type="image/png",
                           provider_id="image_local@sd_webui", model=model or "sd-webui")

    def _comfy_generate(self, prompt: str, negative_prompt: str, width: int, height: int,
                        n: int, timeout: float, cancel_event: Any,
                        init_bytes: bytes = b"") -> ImageResult:
        import httpx
        _check_cancel(cancel_event)
        base = self._base()
        ckpt = str(self._cfg.get("model") or "").strip()
        if not ckpt:
            found = self.models(timeout=5.0)
            if not found:
                raise RuntimeError("No ComfyUI checkpoint model found or ComfyUI is not running.")
            ckpt = found[0]

        steps = max(1, min(80, int(self._cfg.get("steps") or 20)))
        cfg_scale = float(self._cfg.get("cfg_scale") or 7.0)
        denoising = float(self._cfg.get("denoising_strength") or 0.65)
        seed = int(time.time() * 1000) % 2_147_483_647
        batch = max(1, min(4, int(n or 1)))
        client_id = str(uuid.uuid4())

        with httpx.Client(timeout=timeout) as client:
            if init_bytes:
                up = client.post(
                    f"{base}/upload/image",
                    files={"image": (f"jarvis_{seed}.png", init_bytes, "image/png")},
                    data={"overwrite": "true"},
                )
                up.raise_for_status()
                up_name = up.json().get("name")
                latent_node = {
                    "inputs": {"pixels": ["10", 0], "vae": ["4", 2]},
                    "class_type": "VAEEncode",
                }
                load_node = {"inputs": {"image": up_name}, "class_type": "LoadImage"}
                denoise_val = denoising
            else:
                latent_node = {
                    "inputs": {"width": _align8(width), "height": _align8(height), "batch_size": batch},
                    "class_type": "EmptyLatentImage",
                }
                load_node = None
                denoise_val = 1.0

            workflow: dict[str, Any] = {
                "3": {
                    "inputs": {
                        "seed": seed, "steps": steps, "cfg": cfg_scale,
                        "sampler_name": "euler", "scheduler": "normal", "denoise": denoise_val,
                        "model": ["4", 0], "positive": ["6", 0], "negative": ["7", 0],
                        "latent_image": ["5", 0],
                    },
                    "class_type": "KSampler",
                },
                "4": {"inputs": {"ckpt_name": ckpt}, "class_type": "CheckpointLoaderSimple"},
                "5": latent_node,
                "6": {"inputs": {"text": prompt, "clip": ["4", 1]}, "class_type": "CLIPTextEncode"},
                "7": {"inputs": {"text": negative_prompt or "blurry, low quality", "clip": ["4", 1]},
                      "class_type": "CLIPTextEncode"},
                "8": {"inputs": {"samples": ["3", 0], "vae": ["4", 2]}, "class_type": "VAEDecode"},
                "9": {"inputs": {"filename_prefix": "JARVIS", "images": ["8", 0]}, "class_type": "SaveImage"},
            }
            if load_node:
                workflow["10"] = load_node

            res = client.post(f"{base}/prompt", json={"prompt": workflow, "client_id": client_id})
            res.raise_for_status()
            prompt_id = res.json()["prompt_id"]

            deadline = time.monotonic() + timeout
            images: list[bytes] = []
            while time.monotonic() < deadline:
                _check_cancel(cancel_event)
                h = client.get(f"{base}/history/{prompt_id}")
                if h.status_code == 200:
                    hist = h.json().get(prompt_id)
                    if hist and hist.get("outputs"):
                        for node_out in hist["outputs"].values():
                            for item in node_out.get("images") or []:
                                vr = client.get(
                                    f"{base}/view",
                                    params={
                                        "filename": item["filename"],
                                        "subfolder": item.get("subfolder", ""),
                                        "type": item.get("type", "output"),
                                    },
                                )
                                vr.raise_for_status()
                                images.append(vr.content)
                        break
                time.sleep(0.5)

        if not images:
            raise RuntimeError("ComfyUI timed out before returning an image.")
        return ImageResult(images=images, mime_type="image/png",
                           provider_id="image_local@comfyui", model=ckpt)

    def generate(self, prompt: str, *, negative_prompt: str = "",
                 width: int = 1024, height: int = 1024, aspect_ratio: str = "1:1",
                 n: int = 1, timeout: float = 120.0, cancel_event: Any = None) -> ImageResult:
        if self._backend == "comfyui":
            return self._comfy_generate(prompt, negative_prompt, width, height, n, timeout, cancel_event)
        return self._sd_generate(prompt, negative_prompt, width, height, n, timeout, cancel_event)

    def edit(self, image_bytes: bytes, prompt: str, *, negative_prompt: str = "",
             width: int = 1024, height: int = 1024, aspect_ratio: str = "1:1",
             n: int = 1, timeout: float = 120.0, cancel_event: Any = None) -> ImageResult:
        from PIL import Image
        pil_img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        buf = io.BytesIO()
        pil_img.save(buf, format="PNG")
        png_bytes = buf.getvalue()

        if self._backend == "comfyui":
            return self._comfy_generate(
                prompt, negative_prompt, pil_img.width, pil_img.height,
                n, timeout, cancel_event, init_bytes=png_bytes
            )
        b64 = base64.b64encode(png_bytes).decode("ascii")
        return self._sd_generate(
            prompt, negative_prompt, pil_img.width, pil_img.height,
            n, timeout, cancel_event, init_b64=b64
        )


def _make(cfg: dict) -> _LocalImageProvider:
    return _LocalImageProvider(cfg)


PROVIDER = {
    "id": "image_local",
    "kind": "image",
    "label": "Local Image Server (SD / ComfyUI)",
    "hint": "Automatic1111 / Forge / SD.Next · ComfyUI (100% offline)",
    "requires": ("httpx",),
    "install": "httpx",
    "catalog": (
        {
            "id": "sd_webui",
            "label": "Automatic1111 / Forge / SD.Next",
            "note": "Local Stable Diffusion API (:7860)",
            "local": True,
            "values": {"backend": "sd_webui", "base_url": "http://127.0.0.1:7860"},
        },
        {
            "id": "comfyui",
            "label": "ComfyUI",
            "note": "Local ComfyUI workflow API (:8188)",
            "local": True,
            "values": {"backend": "comfyui", "base_url": "http://127.0.0.1:8188"},
        },
    ),
    "needs": (
        Field("backend", "Backend", default="sd_webui"),
        Field("base_url", "Server URL", default="http://127.0.0.1:7860"),
        Field("model", "Checkpoint model", kind="choice", default="", required=False),
        Field("steps", "Sampling steps", default="24", required=False, advanced=True),
        Field("cfg_scale", "CFG scale", default="7.0", required=False, advanced=True),
        Field("denoising_strength", "Edit denoising strength (0.1–0.95)",
              default="0.65", required=False, advanced=True),
    ),
    "caps": {"generate": True, "edit": True, "negative_prompt": True, "variations": True},
    "factory": _make,
}
