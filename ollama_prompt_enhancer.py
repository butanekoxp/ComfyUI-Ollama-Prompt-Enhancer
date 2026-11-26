import asyncio
import hashlib
import json
import os
import re
import socket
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


def resolve_instruction(instruction):
    """Reads the chosen .md file from the instructions folder."""
    if not instruction or instruction == NONE_CHOICE:
        return FALLBACK_SYSTEM
    path = os.path.join(INSTRUCTIONS_DIR, os.path.basename(instruction))
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Instruction file not found: {path}")

    with open(path, "r", encoding="utf-8") as f:
        content = f.read().strip()
    return content or FALLBACK_SYSTEM


def _base(url):
    return (url or DEFAULT_URL).strip().rstrip("/")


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
    return sorted(m["name"] for m in data.get("models", []))


def generate_prompt(text, model, ollama_url, timeout, instruction,
                    temperature, seed, keep_alive):
    text = (text or "").strip()
    if not text:
        return ""
    if not (model or "").strip():
        raise ValueError("Please enter an Ollama model name")

    system_prompt = resolve_instruction(instruction)

    options = {"temperature": float(temperature)}
    if int(seed) >= 0:
        options["seed"] = int(seed)

    payload = {
        "model": model.strip(),
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": text},
        ],
        "stream": False,
        "options": options,
    }
    if (keep_alive or "").strip():
        payload["keep_alive"] = keep_alive.strip()

    data = _post_json(_base(ollama_url) + "/api/chat", payload, int(timeout))
    content = (data.get("message") or {}).get("content", "")

    # strip reasoning blocks from thinking models
    content = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL | re.IGNORECASE)
    content = content.strip()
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
    CATEGORY = "text/Ollama"
    FUNCTION = "run"
    RETURN_TYPES = ("STRING", "STRING")
    RETURN_NAMES = ("enhanced_prompt", "original_text")

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "text": ("STRING", {"multiline": True, "default": ""}),
                "model": ("STRING", {"default": "llama3.2"}),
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
                "temperature": ("FLOAT", {"default": 0.7, "min": 0.0, "max": 2.0, "step": 0.05}),
                "seed": ("INT", {"default": -1, "min": -1, "max": 2**31 - 1,
                                 "tooltip": "-1 = random"}),
                "keep_alive": ("STRING", {"default": "5m",
                                          "tooltip": "How long Ollama keeps the model loaded (e.g. 5m, 0, -1)"}),
            },
        }

    @classmethod
    def IS_CHANGED(cls, text, enhanced_text, generate_on_run, **kwargs):
        if generate_on_run:
            return float("nan")  # always re-run, LLM output is non-deterministic
        return hashlib.sha256((text + "\x00" + enhanced_text).encode("utf-8")).hexdigest()

    def run(self, text, model, ollama_url, timeout, instruction, generate_on_run,
            enhanced_text, temperature=0.7, seed=-1, keep_alive="5m"):
        if not generate_on_run and enhanced_text.strip():
            result = enhanced_text.strip()
        else:
            result = generate_prompt(text, model, ollama_url, timeout, instruction,
                                     temperature, seed, keep_alive)
        return {"ui": {"enhanced_text": [result]}, "result": (result, text)}


class InstructionReader:
    """Reads a .md file from the instructions folder and outputs it as text."""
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
            return str(os.path.getmtime(path))
        except OSError:
            return float("nan")

    def run(self, instruction):
        if not instruction or instruction == NONE_CHOICE:
            return ("",)
        path = os.path.join(INSTRUCTIONS_DIR, os.path.basename(instruction))
        if not os.path.isfile(path):
            raise FileNotFoundError(f"Instruction file not found: {path}")
        with open(path, "r", encoding="utf-8") as f:
            return (f.read().strip(),)


NODE_CLASS_MAPPINGS = {
    "OllamaPromptEnhancer": OllamaPromptEnhancer,
    "OllamaInstructionReader": InstructionReader,
}
NODE_DISPLAY_NAME_MAPPINGS = {
    "OllamaPromptEnhancer": "Ollama Prompt Enhancer",
    "OllamaInstructionReader": "Instruction Reader (.md)",
}
