// Moodison dashboard. Vanilla JS, no build step. Every number is computed by the server.
"use strict";
const $ = (s, el = document) => el.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (x) => (x === null || x === undefined ? "–" : (x < 0 ? "-$" : "$") + Math.abs(x).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
const pct = (x, d = 0) => (x === null || x === undefined ? "–" : (x * 100).toFixed(d) + "%");
const cls = (x) => (x < 0 ? "neg" : x > 0 ? "pos" : "");
let TOKEN = localStorage.getItem("moodison_token") || "";

async function api(path, opts = {}) {
  const h = { "Content-Type": "application/json", "X-Moodison-Actor": "dashboard" };
  if (TOKEN) h.Authorization = "Bearer " + TOKEN;
  const r = await fetch(path, { ...opts, headers: { ...h, ...(opts.headers || {}) } });
  if (r.status === 401) {
    TOKEN = prompt("API token") || "";
    localStorage.setItem("moodison_token", TOKEN);
    return api(path, opts);
  }
  const j = await r.json();
  if (!r.ok) throw new Error(j.detail || r.statusText);
  return j;
}
const post = (p, body) => api(p, { method: "POST", body: JSON.stringify(body || {}) });

async function header() {
  const o = await api("/api/overview");
  $("#ver").textContent = "v" + o.version + " · " + o.date + " · " + o.adapter;
  const a = o.automation;
  const auto = $("#auto");
  auto.textContent = a.kill_switch ? "Kill switch on: no automation" : a.enabled ? "Automation on" : "Automation off: every change waits for you";
  auto.className = "chip " + (a.kill_switch ? "bad" : a.enabled ? "warn" : "ok");
  $("#kill").textContent = a.kill_switch ? "Release kill switch" : "Engage kill switch";
  $("#kill").onclick = async () => { await post("/api/switches/kill", { on: !a.kill_switch }); refresh(); };
  const s = o.summary, c = o.counts;
  const w = o.exposure.window ? o.exposure.levels["window:" + o.exposure.window] : null;
  $("#kpis").innerHTML = [
    ["Ad spend to date", money(s.spend)],
    ["Contribution (all orders)", money(s.contribution)],
    ["Profit after acquisition", `<span class="${cls(s.profit_after_acquisition)}">${money(s.profit_after_acquisition)}</span>`],
    [w ? `Window ${esc(o.exposure.window)} at risk` : "Window", w ? `${money(w.exposure)} <small>of ${money(w.cap)}</small>` : "–"],
    ["Open findings", `<span class="neg">${c.critical || 0}</span> <small>critical</small> ${c.warning || 0} <small>warning</small> ${c.info || 0} <small>info</small>`],
    ["Waiting for approval", String(o.staged)],
  ].map(([k, v]) => `<div class="kpi"><span>${k}</span><b>${v}</b></div>`).join("");
  $("#feeds").innerHTML = "Data: " + Object.entries(o.freshness).map(([k, f]) =>
    `<span class="chip ${f.fresh ? "ok" : "bad"}" title="limit ${f.limit_hours}h">${esc(k)} ${f.age_hours === null ? "never" : f.age_hours.toFixed(1) + "h"}</span>`).join(" ")
    + (o.runs[0] ? ` <span>· last sweep ${esc(o.runs[0].ts.slice(11, 16))} UTC, ${o.runs[0].unknown} check(s) unknown</span>` : "");
}

const views = {
  async portfolio() {
    const d = await api("/api/portfolio");
    const f = d.fit, p = d.plan, g = d.groups;
    const strip = [
      ["Cells judged", String(f.cells || 0)],
      ["Kill / scale", `${f.kills || 0} / ${f.scales || 0} <small>exp. false kills ${(f.expected_false_kills ?? 0).toFixed(2)}</small>`],
      ["Pooling strength &kappa;", (f.kappa ?? 0).toFixed(2) + ` <small>base ${(f.base_theta ?? 0).toFixed(2)} sales/cap</small>`],
      ["Allocator: tomorrow", `${money(p.allocated)} <small>of ${money(p.budget)}</small>`],
      ["Decision cards", `${g.cards.length} <small>from ${g.findings} findings</small>`],
    ].map(([k, v]) => `<div class="kpi"><span>${k}</span><b>${v}</b></div>`).join("");
    const cards = g.cards.map((c) => `<div class="card ${c.severity}"><div class="ch"><span class="sev ${c.severity}">${esc(c.severity)}</span>
      <span class="chip">${esc(c.action)}</span>${c.scope === "cap" ? '<span class="chip bad">cap</span>' : ""}</div>
      <b>${esc(c.title)}</b><div class="detail">${c.findings} finding(s) · ${c.cells} cell(s)${c.dollars > 0 ? " · " + money(c.dollars) + " at stake" : ""}</div>
      ${c.findings > 1 ? `<div class="detail ex">${c.examples.map(esc).join("<br>")}</div>` : ""}
      ${c.proposals.length ? `<button class="btn small primary" data-group="${c.id}:${c.manifest_hash}">Approve ${c.proposals.length} change(s)</button>` : '<span class="muted small">review only</span>'}</div>`).join("");
    const over = (g.overflow.groups || g.unclustered.length) ? `<p class="muted">${g.overflow.groups ? `+ ${g.overflow.groups} smaller group(s) with ${g.overflow.findings} finding(s). ` : ""}${g.unclustered.length ? `${g.unclustered.length} finding(s) too small to group: see <a href="#findings">Findings</a>.` : ""}</p>` : "";
    const batches = d.batches.map((b) => `<tr><td><b>${esc(b.id)}</b><div class="detail">${esc(b.template_id)}</div></td><td><span class="chip ${b.state === "halted" ? "bad" : b.state === "draft" ? "warn" : "ok"}">${esc(b.state)}</span>
      ${b.stage ? `<div class="detail">stage ${b.stage} of 3</div>` : ""}${b.halted ? `<div class="detail neg">${esc(b.halted)}</div>` : ""}</td>
      <td class="n">${b.cells}</td><td class="n">${money(b.max_daily)}</td><td class="diff muted">${esc(b.manifest_hash.slice(0, 12))}…</td>
      <td class="act">${b.state === "draft" ? `<button class="btn small primary" data-batch="approve:${b.id}:${b.manifest_hash}">Approve</button>` : ""}
      ${b.state === "approved" ? `<button class="btn small" data-batch="verify:${b.id}:">Verify paused</button>` : ""}
      ${["verified", "canary"].includes(b.state) ? `<button class="btn small primary" data-batch="advance:${b.id}:${b.manifest_hash}">Release next stage</button>` : ""}</td></tr>`).join("");
    const top = p.cells.slice(0, 12).map((c) => `<tr><td><b>${esc(c.cell)}</b> <span class="muted">${esc(c.network)}</span></td><td><span class="chip ${c.role === "exploit" ? "ok" : c.role === "explore" ? "warn" : ""}">${esc(c.role)}</span></td>
      <td class="n">${money(c.current)}</td><td class="n"><b>${money(c.recommended)}</b></td><td class="n muted">${money(c.floor)} – ${money(c.ceiling)}</td><td class="n">${c.value_draw.toFixed(2)}</td></tr>`).join("");
    const eff = Object.entries(f.effects || {}).filter(([k]) => k !== "network_angle").map(([dim, lv]) => {
      const items = Object.entries(lv).sort((a, b) => b[1] - a[1]);
      return `<tr><td>${esc(dim)}</td><td>${items.slice(0, 4).map(([l, v]) => `<span class="chip ${v >= 1.05 ? "ok" : v <= 0.95 ? "bad" : ""}">${esc(l || "none")} ×${v.toFixed(2)}</span>`).join(" ")}</td></tr>`; }).join("");
    const jobs = d.jobs.map((j) => `<span class="chip">${esc(j.kind)} ${esc(j.state)}: ${j.n}</span>`).join(" ") || '<span class="muted">empty</span>';
    return `<section class="kpis inner">${strip}</section>
      <h2>Decisions, rolled up</h2><div class="cards">${cards || '<p class="muted">Nothing to decide.</p>'}</div>${over}
      <div class="grid2"><div><h2>Batches awaiting approval</h2><table><tr><th>Batch</th><th>State</th><th class="n">Cells</th><th class="n">Worst case/day</th><th>Manifest</th><th></th></tr>
      ${batches || '<tr><td colspan=6 class="muted">No batches.</td></tr>'}</table>
      <h2>Pooled group effects</h2><p class="muted">Multipliers on the base sales rate that new cells start from.</p><table>${eff}</table>
      <h2>Job queue</h2><p>${jobs}</p></div>
      <div><h2>Allocator: tomorrow's budgets</h2><p class="muted">Thompson draws, $${esc(String(p.cells.length ? p.cells[p.cells.length - 1].floor : 5))} floors, caps respected. ${p.staged_moves} move(s) big enough to stage; ${money(p.leftover)} held back.</p>
      <table><tr><th>Cell</th><th>Role</th><th class="n">Now</th><th class="n">Next</th><th class="n">Floor – ceiling</th><th class="n">Draw</th></tr>${top}</table></div></div>`;
  },
  async findings() {
    const d = await api("/api/findings");
    const rows = d.findings.map((f) => `<tr><td><span class="sev ${f.severity}">${f.severity}</span></td>
      <td><b>${esc(f.title)}</b><div class="detail">${esc(f.detail)}</div></td><td class="muted act">${esc(f.check_id)}</td>
      <td class="muted act">${esc((f.opened_at || "").slice(5, 16).replace("T", " "))}</td>
      <td class="act"><button class="btn small" data-label="${f.id}:true">true</button> <button class="btn small" data-label="${f.id}:false">false</button>
      <button class="btn small" data-dismiss="${f.id}">dismiss</button></td></tr>`).join("");
    const unknown = d.checks.filter((c) => c.status && c.status !== "ok");
    return `<h2>Open findings</h2><table><tr><th>Severity</th><th>Finding</th><th>Check</th><th>Opened</th><th>Label</th></tr>${rows || '<tr><td colspan=5 class="muted">Nothing open.</td></tr>'}</table>
      ${unknown.length ? `<h2>Checks not judged</h2><table><tr><th>Check</th><th>Status</th><th>Why</th></tr>${unknown.map((c) => `<tr><td>${esc(c.label)}</td><td><span class="chip bad">${esc(c.status)}</span></td><td class="muted">${esc(c.reason)}</td></tr>`).join("")}</table>` : ""}`;
  },
  async approvals() {
    const d = await api("/api/proposals");
    const diff = (b, a) => { b = JSON.parse(b || "{}"); a = JSON.parse(a || "{}");
      return Object.keys(a).filter((k) => a[k] !== b[k]).map((k) => `${k}: <del>${esc(b[k])}</del> → <ins>${esc(a[k])}</ins>`).join("<br>") || "no change"; };
    const r = d.proposals.map((p) => `<tr><td>#${p.id}</td><td><b>${esc(p.action)}</b> ${esc(p.target)}<div class="detail">${esc(p.reason)}</div></td>
      <td class="diff">${diff(p.before, p.after)}</td><td><span class="chip">${esc(p.kind)}</span></td>
      <td>${p.status === "staged" ? `<button class="btn small primary" data-approve="${p.id}">Approve</button> <button class="btn small" data-reject="${p.id}">Reject</button>
      <div class="detail">expires ${esc(p.expires_at.slice(11, 16))} UTC</div>` : `<span class="chip">${esc(p.status)}</span><div class="detail">${esc(p.result || "")}</div>`}</td></tr>`).join("");
    return `<h2>Changes</h2><p class="muted">Approval re-reads the campaign, re-checks caps and data freshness, then executes once and verifies.</p>
      <table><tr><th></th><th>Change</th><th>Before → after</th><th>Kind</th><th>Decision</th></tr>${r || '<tr><td colspan=5 class="muted">No proposals.</td></tr>'}</table>`;
  },
  async ledger() {
    const d = await api("/api/ledger");
    const cells = d.cells.map((c) => `<tr><td><b>${esc(c.cell)}</b> <span class="muted">${esc(c.play || "")}</span></td><td class="n">${money(c.spend)}</td>
      <td class="n">${c.orders}</td><td class="n">${money(c.net_revenue)}</td><td class="n">${money(c.cogs + c.fees)}</td><td class="n">${money(c.commission)}</td>
      <td class="n">${money(c.contribution)}</td><td class="n ${cls(c.profit_after_ads)}">${money(c.profit_after_ads)}</td>
      <td class="n">${c.cpa === null ? "–" : money(c.cpa)} <span class="muted">/ ${money(c.cap)}</span></td></tr>`).join("");
    const ch = d.channels.filter((c) => c.orders || c.acquisition_cost).sort((a, b) => b.profit - a.profit).map((c) => `<tr><td>${esc(c.channel)}</td>
      <td class="n">${c.orders}</td><td class="n">${money(c.contribution_before_acquisition)}</td><td class="n">${money(c.acquisition_cost)}</td>
      <td class="n ${cls(c.profit)}">${money(c.profit)}</td><td class="n">${c.profit_per_dollar === null ? "–" : c.profit_per_dollar.toFixed(2)}</td></tr>`).join("");
    const holds = d.held_commissions.map((h) => `<tr><td>${esc(h.order_id)}</td><td>${esc(h.partner_id)}</td><td class="muted">${esc(h.reason)}</td>
      <td><button class="btn small" data-hold="${esc(h.order_id)}:release">Release</button> <button class="btn small" data-hold="${esc(h.order_id)}:void">Void</button></td></tr>`).join("");
    return `<h2>By cell</h2><table><tr><th>Cell</th><th class="n">Ad spend</th><th class="n">Orders</th><th class="n">Net revenue</th><th class="n">COGS + fees</th>
      <th class="n">Commission</th><th class="n">Contribution</th><th class="n">Profit after ads</th><th class="n">CPA / cap</th></tr>${cells}</table>
      <h2>By channel: ads, partners and creators on one scale</h2><table><tr><th>Channel</th><th class="n">Orders</th><th class="n">Contribution before acquisition</th>
      <th class="n">Acquisition cost</th><th class="n">Profit</th><th class="n">Profit per $</th></tr>${ch}</table>
      ${holds ? `<h2>Held commissions (paid click + partner code)</h2><table><tr><th>Order</th><th>Partner</th><th>Why</th><th></th></tr>${holds}</table>` : ""}`;
  },
  async decisions() {
    const d = await api("/api/decisions");
    const r = d.cells.map((c) => `<tr><td><b>${esc(c.cell)}</b> <span class="muted">${esc(c.play)}</span></td><td><span class="dec ${esc(c.decision.split(" ")[0])}">${esc(c.decision)}</span>
      <div class="detail">${esc(c.reason)}</div></td><td class="n">${c.sales}</td><td class="n">${money(c.spend)}<div class="detail">${money(c.matured_spend)} matured</div></td>
      <td class="n">${money(c.cap)}</td><td class="n">${pct(c.p_cpa_above_cap)}</td><td class="n">${pct(c.p_cpa_below_cap)}</td>
      <td class="n">${c.dollars_to_next === null ? '<span class="muted" title="the kill line is out of reach at this budget">out of reach</span>' : c.dollars_to_next ? money(c.dollars_to_next) : "–"}</td><td class="n">${c.cpc === null ? "–" : money(c.cpc)} <span class="muted">/ ${money(c.affordable_cpc)}</span></td></tr>`).join("");
    const kt = d.kill_table.map((k) => `<td class="n">${k.kill_at_caps}x</td>`).join("");
    return `<h2>Kill, wait or scale</h2><table><tr><th>Cell</th><th>Decision</th><th class="n">Sales</th><th class="n">Spend</th><th class="n">Cap</th>
      <th class="n">P(CPA &gt; cap)</th><th class="n">P(CPA &lt; cap)</th><th class="n">$ to next decision</th><th class="n">CPC / affordable</th></tr>${r}</table>
      <h2>Kill table</h2><p class="muted">Spend, in multiples of the cap, at which P(true CPA &gt; cap) reaches 95%. Prior: about one sale per cap spent.</p>
      <table><tr><th>Sales</th>${d.kill_table.map((k) => `<th class="n">${k.sales}</th>`).join("")}</tr><tr><td>Kill at</td>${kt}</tr></table>
      <h2>Can this test be resolved?</h2><div class="form"><label>Baseline CVR<input id="p1" value="0.02"></label><label>Target CVR<input id="p2" value="0.03"></label>
      <label>CPC<input id="cpc" value="0.50"></label><label>Budget left<input id="bl" value="1000"></label></div><button class="btn" id="mdebtn">Check</button><pre id="mdeout"></pre>`;
  },
  async allocator() {
    const d = await api("/api/allocator");
    const r = d.channels.map((c) => `<tr><td>${esc(c.channel)}</td><td class="n">${c.orders}</td><td class="n">${money(c.cost)}</td>
      <td><div class="bar"><i style="width:${(c.p_best * 100).toFixed(0)}%"></i></div><span class="muted">${pct(c.p_best)}</span></td><td class="n">${pct(c.p_profitable)}</td>
      <td class="n">${c.profit_per_dollar_p10.toFixed(2)} … ${c.profit_per_dollar_p90.toFixed(2)}</td><td class="n">${money(c.current)}</td>
      <td class="n">${money(c.recommended)} <span class="${cls(c.change)}">(${c.change >= 0 ? "+" : ""}${c.change.toFixed(0)})</span></td><td>${esc(c.advice)}</td></tr>`).join("");
    return `<h2>Where the next dollar should go</h2><p class="muted">Thompson sampling on profit per acquisition dollar. Budget left ${money(d.budget_left)};
      at most ${money(d.max_move)} moves this week; ${money(d.exploration_reserve)} kept for exploration. ${esc(d.note)}</p>
      <table><tr><th>Channel</th><th class="n">Orders</th><th class="n">Cost</th><th>P(best)</th><th class="n">P(profitable)</th><th class="n">Profit/$ (80% range)</th>
      <th class="n">Planned</th><th class="n">Recommended</th><th>Advice</th></tr>${r}</table>`;
  },
  async whatif() {
    const [sim, cal, mo, neg] = await Promise.all([api("/api/simulate?paths=600"), api("/api/calibration"), api("/api/moments"), api("/api/negatives")]);
    const c = cal.certificate;
    const arm = (n, a) => `<tr><td><b>${n}</b></td><td class="n">${money(a.daily_budget)}/day</td><td class="n">${money(a.contribution.p5)}</td>
      <td class="n"><b>${money(a.contribution.p50)}</b></td><td class="n">${money(a.contribution.p95)}</td><td class="n">${pct(a.p_cap_breach)}</td><td class="muted">${esc(a.first_cap_hit || "–")}</td></tr>`;
    const caps = (a) => Object.entries(a.p_by_cap || {}).filter(([, v]) => v > 0).map(([k, v]) => `${esc(k)} ${pct(v)}`).join(" · ") || "none";
    const simv = sim.error ? `<p class="muted">${esc(sim.error)}</p>` : `<p class="muted">${sim.paths} sampled paths over ${sim.horizon_days} days: sales rates, delivery,
      overdelivery days, refunds and the ${sim.lag_days_unreported}-day reporting lag. The guard is simulated too: when a plan would cross a cap, it stops spend at the cap.
      Over a long horizon the lifetime caps are always reached, so read the breakdown below the table.</p>
      <table><tr><th>Arm</th><th class="n">Budget</th><th class="n">P5</th><th class="n">P50</th><th class="n">P95</th><th class="n">P(guard steps in)</th><th>First cap</th></tr>
      ${arm("Status quo", sim.status_quo)}${arm("Allocator plan", sim.plan)}</table>
      <p class="detail">Guard steps in, by cap: status quo ${caps(sim.status_quo)}; plan ${caps(sim.plan)}.</p>
      <p>P(plan beats status quo) <b>${pct(sim.p_plan_better)}</b> · expected regret of the plan <b>${money(sim.regret_of_plan)}</b> · of staying put <b>${money(sim.regret_of_status_quo)}</b></p>`;
    const tbl = (c.table || []).map((r) => `<tr><td>${esc(r.bin)}</td><td class="n">${r.n}</td><td class="n">${pct(r.mean_p)}</td><td class="n">${pct(r.observed)}</td></tr>`).join("");
    const chip = c.status === "within promise" ? "ok" : c.status === "above promise" ? "bad" : "warn";
    const calv = `<p><span class="chip ${chip}">${esc(c.status)}</span> promised false-kill rate ${pct(c.promised_false_kill)}; realised
      ${c.realised_false_kill === null ? "–" : pct(c.realised_false_kill)} on ${c.holdouts_resolved} resolved holdout(s)${c.interval_90 ? ` (90%: ${pct(c.interval_90[0])} – ${pct(c.interval_90[1])})` : ""}.</p>
      <p class="muted">Brier ${c.brier === null ? "–" : c.brier.toFixed(3)} · log score ${c.log_score === null ? "–" : c.log_score.toFixed(3)} on ${c.n} resolved decision(s).</p>
      <table><tr><th>P(fine) bin</th><th class="n">Cells</th><th class="n">Said</th><th class="n">Turned out fine</th></tr>${tbl || '<tr><td colspan=4 class="muted">Nothing resolved yet: a snapshot resolves after 3 caps of later spend.</td></tr>'}</table>`;
    const mov = (Array.isArray(mo) ? mo : mo.moments || []).map((m) => `<tr><td><b>${esc(m.label || m.id)}</b> <span class="muted">${esc(m.country)}</span></td><td class="muted">${esc(m.start)} → ${esc(m.end)}</td>
      <td><span class="chip ${m.status === "live" ? "ok" : m.status === "ended" ? "" : "warn"}">${esc(m.status)}</span></td><td class="muted">${esc(m.template_id || "–")}</td></tr>`).join("");
    const negv = (neg.mined || []).slice(0, 8).map((n) => `<tr><td><b>${esc(n.ngram)}</b> <span class="muted">${esc(n.platform)}</span></td><td class="n">${n.waste_clicks}</td>
      <td class="n">${money(n.waste_spend)}</td><td class="n">${n.q.toFixed(3)}</td><td>${n.blocked_by_guard ? `<span class="chip warn">${esc(n.blocked_by_guard)}</span>` : '<span class="chip ok">proposed</span>'}</td></tr>`).join("");
    return `<div class="grid2" style="margin-top:0"><div><h2>What-if: tomorrow's plan vs today's budgets</h2>${simv}</div>
      <div><h2>Calibration certificate</h2>${calv}</div></div>
      <div class="grid2"><div><h2>Moments</h2><table><tr><th>Moment</th><th>Dates</th><th>Status</th><th>Template</th></tr>${mov || '<tr><td colspan=4 class="muted">No moments.</td></tr>'}</table></div>
      <div><h2>Negative keywords to review</h2><table><tr><th>Phrase</th><th class="n">Wasted clicks</th><th class="n">Spend</th><th class="n">q</th><th>Guard</th></tr>${negv || '<tr><td colspan=5 class="muted">Nothing to propose.</td></tr>'}</table></div></div>`;
  },
  async experiments() {
    const d = await api("/api/experiments");
    const r = d.experiments.map((e) => `<tr><td>#${e.id}</td><td><b>${esc(e.hypothesis)}</b><div class="detail">${esc([e.play, e.angle, e.geo, e.offer].filter(Boolean).join(" · "))}</div></td>
      <td>${esc(e.cell)}</td><td class="n">${money(e.spend)}</td><td class="n">${e.sales}</td><td><span class="chip">${esc(e.decision)}</span></td><td class="muted">${esc(e.start)} → ${esc(e.end || "")}</td></tr>`).join("");
    return `<h2>Experiment memory</h2><div class="form"><input id="xh" placeholder="Hypothesis"><input id="xp" placeholder="Play"><input id="xa" placeholder="Angle">
      <input id="xg" placeholder="Geo"><input id="xo" placeholder="Offer"></div><button class="btn" id="xadd">Add test</button> <span id="xmsg" class="muted"></span>
      <h2>Tests</h2><table><tr><th></th><th>Hypothesis</th><th>Cell</th><th class="n">Spend</th><th class="n">Sales</th><th>Decision</th><th>Dates</th></tr>${r}</table>`;
  },
  async settings() {
    const d = await api("/api/settings");
    return `<h2>Settings</h2><p class="muted">Send a partial JSON patch. Unknown keys are refused. Every change goes to the audit log.</p>
      <textarea id="patch" rows="4" placeholder='{"bayes-kill": {"financial_stop_caps": 2.5}}'></textarea><p><button class="btn" id="save">Save patch</button> <span id="smsg" class="muted"></span></p>
      <pre>${esc(JSON.stringify(d.settings, null, 2))}</pre>`;
  },
  async audit() {
    const d = await api("/api/audit");
    const r = d.entries.map((e) => `<tr><td class="n">${e.seq}</td><td class="muted">${esc(e.ts.replace("T", " ").slice(0, 19))}</td><td>${esc(e.actor)}</td>
      <td>${esc(e.action)}</td><td>${esc(e.subject)}</td><td class="diff muted">${esc(e.hash.slice(0, 12))}</td></tr>`).join("");
    return `<h2>Audit log <span class="chip ${d.chain.ok ? "ok" : "bad"}">${d.chain.ok ? "hash chain intact" : "chain broken at " + d.chain.broken_at}</span></h2>
      <table><tr><th class="n">#</th><th>When (UTC)</th><th>Who</th><th>What</th><th>Subject</th><th>Hash</th></tr>${r || '<tr><td colspan=6 class="muted">Empty.</td></tr>'}</table>`;
  },
};

let TAB = location.hash.slice(1) || "portfolio";
async function show(tab) {
  TAB = tab; location.hash = tab;
  document.querySelectorAll("#tabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === tab));
  try { $("#view").innerHTML = await views[tab](); } catch (e) { $("#view").innerHTML = `<p class="neg">${esc(e.message)}</p>`; }
}
async function refresh() { await Promise.all([header(), show(TAB)]); }

document.addEventListener("click", async (ev) => {
  const t = ev.target.closest("button"); if (!t) return;
  const d = t.dataset;
  if (d.tab) return show(d.tab);
  if (d.approve) { const r = await post(`/api/proposals/${d.approve}/approve`); alert(r.status + ": " + r.result); return refresh(); }
  if (d.reject) { await post(`/api/proposals/${d.reject}/reject`, { note: prompt("Why? (optional)") || "" }); return refresh(); }
  if (d.dismiss) { await post(`/api/findings/${d.dismiss}/dismiss`); return refresh(); }
  if (d.label) { const [id, l] = d.label.split(":"); await post(`/api/findings/${id}/label`, { label: l }); t.textContent = "✓"; return; }
  if (d.group) { const [id, h] = d.group.split(":"); if (!confirm(`Approve every change in this group?\nManifest ${h.slice(0, 12)}…\nEach change is still checked against every cap.`)) return;
    const r = await post(`/api/groups/${id}/approve`, { manifest_hash: h }); alert(r.ok ? JSON.stringify(r.results) : r.error); return refresh(); }
  if (d.batch) { const [act, id, h] = d.batch.split(":");
    if (act !== "verify" && prompt(`Type the first 8 characters of the manifest hash to ${act === "approve" ? "approve" : "release the next stage of"} ${id}:\n${h}`) !== h.slice(0, 8)) return alert("Hash not confirmed: nothing changed.");
    const r = await post(`/api/batches/${id}/${act}`, { manifest_hash: h }); alert(r.ok ? "Done." : (r.error || JSON.stringify(r.problems))); return refresh(); }
  if (d.hold) { const [id, x] = d.hold.split(":"); await post(`/api/holds/${encodeURIComponent(id)}/${x}`); return refresh(); }
  if (t.id === "sweep") { t.disabled = true; await post("/api/sweep"); t.disabled = false; return refresh(); }
  if (t.id === "estop") { if (confirm("Pause every active campaign now and engage the kill switch?")) { const r = await post("/api/emergency-stop", { confirm: true }); alert(`Paused ${r.paused}; failed ${r.failed.length}`); refresh(); } return; }
  if (t.id === "mdebtn") { const q = new URLSearchParams({ p1: $("#p1").value, p2: $("#p2").value, cpc: $("#cpc").value, budget_left: $("#bl").value });
    const r = await api("/api/mde?" + q); $("#mdeout").textContent = `${r.verdict}: ${r.clicks_per_arm.toLocaleString()} clicks per arm, ${money(r.cost)} for the test, ${money(r.budget_left)} left.`
      + (r.detectable_rate_with_budget ? ` With this budget you can only detect a move to ${pct(r.detectable_rate_with_budget, 1)}.` : ""); return; }
  if (t.id === "xadd") { const body = { hypothesis: $("#xh").value, play: $("#xp").value, angle: $("#xa").value, geo: $("#xg").value, offer: $("#xo").value };
    const r = await post("/api/experiments", body); if (r.warning && confirm(r.warning + "\n\nStore it anyway?")) await post("/api/experiments?force=true", body); return show("experiments"); }
  if (t.id === "save") { try { await api("/api/settings", { method: "PATCH", body: $("#patch").value }); $("#smsg").textContent = "Saved."; refresh(); } catch (e) { $("#smsg").textContent = e.message; } }
});
refresh();
window.addEventListener("hashchange", () => {
  const t = location.hash.slice(1);
  if (t && t !== TAB) show(t);
});
