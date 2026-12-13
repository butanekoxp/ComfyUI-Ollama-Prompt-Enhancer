import asyncio
import base64
import hashlib
import io
import json
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

from aiohttp import web
from server import PromptServer

NODE_DIR = os.path.dirname(os.path.abspath(__file__))
INSTRUCTIONS_DIR = os.path.join(NODE_DIR, "instructions")
NONE_CHOICE = "(none)"
DEFAULT_URL = "http://127.0.0.1:11434"

FALLBACK_SYSTEM = (
    "You are a prompt enhancer for image generation. Rewrite the user's text "
    "into a richer, more detailed prompt. Output only the final prompt."
)


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def list_instruction_files():
    os.makedirs(INSTRUCTIONS_DIR, exist_ok=True)
    files = sorted(
        f for f in os.listdir(INSTRUCTIONS_DIR)
        if f.lower().endswith(".md") and os.path.isfile(os.path.join(INSTRUCTIONS_DIR, f))
    )
    return [NONE_CHOICE] + files


def read_instruction_file(instruction):
    """Reads the chosen .md file from the instructions folder ('' for none)."""
    if not instruction or instruction == NONE_CHOICE:
        return ""
    path = os.path.join(INSTRUCTIONS_DIR, os.path.basename(instruction))
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Instruction file not found: {path}")

    with open(path, "r", encoding="utf-8") as f:
        return f.read().strip()


def resolve_instruction(instruction):
    """System prompt for the chosen instruction file, with a fallback."""
    return read_instruction_file(instruction) or FALLBACK_SYSTEM


def _base(url):
    base = (url or DEFAULT_URL).strip().rstrip("/")
    parsed = urllib.parse.urlparse(base)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid Ollama URL: {base!r} (expected e.g. {DEFAULT_URL})")
    return base


def _as_float(value, name):
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number, got {value!r}") from None


def _as_int(value, name):
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            raise ValueError(f"{name} must be a number, got {value!r}") from None


def _parse_keep_alive(keep_alive):
    """Ollama accepts a duration string ('5m') or seconds as a number (0, -1).

    A numeric string like '-1' is not a valid Go duration, so send it as int.
    Returns None when unset.
    """
    value = str(keep_alive or "").strip()
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return value


def _post_json(url, payload, timeout):
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Ollama returned HTTP {e.code}: {body}") from e
    except (socket.timeout, TimeoutError) as e:
        raise RuntimeError(f"Ollama request timed out after {timeout}s") from e
    except urllib.error.URLError as e:
        if isinstance(e.reason, (socket.timeout, TimeoutError)):
            raise RuntimeError(f"Ollama request timed out after {timeout}s") from e
        raise RuntimeError(f"Could not reach Ollama at {url}: {e.reason}") from e


def fetch_models(ollama_url, timeout=5):
    req = urllib.request.Request(_base(ollama_url) + "/api/tags")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        raise RuntimeError(f"Could not fetch models from Ollama: {e}") from e
    names = []
    for m in data.get("models", []) or []:
        if isinstance(m, dict):
            name = m.get("name") or m.get("model")
            if name:
                names.append(name)
    return sorted(names)


_MODEL_CACHE = {"at": 0.0, "models": None}


def model_choices():
    """Installed models for the dropdown, queried from the default Ollama URL.

    INPUT_TYPES is called often (and at startup), so results - including
    failures - are cached for 30s and the query uses a short timeout. The
    frontend Refresh button can still update the list immediately, and
    VALIDATE_INPUTS accepts values outside this list.
    """
    now = time.monotonic()
    if _MODEL_CACHE["models"] is not None and now - _MODEL_CACHE["at"] < 30:
        return list(_MODEL_CACHE["models"])
    try:
        models = fetch_models(DEFAULT_URL, timeout=1.5)
    except Exception:
        models = []
    if not models:
        models = ["llama3.2"]
    _MODEL_CACHE.update(at=now, models=models)
    return list(models)


MAX_IMAGES = 4
MAX_IMAGE_DIMENSION = 1024


def encode_images(image):
    """ComfyUI IMAGE tensor ([B, H, W, C], float 0-1) -> base64 JPEG list.

    Images are downscaled to at most MAX_IMAGE_DIMENSION on the long side;
    vision models resize internally anyway, and this keeps the request small.
    """
    if image is None:
        return []
    try:
        import numpy as np
        from PIL import Image
    except ImportError as e:  # pragma: no cover - both ship with ComfyUI
        raise RuntimeError(f"Image input needs numpy and Pillow: {e}") from e

    array = image
    if hasattr(array, "detach"):  # torch tensor
        array = array.detach().cpu().numpy()
    array = np.asarray(array)
    if array.ndim == 3:
        array = array[None, ...]
    if array.ndim != 4:
        raise ValueError(f"Expected an IMAGE tensor [B, H, W, C], got shape {array.shape}")

    encoded = []
    for frame in array[:MAX_IMAGES]:
        pixels = np.clip(frame[..., :3] * 255.0, 0, 255).astype("uint8")
        pil_image = Image.fromarray(pixels).convert("RGB")
        if max(pil_image.size) > MAX_IMAGE_DIMENSION:
            pil_image.thumbnail((MAX_IMAGE_DIMENSION, MAX_IMAGE_DIMENSION))
        buffer = io.BytesIO()
        pil_image.save(buffer, format="JPEG", quality=90)
        encoded.append(base64.b64encode(buffer.getvalue()).decode("ascii"))
    return encoded


def generate_prompt(text, model, ollama_url, timeout, instruction,
                    temperature, seed, keep_alive, images=None):
    images = [img for img in (images or []) if img]
    text = (text or "").strip()
    if not text and images:
        text = "Create a detailed prompt based on the attached reference image."
    elif text and images:
        # Some presets tell the model to rewrite the text only; make the
        # image's role explicit so it is not ignored.
        text += ("\n\n[The attached image is the visual reference: base the "
                 "prompt on what is actually visible in it, combined with "
                 "the text above.]")
    if not text:
        raise ValueError("Please enter some text to enhance (or connect an image)")
    print(f"[OllamaPromptEnhancer] model={model!r} instruction={instruction!r} "
          f"images={len(images)}")
    if not (model or "").strip():
        raise ValueError("Please enter an Ollama model name")

    system_prompt = resolve_instruction(instruction)
    timeout = max(1, _as_int(timeout, "timeout"))
    seed = _as_int(seed, "seed")

    options = {"temperature": _as_float(temperature, "temperature")}
    if seed >= 0:
        options["seed"] = seed

    user_message = {"role": "user", "content": text}
    if images:
        user_message["images"] = images

    payload = {
        "model": model.strip(),
        "messages": [
            {"role": "system", "content": system_prompt},
            user_message,
        ],
        "stream": False,
        "options": options,
    }
    parsed_keep_alive = _parse_keep_alive(keep_alive)
    if parsed_keep_alive is not None:
        payload["keep_alive"] = parsed_keep_alive

    try:
        data = _post_json(_base(ollama_url) + "/api/chat", payload, timeout)
    except RuntimeError as e:
        if images:
            raise RuntimeError(
                f"{e} (an image is connected - is '{model.strip()}' a "
                "vision-capable model, e.g. llava, qwen2.5vl or gemma3?)"
            ) from e
        raise
    content = (data.get("message") or {}).get("content", "") or ""

    # strip reasoning blocks from thinking models
    content = re.sub(r"<think(?:ing)?>.*?</think(?:ing)?>", "", content,
                     flags=re.DOTALL | re.IGNORECASE)
    content = content.strip()
    # unwrap a lone markdown code fence some models add around the prompt
    fence = re.fullmatch(r"```[^\n]*\n(.*?)\n?```", content, flags=re.DOTALL)
    if fence:
        content = fence.group(1).strip()
    if not content:
        raise RuntimeError("Ollama returned an empty response")
    return content


# --------------------------------------------------------------------------
# HTTP routes (used by the "Generate now" / "Pick model" buttons)
# --------------------------------------------------------------------------
@PromptServer.instance.routes.post("/ollama_prompt_enhancer/generate")
async def api_generate(request):
    try:
        d = await request.json()
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(
            None,
            lambda: generate_prompt(
                d.get("text", ""),
                d.get("model", ""),
                d.get("ollama_url", DEFAULT_URL),
                d.get("timeout", 120),
                d.get("instruction", NONE_CHOICE),
                d.get("temperature", 0.7),
                d.get("seed", -1),
                d.get("keep_alive", "5m"),
                d.get("images") if isinstance(d.get("images"), list) else None,
            ),
        )
        return web.json_response({"ok": True, "text": result})
    except Exception as e:
        return web.json_response({"ok": False, "error": str(e)})


@PromptServer.instance.routes.get("/ollama_prompt_enhancer/models")
async def api_models(request):
    try:
        url = request.rel_url.query.get("url", DEFAULT_URL)
        loop = asyncio.get_running_loop()
        models = await loop.run_in_executor(None, lambda: fetch_models(url))
        return web.json_response({"ok": True, "models": models})
    except Exception as e:
        return web.json_response({"ok": False, "error": str(e)})


# --------------------------------------------------------------------------
# the node
# --------------------------------------------------------------------------
class OllamaPromptEnhancer:
    DESCRIPTION = ("Enhance a prompt with a local Ollama model. Pick a system-prompt "
                   "preset from the instructions folder, optionally connect a reference "
                   "image for vision models, or use the Generate now button to "
                   "preview the result without queueing the workflow.")
    CATEGORY = "text/Ollama"
    FUNCTION = "run"
    RETURN_TYPES = ("STRING", "STRING")
    RETURN_NAMES = ("enhanced_prompt", "original_text")

    @classmethod
    def INPUT_TYPES(cls):
        models = model_choices()
        return {
            "required": {
                "text": ("STRING", {"multiline": True, "default": ""}),
                "model": (models, {
                    "default": "llama3.2" if "llama3.2" in models else models[0],
                    "tooltip": "Models installed in Ollama. Use the Refresh models "
                               "button after pulling a new one."}),
                "ollama_url": ("STRING", {"default": DEFAULT_URL}),
                "timeout": ("INT", {"default": 120, "min": 5, "max": 3600, "step": 5,
                                    "tooltip": "Seconds to wait for Ollama to answer"}),
                "instruction": (list_instruction_files(),),
                "generate_on_run": ("BOOLEAN", {
                    "default": True,
                    "label_on": "generate on run",
                    "label_off": "use stored result",
                    "tooltip": "On: ask Ollama every time the workflow runs. Off: skip Ollama "
                               "and output the text in enhanced_text (e.g. one made with the "
                               "Generate now button)"}),
                "enhanced_text": ("STRING", {"multiline": True, "default": ""}),
            },
            "optional": {
                "image": ("IMAGE", {
                    "tooltip": "Optional reference image for vision-capable models "
                               "(e.g. llava, qwen2.5vl, gemma3). Sent to Ollama as "
                               "base64 JPEG (max 4 images from a batch, downscaled "
                               "to 1024px). Generate now can also use it when the "
                               "source is a Load Image / preview node."}),
                "temperature": ("FLOAT", {"default": 0.7, "min": 0.0, "max": 2.0, "step": 0.05}),
                "seed": ("INT", {"default": -1, "min": -1, "max": 2**31 - 1,
                                 "tooltip": "-1 = random"}),
                "keep_alive": ("STRING", {"default": "5m",
                                          "tooltip": "How long Ollama keeps the model loaded (e.g. 5m, 0, -1)"}),
            },
        }

    @classmethod
    def VALIDATE_INPUTS(cls, model):
        # The dropdown is populated at startup / by the Refresh button, so a
        # model pulled later (or on another Ollama host) may not be in the
        # list yet. Accept any name; Ollama itself reports unknown models.
        return True

    @classmethod
    def IS_CHANGED(cls, text, enhanced_text, generate_on_run, **kwargs):
        if generate_on_run or not (enhanced_text or "").strip():
            # Always re-run: LLM output is non-deterministic. The empty
            # enhanced_text case also generates (see run()), so it must not
            # be cached either.
            return float("nan")
        return hashlib.sha256((text + "\x00" + enhanced_text).encode("utf-8")).hexdigest()

    def run(self, text, model, ollama_url, timeout, instruction, generate_on_run,
            enhanced_text, image=None, temperature=0.7, seed=-1, keep_alive="5m"):
        if not generate_on_run and enhanced_text.strip():
            if image is not None:
                print("[OllamaPromptEnhancer] generate_on_run is off and a stored "
                      "result exists, so the connected image is not used. "
                      "Turn generate_on_run on to include it.")
            result = enhanced_text.strip()
        else:
            result = generate_prompt(text, model, ollama_url, timeout, instruction,
                                     temperature, seed, keep_alive,
                                     images=encode_images(image))
        return {"ui": {"enhanced_text": [result]}, "result": (result, text)}


class InstructionReader:
    """Reads a .md file from the instructions folder and outputs it as text."""
    DESCRIPTION = ("Output the contents of a .md file from the instructions folder, "
                   "e.g. to feed it into another LLM node as a system prompt.")
    CATEGORY = "text/Ollama"
    FUNCTION = "run"
    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("text",)

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "instruction": (list_instruction_files(),),
            },
        }

    @classmethod
    def IS_CHANGED(cls, instruction):
        # re-read whenever the file is edited on disk
        if not instruction or instruction == NONE_CHOICE:
            return ""
        path = os.path.join(INSTRUCTIONS_DIR, os.path.basename(instruction))
        try:
            st = os.stat(path)
            return f"{st.st_mtime_ns}:{st.st_size}"
        except OSError:
            return float("nan")

    def run(self, instruction):
        return (read_instruction_file(instruction),)


NODE_CLASS_MAPPINGS = {
    "OllamaPromptEnhancer": OllamaPromptEnhancer,
    "OllamaInstructionReader": InstructionReader,
}
NODE_DISPLAY_NAME_MAPPINGS = {
    "OllamaPromptEnhancer": "Ollama Prompt Enhancer",
    "OllamaInstructionReader": "Instruction Reader (.md)",
}
