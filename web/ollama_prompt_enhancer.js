import { app } from "../../scripts/app.js";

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

      // ---- Generate now (no workflow run needed) ----
      const genBtn = node.addWidget("button", "✨ Generate now", null, async () => {
        if (genBtn._busy) return;
        genBtn._busy = true;
        const label = genBtn.name;
        genBtn.name = "⏳ Generating...";
        node.setDirtyCanvas(true, true);
        try {
          const body = {
            text: getText(),
            model: getW("model")?.value,
            ollama_url: getW("ollama_url")?.value,
            timeout: getW("timeout")?.value,
            instruction: getW("instruction")?.value,
            temperature: getW("temperature")?.value ?? 0.7,
            seed: getW("seed")?.value ?? -1,
            keep_alive: getW("keep_alive")?.value ?? "5m",
          };
          const resp = await fetch("/ollama_prompt_enhancer/generate", {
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

      // ---- Pick model from the running Ollama instance ----
      node.addWidget("button", "📋 Pick model", null, async () => {
        try {
          const url = encodeURIComponent(getW("ollama_url")?.value ?? "");
          const resp = await fetch(`/ollama_prompt_enhancer/models?url=${url}`);
          const data = await resp.json();
          if (!data.ok) throw new Error(data.error);
          if (!data.models.length) {
            notify("warn", "Ollama Prompt Enhancer", "No models found. Try `ollama pull <model>`.");
            return;
          }
          new LiteGraph.ContextMenu(data.models, {
            event: app.canvas.last_mouse_event ?? window.event,
            callback: (value) => {
              const w = getW("model");
              if (w) w.value = value;
              node.setDirtyCanvas(true, true);
            },
          });
        } catch (e) {
          notify("error", "Ollama Prompt Enhancer", String(e.message ?? e));
        }
      });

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
