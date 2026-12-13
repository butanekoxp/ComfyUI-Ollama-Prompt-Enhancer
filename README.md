# ComfyUI Ollama Prompt Enhancer

A ComfyUI custom node that expands a short idea into a detailed generation
prompt using a **local [Ollama](https://ollama.com/) model** — no cloud API,
no API key.

ローカルで動かしている Ollama を使って、短いアイデアを画像・動画生成向けの
詳細なプロンプトに拡張する ComfyUI カスタムノードです。

## Features

- **Ollama Prompt Enhancer** node: sends your text plus a system-prompt
  preset to Ollama's `/api/chat` and outputs the enhanced prompt (and the
  original text, for comparison or fallback wiring).
- **Instruction presets**: drop `.md` files into the `instructions/` folder
  and they appear in the node's dropdown. Bundled presets:
  `default_enhancer.md` (general), `ANIMA.md`, `KREA2.md`, and `MOSS.md`
  (MOSS-Image). Edit them freely, or add your own.
- **✨ Generate now** button: preview the enhanced prompt without queueing
  the workflow. The result is stored in the node and reused on the next run
  (the *generate on run* toggle switches off automatically).
- **Model dropdown**: the `model` field lists the models installed in your
  Ollama instance (queried when ComfyUI starts), so you can pick one
  directly. Use **🔄 Refresh models** after `ollama pull` or when pointing
  at a different Ollama host — no restart needed.
- **Reference image input**: connect an `IMAGE` and a vision-capable model
  (e.g. `llava`, `qwen2.5vl`, `gemma3`) will look at it while writing the
  prompt — handy for "more like this" variations or img2img / video
  first-frame prompts. Batches send up to 4 images, downscaled to 1024px.
- Thinking-model `<think>...</think>` blocks and stray markdown code fences
  are stripped from the output.
- **Instruction Reader (.md)** node: outputs a preset file's contents as
  text, e.g. to feed another LLM node.

## Requirements

- ComfyUI
- [Ollama](https://ollama.com/download) running locally (or reachable on
  your LAN), with at least one model pulled:

```bash
ollama pull llama3.2
```

No extra Python packages are needed — the node only uses the standard
library plus modules ComfyUI already provides (numpy/Pillow for the image
input).

## Installation

Clone into your ComfyUI `custom_nodes` folder and restart ComfyUI:

```bash
cd ComfyUI/custom_nodes
git clone https://github.com/butanekoxp/ComfyUI-Ollama-Prompt-Enhancer.git
```

## Usage

1. Add **Ollama Prompt Enhancer** (category `text/Ollama`).
2. Type a short idea in `text`, pick a `model` from the dropdown,
   and pick an `instruction` preset that matches your target model.
3. Either press **✨ Generate now** to preview, or just queue the workflow
   with *generate on run* enabled.
4. Wire `enhanced_prompt` into your CLIP text encode (or any text input).

### Node inputs

| Input | Description |
|---|---|
| `text` | The idea to expand. Can also be wired from another node. |
| `model` | Ollama model name, e.g. `llama3.2`, `qwen3:8b`. Dropdown of installed models (see 🔄 Refresh models). |
| `image` | Optional reference image (vision models only). **✨ Generate now** can use it too when the source is a Load Image / preview node; other sources apply on workflow run. Text may be left empty when an image is connected. |
| `ollama_url` | Ollama endpoint, default `http://127.0.0.1:11434`. |
| `timeout` | Seconds to wait for Ollama (raise it for large models / first load). |
| `instruction` | System-prompt preset from `instructions/`, or `(none)` for a built-in generic one. |
| `generate_on_run` | On: ask Ollama on every queue. Off: output the stored `enhanced_text`. |
| `enhanced_text` | The latest result; editable, so you can hand-tweak before queueing. |
| `temperature` | Sampling temperature passed to Ollama. |
| `seed` | `-1` = random. |
| `keep_alive` | How long Ollama keeps the model loaded, e.g. `5m`, `0` (unload immediately), `-1` (keep forever). Useful when VRAM is tight and the image model needs the space. |

## Custom instruction presets

Create a `.md` file in `instructions/` describing how the model should
rewrite prompts (role, rules, output format), then restart ComfyUI (or
refresh the node list) and select it in the dropdown. The file content is
sent verbatim as the system prompt.

## Troubleshooting

- **"Could not reach Ollama"** — is Ollama running? Check
  `http://127.0.0.1:11434/api/tags` in a browser. If ComfyUI runs in
  Docker/WSL and Ollama on the host, point `ollama_url` at the host address.
- **Timeouts on the first run** — the model is still loading. Raise
  `timeout`, or press **✨ Generate now** once to warm it up.
- **VRAM contention** — set `keep_alive` to `0` so Ollama unloads before
  the diffusion model runs.

## Security note

The node's helper endpoints ask the ComfyUI server to contact the
`ollama_url` you configure. Like ComfyUI itself, this assumes a trusted
local network — don't expose your ComfyUI instance to the public internet.

## License

MIT
