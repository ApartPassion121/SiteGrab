async function loadAI() {
  try {
    const data = await api("/api/ai/settings");
    const settings = data.settings || {};
    $("ai-enabled").checked = !!settings.enabled;
    $("ai-provider").value = settings.provider === "cloud" ? "cloud" : "local";
    $("ai-base").value = settings.base_url || "";
    $("ai-model").value = settings.model || "";
    $("ai-key").value = "";
    $("ai-key").placeholder = settings.key_set
      ? "Key saved. Leave empty to keep it." : "Paste key for cloud";
    $("ai-fill").disabled = !settings.enabled;
    let text;
    if (!settings.enabled) {
      text = "AI is off. The form works alone.";
    } else if (settings.provider === "cloud" && !settings.key_set) {
      text = "AI is on, but no key is saved. Add a key, then press Save AI settings.";
    } else {
      text = "AI is on with " + (settings.provider === "cloud" ? "a cloud service" : "Ollama on this Mac") + ".";
    }
    $("ai-state").textContent = text;
  } catch (err) {
    $("ai-state").textContent = "Cannot read the AI settings: " + err.message;
  }
}

async function saveAI() {
  $("ai-save").disabled = true;
  const payload = {
    enabled: $("ai-enabled").checked,
    provider: $("ai-provider").value,
    base_url: $("ai-base").value,
    model: $("ai-model").value
  };
  const key = $("ai-key").value.trim();
  if (key) payload.key = key;
  try {
    const data = await api("/api/ai/settings", payload);
    const settings = data.settings || {};
    $("ai-key").value = "";
    $("ai-key").placeholder = settings.key_set
      ? "Key saved. Leave empty to keep it." : "Paste key for cloud";
    $("ai-fill").disabled = !settings.enabled;
    $("ai-state").textContent = settings.enabled
      ? "Saved. AI can fill the form when you ask it."
      : "Saved. AI is off.";
  } catch (err) {
    $("ai-state").textContent = err.message;
  }
  $("ai-save").disabled = false;
}

async function forgetAI() {
  if (!confirm("Remove the AI key from the Keychain?")) return;
  try {
    await api("/api/ai/settings", {forget_key: true});
    $("ai-state").textContent = "Key removed. AI stays off until you add a key and turn it on.";
    loadAI();
  } catch (err) {
    $("ai-state").textContent = err.message;
  }
}

async function fillAI() {
  const template = $("server-template").value;
  if (!template) {
    $("ai-state").textContent = "Choose a template first.";
    return;
  }
  $("ai-fill").disabled = true;
  $("ai-apply").disabled = true;
  $("ai-state").textContent = "Asking the AI…";
  try {
    const data = await api("/api/ai/fill", {
      template: template,
      fields: serverFields(),
      prompt: $("ai-prompt").value
    });
    aiProposal = data.fields || {};
    $("ai-preview").textContent = JSON.stringify(
      {fields: aiProposal, note: data.note || ""}, null, 2);
    $("ai-preview").classList.remove("hidden");
    const count = Object.keys(aiProposal).length;
    $("ai-apply").textContent = count ? "Apply " + count + " field(s)" : "Apply";
    $("ai-apply").disabled = count === 0;
    $("ai-state").textContent = data.note
      ? "AI note: " + data.note + " Check the fields, then press Apply."
      : "Check the fields, then press Apply.";
  } catch (err) {
    $("ai-state").textContent = err.message;
  }
  $("ai-fill").disabled = !$("ai-enabled").checked;
}

function applyAI() {
  const fields = aiProposal || {};
  if (typeof fields.name === "string") $("server-name").value = fields.name;
  if (fields.port !== undefined) $("server-port").value = fields.port;
  if (typeof fields.target === "string") $("server-target").value = fields.target;
  if (typeof fields.start === "string") $("server-start").value = fields.start;
  if (fields.spa !== undefined) $("server-spa").checked = !!fields.spa;
  if (fields.read_only !== undefined) $("server-readonly").checked = !!fields.read_only;
  $("ai-preview").classList.add("hidden");
  $("ai-apply").disabled = true;
  $("ai-state").textContent = "Applied. Check the fields, then press Add server.";
}

