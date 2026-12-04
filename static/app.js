// AutoAssist front end: plain JavaScript, no build step.
const $ = (sel) => document.querySelector(sel);
const state = { cid: null, busy: false, stop: false, agents: [], scenarios: [], activeTab: "chat" };

const AGENT_CLASS = { lead: "lead", inventory: "inventory", scheduling: "scheduling", finance: "finance", human: "human", clarify: "concierge" };
const AGENT_COLOR = { lead: "var(--lead)", inventory: "var(--inventory)", scheduling: "var(--scheduling)", finance: "var(--finance)" };

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const money = (n) => "$" + Number(n).toLocaleString("en-US");

async function api(path, opts = {}) {
  const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  if (!res.ok) throw new Error(`${res.status} ${await res.text()}`);
  return res.json();
}

/* ------------------------------------------------------------ status */
async function refreshStatus() {
  try {
    const s = await api("/api/status");
    state.agents = s.agents;
    const pill = $("#status-pill");
    pill.classList.toggle("llm", s.effective_mode === "llm");
    pill.classList.toggle("mock", s.effective_mode === "mock");
    if (s.effective_mode === "llm") {
      $("#status-text").textContent = `LM Studio · ${s.model || "model"}` + (s.model_listed ? "" : " (not found!)");
    } else if (s.mode_setting === "mock") {
      $("#status-text").textContent = "Mock mode (no LLM)";
    } else {
      $("#status-text").textContent = "Mock mode · LM Studio not running";
    }
    $("#mode-select").value = s.mode_setting;
    renderFlowAgents();
  } catch (e) {
    $("#status-text").textContent = "Server not reachable";
  }
}

function renderFlowAgents(active) {
  const box = $("#flow-agents");
  if (!box.children.length || box.dataset.count != state.agents.length) {
    box.innerHTML = state.agents.map((a) =>
      `<div class="flow-node" id="node-${a.name}" style="--c:${AGENT_COLOR[a.name] || "var(--blue)"}">
         <span class="node-name">${esc(a.label)}</span></div>`).join("");
    box.dataset.count = state.agents.length;
  }
}

function highlightFlow(agent, flagged) {
  document.querySelectorAll(".flow-node").forEach((n) => n.classList.remove("active", "flagged"));
  if (!agent) return;
  $("#node-concierge").classList.add("active");
  const node = document.getElementById(`node-${agent}`);
  if (node) node.classList.add("active");
  $("#node-guard").classList.add(flagged ? "flagged" : "active");
}

/* ------------------------------------------------------------ chat rendering */
function addUserMsg(text) {
  const el = document.createElement("div");
  el.className = "msg user";
  el.innerHTML = `<div class="bubble">${esc(text)}</div>`;
  $("#messages").appendChild(el);
  scrollChat();
  return el;
}

function addBotMsg(label, agentKey) {
  const el = document.createElement("div");
  el.className = "msg bot";
  el.innerHTML = `
    ${label ? `<span class="agent-badge ${AGENT_CLASS[agentKey] || ""}">${esc(label)}</span>` : ""}
    <div class="bubble"><span class="typing"><span></span><span></span><span></span></span></div>`;
  $("#messages").appendChild(el);
  scrollChat();
  return el;
}

function setBadge(el, label, agentKey) {
  let b = el.querySelector(".agent-badge");
  if (!b) {
    b = document.createElement("span");
    el.prepend(b);
  }
  b.className = `agent-badge ${AGENT_CLASS[agentKey] || ""}`;
  b.textContent = label;
}

const carSvg = (body) => {
  const tall = body === "SUV" || body === "Minivan";
  const truck = body === "Truck";
  const roof = truck ? "M18 18 L30 8 H50 L56 18" : tall ? "M14 18 L24 7 H64 L74 18" : "M20 18 L32 9 H58 L70 18";
  return `<svg viewBox="0 0 92 40" aria-hidden="true">
    <path d="M6 30 V22 Q6 18 12 18 H${truck ? 86 : 80} Q86 18 86 24 V30 Z" fill="#2c5a87"/>
    <path d="${roof} Z" fill="#3e74a8"/>
    <circle cx="24" cy="31" r="6" fill="#0b2540"/><circle cx="24" cy="31" r="2.5" fill="#cfd9e3"/>
    <circle cx="68" cy="31" r="6" fill="#0b2540"/><circle cx="68" cy="31" r="2.5" fill="#cfd9e3"/></svg>`;
};

function renderCards(el, cards) {
  const wrap = document.createElement("div");
  wrap.className = "cards";
  wrap.innerHTML = cards.map((c) => `
    <div class="vcard">
      <div class="vcard-top">${carSvg(c.body_type)}</div>
      <div class="vcard-body">
        <div class="vcard-title">${esc(c.title)}</div>
        <div class="vcard-price">${esc(c.price_label)}</div>
        <div class="vcard-specs">${esc(c.condition)} · ${Number(c.mileage).toLocaleString()} mi · ${esc(c.mpg)} MPG · ${esc(c.color)}</div>
        ${c.reason ? `<div class="vcard-reason">${esc(c.reason)}</div>` : ""}
      </div>
    </div>`).join("");
  el.appendChild(wrap);
}

function renderAppt(el, a) {
  const d = document.createElement("div");
  d.className = "appt-card";
  d.innerHTML = `<div class="a-title">✓ ${esc(a.kind)} booked</div>
    <div><b>${esc(a.when)}</b> with ${esc(a.rep)}</div>
    ${a.vehicle ? `<div>${esc(a.vehicle)}</div>` : ""}
    <div class="meta">Confirmation ${esc(a.confirmation)}</div>`;
  el.appendChild(d);
}

function renderPayment(el, p) {
  const d = document.createElement("div");
  d.className = "pay-card";
  const docs = (p.documents || []).map((x) => `<li>${esc(x)}</li>`).join("");
  if (p.kind === "documents") {
    d.innerHTML = `<div class="p-title">Documents to bring</div><ul class="p-docs">${docs}</ul>`;
    el.appendChild(d);
    return;
  }
  d.innerHTML = `
    <div class="p-title">Payment estimate · ${esc(p.vehicle)}</div>
    <div class="p-sub">Price ${money(p.price)} · Down ${money(p.down_payment)} · Financed <b>${money(p.amount_financed)}</b> ·
      ${esc(p.credit_band)} credit${p.assumed_credit ? " (assumed)" : ""}</div>
    <table class="p-table"><tr><th>Term</th><th>APR</th><th>Monthly</th><th>Lender</th></tr>
      ${p.options.map((o) => `<tr><td>${o.term} mo</td><td>${o.apr.toFixed(2)}%</td><td><b>${money(o.monthly)}</b></td>
        <td>${esc(o.lender)}</td></tr>`).join("")}</table>
    <details><summary>Documents to bring</summary><ul class="p-docs">${docs}</ul></details>
    <div class="p-note">${esc(p.disclaimer)}</div>`;
  el.appendChild(d);
}

function addGuardNote(el, issues) {
  const d = document.createElement("div");
  d.className = "guard-note";
  d.innerHTML = "<b>Guardrail:</b> " + issues.map(esc).join(" · ");
  el.appendChild(d);
}

function scrollChat() {
  const m = $("#messages");
  m.scrollTop = m.scrollHeight;
}

/* ------------------------------------------------------------ sending */
async function send(text) {
  if (state.busy || !text.trim()) return;
  state.busy = true;
  $("#send").disabled = true;
  const userEl = addUserMsg(text);
  const botEl = addBotMsg("", null);
  const bubble = botEl.querySelector(".bubble");
  let reply = "", started = false, guardIssues = [], routeEv = null;

  try {
    const res = await fetch("/api/chat", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ conversation_id: state.cid, message: text }),
    });
    if (res.status === 404) {  // server was reset: start a new conversation and retry
      userEl.remove(); botEl.remove(); state.busy = false; $("#send").disabled = false;
      await newChat(); return send(text);
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let idx;
      while ((idx = buf.indexOf("\n\n")) !== -1) {
        const line = buf.slice(0, idx).trim();
        buf = buf.slice(idx + 2);
        if (!line.startsWith("data:")) continue;
        const ev = JSON.parse(line.slice(5));
        if (ev.type === "route") {
          routeEv = ev;
          setBadge(botEl, ev.label, ev.agent);
          highlightFlow(ev.agent, false);
          $("#route-info").innerHTML = `Routed to <b>${esc(ev.label)}</b> by ${esc(ev.method)} ` +
            `(confidence ${Number(ev.confidence).toFixed(2)}): ${esc(ev.reason)}`;
        } else if (ev.type === "masked") {
          userEl.querySelector(".bubble").textContent = ev.text;
        } else if (ev.type === "token") {
          if (!started) { bubble.textContent = ""; started = true; }
          reply += ev.text;
          bubble.textContent = reply;
          scrollChat();
        } else if (ev.type === "guardrail") {
          guardIssues = guardIssues.concat(ev.issues);
          highlightFlow(routeEv && routeEv.agent, true);
        } else if (ev.type === "cards") {
          renderCards(botEl, ev.cards);
        } else if (ev.type === "appointment") {
          renderAppt(botEl, ev.appointment);
        } else if (ev.type === "payment") {
          renderPayment(botEl, ev.payment);
        } else if (ev.type === "done") {
          if (guardIssues.length) addGuardNote(botEl, guardIssues);
          const meta = document.createElement("div");
          meta.className = "meta";
          const secs = (ev.ms / 1000).toFixed(1);
          meta.textContent = `${ev.mode === "llm" ? "LM Studio" : "Mock"} · ${secs}s` +
            (ev.lead ? ` · lead score ${ev.lead.score} (${ev.lead.tier})` : "");
          botEl.appendChild(meta);
        }
      }
    }
  } catch (e) {
    bubble.textContent = "Connection problem. Is the server still running?";
  }
  scrollChat();
  state.busy = false;
  $("#send").disabled = false;
  if (state.activeTab === "dash") refreshDashboard();
}

/* ------------------------------------------------------------ sessions */
async function newChat() {
  const s = await api("/api/session", { method: "POST" });
  state.cid = s.conversation_id;
  localStorage.setItem("autoassist_cid", state.cid);
  $("#messages").innerHTML = "";
  const el = addBotMsg("Concierge", "clarify");
  el.querySelector(".bubble").textContent = s.greeting;
  highlightFlow(null);
  $("#route-info").textContent = "Send a message to see the routing decision.";
}

async function restoreChat() {
  const cid = localStorage.getItem("autoassist_cid");
  if (!cid) return newChat();
  try {
    const data = await api(`/api/conversation/${cid}`);
    state.cid = cid;
    $("#messages").innerHTML = "";
    for (const m of data.messages) {
      if (m.role === "user") { addUserMsg(m.content); continue; }
      const key = Object.keys(AGENT_CLASS).find((k) => (m.agent || "").toLowerCase().startsWith(k)) ||
        ((m.agent || "").startsWith("Human") ? "human" : "clarify");
      const el = addBotMsg(m.agent, key);
      el.querySelector(".bubble").textContent = m.content;
      if (m.cards && m.cards.length) {
        if (m.cards[0].confirmation) renderAppt(el, m.cards[0]);
        else if (m.cards[0].kind) renderPayment(el, m.cards[0]);
        else renderCards(el, m.cards);
      }
    }
  } catch (e) {
    await newChat();
  }
}

/* ------------------------------------------------------------ scenarios */
async function loadScenarios() {
  state.scenarios = await api("/api/scenarios");
  $("#scenarios").innerHTML = state.scenarios.map((s) => `
    <button class="scenario" data-id="${s.id}">
      <div class="s-tag">Scenario ${s.id.toUpperCase()}</div>
      <div class="s-title">${esc(s.title)}</div>
      <div class="s-persona">${esc(s.persona)}</div>
    </button>`).join("");
  document.querySelectorAll(".scenario").forEach((b) => b.addEventListener("click", () => playScenario(b.dataset.id)));
}

async function typeInto(input, text) {
  input.value = "";
  for (const ch of text) {
    if (state.stop) return;
    input.value += ch;
    await sleep(12);
  }
}

async function playScenario(id) {
  if (state.busy) return;
  const sc = state.scenarios.find((s) => s.id === id);
  state.stop = false;
  document.querySelectorAll(".scenario").forEach((b) => { b.disabled = true; b.classList.toggle("running", b.dataset.id === id); });
  $("#btn-stop").disabled = false;
  await newChat();
  const input = $("#input");
  for (const step of sc.steps) {
    if (state.stop) break;
    await typeInto(input, step.say);
    if (state.stop) break;
    input.value = "";
    await send(step.say);
    await sleep(900);
  }
  document.querySelectorAll(".scenario").forEach((b) => { b.disabled = false; b.classList.remove("running"); });
  $("#btn-stop").disabled = true;
}

/* ------------------------------------------------------------ dashboard */
async function refreshDashboard() {
  let d;
  try { d = await api(`/api/dashboard?cid=${encodeURIComponent(state.cid || "")}`); } catch (e) { return; }
  const s = d.stats;
  const kpi = (label, value) => `<div class="kpi"><div class="k-label">${label}</div><div class="k-value">${value}</div></div>`;
  $("#kpis").innerHTML =
    kpi("Leads", s.leads) + kpi("Hot leads", s.hot_leads) + kpi("Test drives booked", s.test_drives) +
    kpi("Avg response time", s.avg_response_ms != null ? (s.avg_response_ms / 1000).toFixed(1) + "s" : "–") +
    kpi("Guardrail actions", s.guardrail_actions) + kpi("Human handoffs", s.handoffs);

  $("#leads-table").innerHTML = d.leads.length ? `
    <tr><th>Name</th><th>Score</th><th>Tier</th><th>Interest</th><th>Status</th></tr>` +
    d.leads.map((l) => `<tr>
      <td><b>${esc(l.name)}</b></td>
      <td>${l.score}<span class="scorebar"><i style="width:${l.score}%"></i></span></td>
      <td><span class="tier ${esc(l.tier)}">${esc(l.tier)}</span></td>
      <td>${esc(l.interest)}</td>
      <td class="status ${l.status === "Needs human" ? "needs" : ""}">${esc(l.status)}</td></tr>`).join("")
    : `<tr><td class="empty">No leads yet. Start a chat.</td></tr>`;

  $("#appt-table").innerHTML = d.appointments.length ? `
    <tr><th>When</th><th>Customer</th><th>Vehicle</th><th>Salesperson</th></tr>` +
    d.appointments.map((a) => `<tr><td><b>${esc(a.when)}</b></td><td>${esc(a.customer_name)}</td>
      <td>${esc(a.vehicle || "–")}</td><td>${esc(a.rep_name)}</td></tr>`).join("")
    : `<tr><td class="empty">No test drives booked yet.</td></tr>`;

  renderMemory(d.memory);
  renderActivity(d.activity);
  renderInsights(d.insights);
}

function renderMemory(m) {
  const box = $("#memory");
  if (!m) { box.innerHTML = `<div class="empty">No conversation yet.</div>`; $("#mem-badge").textContent = ""; return; }
  $("#mem-badge").textContent = `v${m.version} · updated by ${m.source === "llm" ? "LLM (background)" : m.source}`;
  const f = { ...m.facts };
  const notes = f.personal_notes || [];
  delete f.personal_notes;
  const fmt = (k, v) => {
    if (k === "budget" || k === "down_payment") return money(v);
    if (k === "lead_score") return `${v.score} (${v.tier})`;
    if (k === "appointment") return `${v.when} with ${v.rep}${v.vehicle ? " · " + v.vehicle : ""}`;
    if (k === "offers") return v.map((o) => `${o.title}: ${money(o.offer_price)}`).join("; ");
    if (Array.isArray(v)) return v.join("; ");
    if (typeof v === "object") return JSON.stringify(v);
    return v;
  };
  const label = (k) => k.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
  box.innerHTML = `
    <div><div class="mem-section-title">Customer facts</div>
      <dl class="facts">${Object.entries(f).map(([k, v]) => `<dt>${esc(label(k))}</dt><dd>${esc(fmt(k, v))}</dd>`).join("") ||
        '<dd class="empty">Nothing yet</dd>'}</dl></div>
    <div><div class="mem-section-title">Personal notes (saved even if not relevant yet)</div>
      <div class="notes">${notes.length ? notes.map((n) => `<div class="note"><b>${esc(n.note)}</b> <span>→ ${esc(n.why)}</span></div>`).join("")
        : '<div class="empty">None yet</div>'}</div></div>
    <div><div class="mem-section-title">Conversation summary (${m.summary.length}/10 bullets)</div>
      ${m.summary.length ? `<ul class="summary">${m.summary.map((b) => `<li>${esc(b)}</li>`).join("")}</ul>` : '<div class="empty">Conversation just started</div>'}</div>
    <details class="prompt"><summary>See exactly what is sent to the LLM (${m.prompt_preview.length.toLocaleString()} characters, instead of the full chat)</summary>
      <pre>${esc(m.prompt_preview)}</pre></details>`;
}

function renderActivity(items) {
  const box = $("#activity");
  if (!items.length) { box.innerHTML = `<div class="empty">No activity yet.</div>`; return; }
  const brief = (d) => {
    if (!d) return "";
    const s = JSON.stringify(d);
    return s.length > 220 ? s.slice(0, 220) + "…" : s;
  };
  box.innerHTML = items.map((a) => `
    <div class="act">
      <div class="turn">${a.turn != null ? "T" + a.turn : ""}</div>
      <div><span class="kind ${esc(a.kind)}">${esc(a.kind)}</span>${esc(a.title)}
        ${a.detail ? `<div class="detail">${esc(brief(a.detail))}</div>` : ""}</div>
      <div class="ms">${a.ms != null ? a.ms + " ms" : ""}</div>
    </div>`).join("");
}

function renderInsights(ins) {
  $("#insight-sub").textContent = `conversion rates from ${ins.history_size.toLocaleString()} past leads (overall ${ins.base_rate}%), used to train the lead score`;
  const block = (title, rows) => {
    const max = Math.max(...rows.map((r) => r.rate), 1);
    return `<div class="bars"><h4>${esc(title)}</h4>${rows.map((r) => `
      <div class="bar-row"><span>${esc(r.label)}</span><div class="bar"><i style="width:${(100 * r.rate) / max}%"></i></div>
      <span class="v">${r.rate}%</span></div>`).join("")}</div>`;
  };
  $("#insights").innerHTML = block("By buying timeline", ins.by_timeline) +
    block("By first response time", ins.by_response) + block("By test drive", ins.by_test_drive);
}

/* ------------------------------------------------------------ wiring */
function switchTab(tab) {
  state.activeTab = tab;
  document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.id === `tab-${tab}`));
  if (tab === "dash") refreshDashboard();
}

document.querySelectorAll(".tab-btn").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
$("#composer").addEventListener("submit", (e) => {
  e.preventDefault();
  const v = $("#input").value;
  $("#input").value = "";
  send(v);
});
$("#btn-new").addEventListener("click", () => { if (!state.busy) newChat(); });
$("#btn-stop").addEventListener("click", () => { state.stop = true; });
$("#btn-reset").addEventListener("click", async () => {
  if (state.busy) return;
  if (!confirm("Reset the demo? This clears all conversations, leads and bookings.")) return;
  await api("/api/reset", { method: "POST" });
  await newChat();
  refreshDashboard();
});
$("#mode-select").addEventListener("change", async (e) => {
  await api("/api/mode", { method: "POST", body: JSON.stringify({ mode: e.target.value }) });
  refreshStatus();
});

(async function init() {
  await refreshStatus();
  await loadScenarios();
  await restoreChat();
  setInterval(refreshStatus, 10000);
  setInterval(() => { if (state.activeTab === "dash" && !state.busy) refreshDashboard(); }, 3000);
})();
