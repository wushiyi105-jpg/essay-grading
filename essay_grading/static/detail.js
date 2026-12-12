(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (value) => String(value == null ? "" : value)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
  let current = null;

  function fail(text) {
    const node = $("detail-error");
    node.textContent = text || "";
    node.classList.toggle("hidden", !text);
  }

  function severityTag(severity) {
    if (severity === "阻断") return "<span class='tag high'>阻断</span>";
    if (severity === "提醒") return "<span class='tag'>提醒</span>";
    return "<span class='tag'>无标记</span>";
  }

  function render(review) {
    current = review;
    const facts = review.facts;
    const counts = facts.counts;
    const scores = facts.scores;
    const output = review.output;
    const plan = review.agent_plan || {};
    $("detail-title").textContent = review.title;
    $("detail-sub").textContent = "复核编号 " + review.review_id + " · " + review.status;
    $("detail-badge").textContent = review.status === "confirmed" ? "已定稿" : "待确认";
    $("m-words").textContent = counts.words;
    $("m-paragraphs").textContent = counts.paragraphs;
    $("m-total").textContent = scores.total;
    $("m-band").textContent = scores.band;
    $("m-problems").textContent = counts.problems;
    $("m-severity").textContent = "阻断 " + counts.blocking + " / 提醒 " + counts.reminders;
    $("summary").textContent = output.summary;

    $("dimensions").innerHTML = Object.entries(scores.dimensions).map(([name, value]) =>
      "<div class='action'><div class='head'><b>" + esc(name) + "</b><span class='tag'>" +
      value + " 分</span><span class='tag'>扣 " + scores.penalties[name] + "</span></div></div>"
    ).join("");

    const elements = Object.entries(facts.elements).map(([name, hit]) =>
      esc(name) + (hit ? "✓" : "✗")
    ).join("、");
    $("structure").innerHTML =
      "<div class='action'><p>要素命中：" + elements + "</p><p class='muted'>开头占比 " +
      Math.round(facts.structure.opening_share * 100) + "%｜结尾占比 " +
      Math.round(facts.structure.closing_share * 100) + "%｜离散度 " +
      esc(facts.structure.balance_ratio) + "｜偏短段落 " +
      (esc((facts.structure.thin_paragraphs || []).join("、")) || "无") + "</p></div>";

    $("annotations").innerHTML = output.annotations.map((item) =>
      "<div class='quote'><div class='head'><b>" + esc(item.anchor) + "</b><span class='tag'>" +
      esc(item.level) + "</span></div><p class='said'>「" + esc(item.quote) + "」</p><p>" +
      esc(item.issue) + "</p><p class='muted'>怎么改：" + esc(item.suggestion) + "</p></div>"
    ).join("");

    document.querySelector("#revision-table tbody").innerHTML = output.revisions.map((item) =>
      "<tr><td><strong>" + esc(item.anchor) + "</strong></td><td>" + esc(item.original) +
      "</td><td>" + esc(item.revised) + "</td><td>" + esc(item.reason) + "</td></tr>"
    ).join("");

    $("problems").innerHTML = facts.problems.map((item) =>
      "<div class='action'><div class='head'><b>" + esc(item.anchor) + "</b>" +
      severityTag(item.severity) + "<span class='tag'>" + esc(item.name) + "</span></div><p class='muted'>" +
      esc(item.dimension) + " · " + esc(item.basis) + "</p><p>证据「" + esc(item.evidence) +
      "」· 要求：" + esc(item.required_verdict) + "</p></div>"
    ).join("");

    $("highlights").innerHTML = output.highlights.map((item) =>
      "<div class='quote'><div class='head'><b>" + esc(item.anchor) + "</b></div><p class='said'>「" +
      esc(item.quote) + "」</p><p>" + esc(item.point) + "</p></div>"
    ).join("");

    $("trace").innerHTML = "<ol>" + (plan.trace || []).map((step) =>
      "<li><b>" + esc(step.action === "tool" ? step.tool : "final") + "</b>（" +
      (step.ok ? "成功" : "失败") + "）：" + esc(step.reason || "") +
      (step.observation_sha256 ? "<br><small class='muted'>观测 " +
        esc(step.observation_sha256.slice(0, 12)) + "…</small>" : "") +
      (step.error ? "<br><small class='muted'>" + esc(step.error) + "</small>" : "") + "</li>"
    ).join("") + "</ol><p class='muted'>" + (plan.step_count || 0) + " 步，" +
      (plan.tool_calls || 0) + " 次工具调用。</p>";

    $("digests").innerHTML =
      "<dt>input</dt><dd>" + esc(review.input_sha256) + "</dd>" +
      "<dt>facts</dt><dd>" + esc(review.facts_sha256) + "</dd>" +
      "<dt>plan</dt><dd>" + esc(review.plan_sha256 || "—") + "</dd>" +
      "<dt>final</dt><dd>" + esc(review.final_sha256) + "</dd>" +
      "<dt>成稿</dt><dd>" + esc(review.sheet_sha256) + "</dd>" +
      "<dt>门禁</dt><dd>" + review.gate.checks_count + " 项全过</dd>";
  }

  async function load() {
    const response = await fetch("/reviews/" + encodeURIComponent(window.REVIEW_ID));
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      fail(body.detail || "批注稿不存在");
      return;
    }
    render(body);
  }

  async function confirmReview() {
    if (!current) return;
    const response = await fetch("/reviews/" + encodeURIComponent(current.review_id) + "/confirm", {
      method: "POST",
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      fail(typeof body.detail === "string" ? body.detail : "确认失败");
      return;
    }
    fail("");
    await load();
  }

  async function exportCard() {
    if (!current) return;
    const response = await fetch("/reviews/" + encodeURIComponent(current.review_id) + "/sheet");
    const text = await response.text();
    const blob = new Blob([text], { type: "text/markdown;charset=utf-8" });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = current.review_id + ".md";
    link.click();
    URL.revokeObjectURL(link.href);
  }

  $("confirm-review").addEventListener("click", confirmReview);
  $("export-card").addEventListener("click", exportCard);
  load();
})();
