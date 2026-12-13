import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

const NODE_NAME = "OllamaPromptEnhancer";

function notify(severity, summary, detail) {
  const toast = app.extensionManager?.toast;
  if (toast?.add) {
    toast.add({ severity, summary, detail, life: 6000 });
  } else {
    alert(`${summary}\n${detail ?? ""}`);
  }
}

app.registerExtension({
  name: "Comfy.OllamaPromptEnhancer",

  async beforeRegisterNodeDef(nodeType, nodeData) {
    if (nodeData.name !== NODE_NAME) return;

    const onNodeCreated = nodeType.prototype.onNodeCreated;
    nodeType.prototype.onNodeCreated = function () {
      const r = onNodeCreated?.apply(this, arguments);
      const node = this;
      const getW = (name) => node.widgets?.find((w) => w.name === name);

      // If "text" is wired to another node, try to read that node's value.
      const getText = () => {
        try {
          const idx = node.inputs?.findIndex((i) => i.name === "text");
          if (idx >= 0 && node.inputs[idx].link != null) {
            const up = node.getInputNode(idx);
            const w = up?.widgets?.find((x) => typeof x.value === "string");
            if (w) return w.value;
          }
        } catch (e) {}
        return getW("text")?.value ?? "";
      };

      // Best-effort: get the connected reference image for Generate now.
      // Works when the source is a Load Image node (file on the server) or
      // a node showing a preview. Other sources (VAE decode etc.) only
      // exist during a workflow run, so those return base64=null.
      const blobToBase64 = (blob) => new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result).split(",")[1]);
        reader.onerror = reject;
        reader.readAsDataURL(blob);
      });
      const getConnectedImage = async () => {
        const idx = node.inputs?.findIndex((i) => i.name === "image");
        if (idx == null || idx < 0 || node.inputs[idx].link == null) {
          return { connected: false, base64: null };
        }
        try {
          const up = node.getInputNode(idx);
          const w = up?.widgets?.find(
            (x) => x.name === "image" && typeof x.value === "string" && x.value);
          if (w) {
            let value = w.value;
            let type = "input";
            const m = value.match(/\s\[(input|output|temp)\]$/);
            if (m) {
              type = m[1];
              value = value.slice(0, m.index);
            }
            const parts = value.split(/[\\/]/);
            const filename = parts.pop();
            const subfolder = parts.join("/");
            const resp = await api.fetchApi(
              `/view?filename=${encodeURIComponent(filename)}` +
              `&subfolder=${encodeURIComponent(subfolder)}&type=${type}`);
            if (resp.ok) {
              return { connected: true, base64: await blobToBase64(await resp.blob()) };
            }
          }
          const src = up?.imgs?.[0]?.src;
          if (src) {
            const resp = await fetch(src);
            if (resp.ok) {
              return { connected: true, base64: await blobToBase64(await resp.blob()) };
            }
          }
        } catch (e) {}
        return { connected: true, base64: null };
      };

      // ---- Model dropdown, populated from the running Ollama instance ----
      // The backend already defines `model` as a combo (filled at startup);
      // here we refresh its options from the configured Ollama URL so newly
      // pulled models and non-default hosts show up without a restart.
      const refreshModels = async (notifyOnError = false) => {
        try {
          const url = encodeURIComponent(getW("ollama_url")?.value ?? "");
          const resp = await api.fetchApi(`/ollama_prompt_enhancer/models?url=${url}`);
          const data = await resp.json();
          if (!data.ok) throw new Error(data.error);
          if (!data.models.length) {
            if (notifyOnError) {
              notify("warn", "Ollama Prompt Enhancer",
                     "No models found. Try `ollama pull <model>`.");
            }
            return;
          }
          const w = getW("model");
          if (!w) return;
          const values = [...data.models];
          // Keep the current value selectable even if it is not installed
          // (e.g. a workflow saved on another machine).
          if (w.value && !values.includes(w.value)) values.unshift(w.value);
          w.type = "combo";
          if (Array.isArray(w.options?.values)) {
            // Mutate in place so frontends holding a reference see the update.
            w.options.values.length = 0;
            w.options.values.push(...values);
          } else {
            w.options = { ...(w.options ?? {}), values };
          }
          if (!w.value) w.value = values[0];
          node.setDirtyCanvas(true, true);
          if (notifyOnError) {
            notify("info", "Ollama Prompt Enhancer",
                   `${data.models.length} model(s) loaded into the dropdown.`);
          }
        } catch (e) {
          if (notifyOnError) {
            notify("error", "Ollama Prompt Enhancer", String(e.message ?? e));
          }
        }
      };
      node._refreshOllamaModels = refreshModels;
      refreshModels();

      // Re-populate the dropdown when the Ollama URL changes.
      const urlWidget = getW("ollama_url");
      if (urlWidget) {
        const prevCallback = urlWidget.callback;
        urlWidget.callback = function (...args) {
          prevCallback?.apply(this, args);
          refreshModels();
        };
      }

      // ---- Generate now (no workflow run needed) ----
      const genBtn = node.addWidget("button", "✨ Generate now", null, async () => {
        if (genBtn._busy) return;
        genBtn._busy = true;
        const label = genBtn.name;
        genBtn.name = "⏳ Generating...";
        node.setDirtyCanvas(true, true);
        try {
          const img = await getConnectedImage();
          if (img.connected && !img.base64) {
            notify("warn", "Ollama Prompt Enhancer",
                   "Generate now could not read the connected image (only Load " +
                   "Image / preview sources work). It will be used when the " +
                   "workflow runs.");
          }
          const body = {
            text: getText(),
            images: img.base64 ? [img.base64] : undefined,
            model: getW("model")?.value,
            ollama_url: getW("ollama_url")?.value,
            timeout: getW("timeout")?.value,
            instruction: getW("instruction")?.value,
            temperature: getW("temperature")?.value ?? 0.7,
            seed: getW("seed")?.value ?? -1,
            keep_alive: getW("keep_alive")?.value ?? "5m",
          };
          const resp = await api.fetchApi("/ollama_prompt_enhancer/generate", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
          });
          const data = await resp.json();
          if (!data.ok) throw new Error(data.error);

          const out = getW("enhanced_text");
          if (out) out.value = data.text;
          // keep it so queueing the workflow reuses this result
          const toggle = getW("generate_on_run");
          if (toggle) toggle.value = false;
        } catch (e) {
          notify("error", "Ollama Prompt Enhancer", String(e.message ?? e));
        } finally {
          genBtn.name = label;
          genBtn._busy = false;
          node.setDirtyCanvas(true, true);
        }
      });
      genBtn.serialize = false;

      // ---- Refresh the model dropdown (e.g. after `ollama pull`) ----
      const refreshBtn = node.addWidget("button", "🔄 Refresh models", null, () => {
        refreshModels(true);
      });
      refreshBtn.serialize = false;

      return r;
    };

    // After a workflow is loaded, widget values are restored; re-populate
    // the model dropdown around the restored value.
    const onConfigure = nodeType.prototype.onConfigure;
    nodeType.prototype.onConfigure = function () {
      const r = onConfigure?.apply(this, arguments);
      this._refreshOllamaModels?.();
      return r;
    };

    // Show the latest result in the box after a normal workflow run
    const onExecuted = nodeType.prototype.onExecuted;
    nodeType.prototype.onExecuted = function (message) {
      onExecuted?.apply(this, arguments);
      const v = message?.enhanced_text?.[0];
      if (v !== undefined) {
        const w = this.widgets?.find((x) => x.name === "enhanced_text");
        if (w) w.value = v;
        this.setDirtyCanvas(true, true);
      }
    };
  },
});
