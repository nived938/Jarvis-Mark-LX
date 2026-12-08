"""Tests for JARVIS AI Image Generation & Editing Studio:
    python -m core._image_studio_tests

Covers:
- Provider discovery (`providers.registry.discover("image")`) and `config_manager`
- Every image provider (`image_gemini`, `image_openai`, `image_local` SD/ComfyUI)
- Unsupported text-only provider detection (`ollama`, `groq`, `deepseek`, etc.)
- Text-to-image (styles, dimensions, aspect ratios, negative prompts, 3 variations)
- Image editing (never overwrites original, preserves source reference, cloud consent)
- Cancellation, timeouts/provider errors, security validation (format/corrupt/size)
- Image saving, history persistence, reopening, exporting, regenerating, deleting
- Offscreen Qt rendering for `ImageStudioBoard` and `ProvidersOverlay`
"""
from __future__ import annotations

import base64
import io
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image  # noqa: E402
from core import image_studio as S  # noqa: E402
from core.plugin_loader import discover_plugins  # noqa: E402
from memory import config_manager as CM  # noqa: E402
from plugins import generate_image as GI  # noqa: E402
from providers import registry  # noqa: E402
from providers.base import ImageResult  # noqa: E402

PASS = FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"PASS {name}")
    else:
        FAIL += 1
        print(f"FAIL {name} {detail}")


def _png_bytes(color=(40, 120, 220), size=(64, 64)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def main() -> None:
    # 1. Registry & Plugin discovery
    decls = registry.discover("image")
    ids = {d["id"] for d in decls}
    check("image providers discovered", {"image_gemini", "image_openai", "image_local"} <= ids, str(ids))

    reg = discover_plugins(Path(__file__).resolve().parent.parent / "plugins", set())
    check("generate_image plugin discovered", reg.has("generate_image"))

    # 2. Unsupported text-only provider detection
    for bad in ("ollama", "openai_compat@ollama", "openai_compat@groq", "deepseek", "tts_piper", "gemini-2.5-flash-lite"):
        err = S.detect_unsupported_provider(bad)
        check(f"detects unsupported '{bad}'", bool(err and "cannot generate" in err.lower()), str(err))
    check("allows image provider id", S.detect_unsupported_provider("image_gemini@gemini_image") is None)

    # 3. Security & file validation
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        bad_txt = d / "fake.txt"
        bad_txt.write_text("not an image", encoding="utf-8")
        ok, msg = S.validate_image_file(bad_txt)
        check("rejects non-image extension", not ok and "Unsupported" in msg, msg)

        corrupt = d / "corrupt.png"
        corrupt.write_bytes(b"not-a-png")
        ok, msg = S.validate_image_file(corrupt)
        check("rejects corrupt image", not ok, msg)

        valid_png = d / "input.png"
        valid_png.write_bytes(_png_bytes((10, 200, 100), (128, 128)))
        ok, msg = S.validate_image_file(valid_png)
        check("accepts valid PNG", ok, msg)

        # 4. Test every image provider directly (mocked network/SDK boundaries)
        sample_png = _png_bytes((200, 80, 40), (64, 64))

        # 4a. image_gemini (Imagen + Gemini native generate & edit)
        gem = registry.build("image_gemini@imagen", {"model": "imagen-3.0-generate-002", "api_key": "fake-key"})
        fake_client = SimpleNamespace(
            models=SimpleNamespace(
                generate_images=lambda **kw: SimpleNamespace(
                    generated_images=[SimpleNamespace(image=SimpleNamespace(image_bytes=sample_png)) for _ in range(3)]
                ),
                generate_content=lambda **kw: SimpleNamespace(
                    candidates=[SimpleNamespace(content=SimpleNamespace(parts=[
                        SimpleNamespace(inline_data=SimpleNamespace(data=sample_png))
                    ]))]
                ),
            )
        )
        with patch.object(gem, "_client", return_value=fake_client):
            res_g = gem.generate("futuristic city", negative_prompt="blur", aspect_ratio="16:9", n=3)
            check("image_gemini Imagen 3 variations", len(res_g.images) == 3 and res_g.provider_id == "image_gemini")
            res_e = gem.edit(sample_png, "remove background")
            check("image_gemini native edit", len(res_e.images) == 1)

        # 4b. image_openai (OpenAI / Together / LocalAI)
        oai = registry.build("image_openai@openai", {
            "base_url": "https://api.openai.com/v1", "model": "gpt-image-1", "api_key": "sk-test"
        })
        b64_png = base64.b64encode(sample_png).decode("ascii")

        class FakeHttpxClient:
            def __init__(self, *a, **kw):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def post(self, url, **kw):
                if url.endswith("/sdapi/v1/txt2img") or url.endswith("/sdapi/v1/img2img"):
                    return SimpleNamespace(status_code=200, json=lambda: {"images": [b64_png]}, text="")
                if url.endswith("/upload/image"):
                    return SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: {"name": "jarvis.png"})
                if url.endswith("/prompt"):
                    return SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: {"prompt_id": "pid1"})
                return SimpleNamespace(status_code=200, json=lambda: {"data": [{"b64_json": b64_png}]}, text="")
            def get(self, url, **kw):
                if "/history/" in url:
                    return SimpleNamespace(status_code=200, json=lambda: {
                        "pid1": {"outputs": {"9": {"images": [{"filename": "out.png", "subfolder": "", "type": "output"}]}}}
                    })
                if url.endswith("/view"):
                    return SimpleNamespace(status_code=200, raise_for_status=lambda: None, content=sample_png)
                return SimpleNamespace(status_code=200, json=lambda: {"data": [{"id": "gpt-image-1"}]})

        with patch("httpx.Client", FakeHttpxClient):
            res_o = oai.generate("cinematic wallpaper", width=1344, height=768, n=1)
            check("image_openai generate", len(res_o.images) == 1)
            res_oe = oai.edit(sample_png, "make it 3D")
            check("image_openai edit", len(res_oe.images) == 1)

            # 4c. image_local SD WebUI
            sd = registry.build("image_local@sd_webui", {"backend": "sd_webui", "base_url": "http://127.0.0.1:7860"})
            res_sd = sd.generate("robot portrait", negative_prompt="ugly")
            check("image_local sd_webui generate", len(res_sd.images) == 1 and sd.caps["local"] is True)
            res_sde = sd.edit(sample_png, "turn into watercolor")
            check("image_local sd_webui edit", len(res_sde.images) == 1)

            # 4d. image_local ComfyUI
            comfy = registry.build("image_local@comfyui", {
                "backend": "comfyui", "base_url": "http://127.0.0.1:8188", "model": "v1-5.safetensors"
            })
            res_cf = comfy.generate("cyberpunk street")
            check("image_local comfyui generate", len(res_cf.images) == 1)
            res_cfe = comfy.edit(sample_png, "add neon rain")
            check("image_local comfyui edit", len(res_cfe.images) == 1)

        # 5. End-to-end ImageStudioController (save, history, reopen, export, regenerate, delete, cancel, fail)
        out_dir = d / "studio_out"
        studio = S.ImageStudioController()

        class FakeProvider:
            caps = {"local": True}
            def generate(self, prompt, *, negative_prompt="", width=1024, height=1024,
                         aspect_ratio="1:1", n=1, timeout=90.0, cancel_event=None):
                return ImageResult(
                    images=[_png_bytes((i * 50, 100, 180), (64, 64)) for i in range(1, n + 1)],
                    provider_id="image_local@sd_webui",
                    model="fake-sd",
                )
            def edit(self, image_bytes, prompt, *, negative_prompt="", width=1024, height=1024,
                     aspect_ratio="1:1", n=1, timeout=90.0, cancel_event=None):
                return ImageResult(
                    images=[_png_bytes((220, 40, 220), (64, 64))],
                    provider_id="image_local@sd_webui",
                    model="fake-sd",
                )

        with patch.object(S, "get_plugin_config", return_value={"output_dir": str(out_dir)}), \
             patch.object(S, "resolve_image_provider", return_value=("image_local@sd_webui", FakeProvider(), {})):
            # 5a. Generate 3 variations
            r1 = studio.run_job(
                mode="generate", prompt="futuristic city", style="cinematic",
                aspect_ratio="16:9", negative_prompt="fog", variations=3, sync=True,
            )
            check("studio generate 3 variations", r1["ok"] and len(r1["entry"]["files"]) == 3)
            saved_files = r1["entry"]["files"]
            check("all 3 variation files exist on disk", all(Path(f).exists() for f in saved_files))

            # 5b. Reopen history & select variation
            hist = studio.manager.load_history()
            check("history persisted", len(hist) == 1 and hist[0]["style"] == "cinematic")
            picked = studio.select_variation(1)
            check("select variation 2", picked == saved_files[1])

            # 5c. Edit original image without overwriting original
            orig_bytes_before = valid_png.read_bytes()
            r2 = studio.run_job(
                mode="edit", prompt="make it look like a 3D render",
                source_image=str(valid_png), sync=True,
            )
            check("studio edit succeeded", r2["ok"] and len(r2["entry"]["files"]) == 1)
            check("original image preserved untouched", valid_png.read_bytes() == orig_bytes_before)
            check("edited path differs from original", Path(r2["entry"]["files"][0]).resolve() != valid_png.resolve())
            check("compare mode enabled after edit", studio.snapshot()["compare_mode"] is True)

            # 5d. Export & Delete
            export_dst = studio.manager.export_image(r2["entry"]["files"][0], str(d / "exports"))
            check("export image works", export_dst.exists())
            del_msg = studio.manager.delete_image(r2["entry"]["files"][0])
            check("delete image removes file", not Path(r2["entry"]["files"][0]).exists(), del_msg)

            # 5e. Reopen previous entry from history
            first_entry = studio.manager.get_entry(r1["entry"]["id"])
            studio.load_entry(first_entry)
            check("reopen entry restores files", len(studio.snapshot()["files"]) == 3)

            # 5f. Cancellation
            gate = threading.Event()
            class SlowProvider:
                def generate(self, *a, cancel_event=None, **kw):
                    gate.set()
                    for _ in range(40):
                        if cancel_event and cancel_event.is_set():
                            raise InterruptedError("Generation cancelled by user.")
                        time.sleep(0.02)
                    return ImageResult(images=[sample_png])

            with patch.object(S, "resolve_image_provider", return_value=("image_local@sd_webui", SlowProvider(), {})):
                studio.run_job(mode="generate", prompt="slow job", sync=False)
                gate.wait(2.0)
                check("studio cancel interrupts active job", studio.cancel())
                time.sleep(0.15)
                check("studio status becomes CANCELLED", studio.snapshot()["status"] == "CANCELLED")

            # 5g. Provider failure
            class FailingProvider:
                def generate(self, *a, **kw):
                    raise RuntimeError("GPU out of memory")
            with patch.object(S, "resolve_image_provider", return_value=("image_local@sd_webui", FailingProvider(), {})):
                r_fail = studio.run_job(mode="generate", prompt="oom test", sync=True)
                check("provider error captured cleanly", not r_fail["ok"] and "GPU out of memory" in r_fail["error"])
                check("studio status becomes FAILED", studio.snapshot()["status"] == "FAILED")

        # 6. Plugin entrypoint + cloud consent security check
        # Unsupported provider through voice plugin (uses real resolve_image_provider)
        msg_bad = GI.run({"action": "generate", "prompt": "a cat", "provider": "ollama"})
        check("plugin blocks text-only ollama provider", "cannot generate" in msg_bad.lower(), msg_bad)

        with patch.object(GI, "get_plugin_config", return_value={"output_dir": str(out_dir), "auto_open_studio": False}), \
             patch.object(GI, "resolve_image_provider", return_value=("image_gemini@gemini_image", FakeProvider(), {})), \
             patch.object(GI, "STUDIO", studio):
            # Cloud edit without consent when player=None -> blocked
            msg_noconsent = GI.run({"action": "edit", "prompt": "remove bg", "image_path": str(valid_png)})
            check("cloud edit blocked without consent", "without consent" in msg_noconsent.lower(), msg_noconsent)

            # Cloud edit WITH consent=True -> runs async and saves
            msg_ok = GI.run({"action": "edit", "prompt": "remove bg", "image_path": str(valid_png), "consent": True})
            check("cloud edit runs with explicit consent", "editing the image" in msg_ok.lower(), msg_ok)
            time.sleep(0.25)

    # 7. Offscreen Qt rendering test for ImageStudioBoard & ProvidersOverlay
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtGui import QImage, QPainter
    from plugins._image_studio_panel import ImageStudioBoard
    from gui.providers_panel import ProvidersOverlay

    app = QApplication.instance() or QApplication([])
    board = ImageStudioBoard((56, 214, 255))
    board.resize(960, 600)
    canvas = QImage(960, 600, QImage.Format.Format_ARGB32)
    painter = QPainter(canvas)
    board.draw(painter, 0.016, time.time())
    painter.end()
    check("ImageStudioBoard paints offscreen without error", True)

    overlay = ProvidersOverlay()
    check("ProvidersOverlay renders IMAGE GENERATION box", hasattr(overlay, "_image_combo"))
    overlay.close()
    board.close()
    app.processEvents()

    print(f"\n{PASS} passed, {FAIL} failed")
    assert FAIL == 0, f"{FAIL} test(s) failed"


if __name__ == "__main__":
    main()
