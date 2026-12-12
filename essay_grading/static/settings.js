(() => {
  const $ = (id) => document.getElementById(id);

  function error(text) {
    const node = $("settings-error");
    node.textContent = text || "";
    node.classList.toggle("hidden", !text);
  }

  function render(view) {
    $("settings-source").textContent = view.source === "database" ? "本机 SQLite" : "环境变量";
    $("settings-updated").textContent = view.updated_at || "";
    $("v-source").textContent = view.source;
    $("v-base").textContent = view.base_url || "（空）";
    $("v-model").textContent = view.model || "（空）";
    $("v-key").textContent = view.key_masked || "（未配置）";
    $("v-updated").textContent = view.updated_at || "—";
    $("base-url").value = view.base_url || "";
    $("model-name").value = view.model || "";
  }

  async function load() {
    const response = await fetch("/api/settings");
    if (response.ok) render(await response.json());
  }

  async function save() {
    error("");
    const response = await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        base_url: $("base-url").value.trim(),
        model: $("model-name").value.trim(),
        api_key: $("api-key").value.trim() || null,
      }),
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      error(typeof body.detail === "string" ? body.detail : "保存失败");
      return;
    }
    $("api-key").value = "";
    render(body);
    $("settings-status").textContent = "已保存；密钥只回末四位。";
  }

  async function probe() {
    error("");
    $("settings-status").textContent = "探测中…";
    const response = await fetch("/api/settings/probe", { method: "POST" });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      $("settings-status").textContent = "";
      error(typeof body.detail === "string" ? body.detail : "探测失败");
      return;
    }
    $("settings-status").textContent = "探测成功：" + JSON.stringify(body);
  }

  async function clearKey() {
    error("");
    const response = await fetch("/api/settings/clear-key", { method: "POST" });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      error("清除失败");
      return;
    }
    render(body);
    $("settings-status").textContent = "已清除密钥。";
  }

  $("save-settings").addEventListener("click", save);
  $("probe-settings").addEventListener("click", probe);
  $("clear-key").addEventListener("click", clearKey);
  load();
})();
