(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (value) => String(value == null ? "" : value)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");

  function setError(text) {
    const node = $("error");
    node.textContent = text || "";
    node.classList.toggle("hidden", !text);
  }

  function detailText(detail) {
    if (!detail) return "请求失败";
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail.failures)) return detail.failures.join("；");
    return detail.message || JSON.stringify(detail);
  }

  async function loadSample() {
    const response = await fetch("/sample");
    const sample = await response.json();
    $("case-json").value = JSON.stringify(sample, null, 2);
    $("result-badge").textContent = "样例已载入";
    setError("");
  }

  function render(review) {
    const facts = review.facts;
    const counts = facts.counts;
    const scores = facts.scores;
    const plan = review.agent_plan || {};
    $("result-badge").textContent = "已生成";
    $("review-result").classList.remove("empty");
    $("review-result").innerHTML =
      "<h3>" + esc(review.review_id) + "</h3>" +
      "<p class='muted'>" + esc(review.title) + " · " + esc(review.status) + "</p>" +
      "<p>字数 " + counts.words + "｜段落 " + counts.paragraphs + "｜句子 " + counts.sentences +
      "｜问题 " + counts.problems + " 处（阻断 " + counts.blocking + " / 提醒 " + counts.reminders +
      "）｜总分 " + scores.total + "（" + esc(scores.band) + "）</p>" +
      "<div class='inline'><a class='button small primary' href='/detail/" +
      encodeURIComponent(review.review_id) + "'>打开批注稿</a>" +
      "<span class='muted'>门禁 " + review.gate.checks_count + " 项全过</span></div>";
    $("plan-summary").innerHTML = "<h3>证据规划</h3><ol>" +
      (plan.trace || []).map((step) =>
        "<li>" + esc(step.action === "tool" ? "查 " + step.tool : "给出批注稿") +
        "（" + (step.ok ? "成功" : "失败") + "）：" + esc(step.reason || "") + "</li>"
      ).join("") + "</ol><p class='muted'>" +
      (plan.step_count || 0) + " 步，" + (plan.tool_calls || 0) + " 次工具调用；确认时会逐工具重算。</p>";
  }

  async function runAgent() {
    setError("");
    let payload;
    try {
      payload = JSON.parse($("case-json").value);
    } catch (error) {
      setError("输入不是合法 JSON：" + error.message);
      return;
    }
    $("result-badge").textContent = "运行中";
    const response = await fetch("/agent/reviews", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      $("result-badge").textContent = "未通过";
      setError(detailText(body.detail));
      return;
    }
    render(body);
    refreshHistory();
  }

  async function refreshHistory() {
    const response = await fetch("/reviews");
    const data = await response.json();
    const items = data.reviews || [];
    const list = $("review-list");
    if (!items.length) {
      list.textContent = "暂无批改记录。";
      return;
    }
    list.innerHTML = items.map((item) =>
      "<div class='list-row'><div><a href='/detail/" + encodeURIComponent(item.review_id) + "'>" +
      esc(item.review_id) + "</a><br><small>" + esc(item.case_id) + " · " + esc(item.status) +
      " · 总分 " + item.total + "（" + esc(item.band) + "）</small></div><small>" +
      esc(item.updated_at) + "</small></div>"
    ).join("");
  }

  $("load-sample").addEventListener("click", loadSample);
  $("run-agent").addEventListener("click", runAgent);
  refreshHistory();
})();
