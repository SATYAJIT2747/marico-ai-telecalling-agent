// Marico AI Telecalling Agent — web client (plain JS)
const $ = (id) => document.getElementById(id);
let retailers = [], selected = null, callId = null, busy = false;

const QUICK = [
  "हाँ जी, बोलिए",
  "Parachute 500 ml के 10 piece भेज दो",
  "10 nahi, 15 kar do",
  "2 box bhej do",
  "pichhli baar se thoda zyada bhej do",
  "Can we continue in English?",
  "Koi extra discount milega?",
  "Abhi busy hoon, 5 baje ke baad call karna",
  "Pichhla order galat aaya tha, quantity kam thi",
  "Kisi insaan se baat karao",
  "Mujhe dobara call mat karna",
  "Main Sharma ji nahi hoon, galat number hai",
  "bas itna hi",
  "haan, confirm kar do",
];

async function api(path, body) {
  const r = await fetch(path, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {});
  const data = await r.json();
  if (!r.ok) throw new Error(data.error || r.statusText);
  return data;
}

// ---------- retailers ----------
function renderRetailers() {
  const q = $("search").value.toLowerCase();
  $("retailerList").innerHTML = retailers
    .filter((r) => !q || `${r.id} ${r.name} ${r.city} ${r.language}`.toLowerCase().includes(q))
    .map((r) => `<div class="ret ${selected && selected.id === r.id ? "sel" : ""}" data-id="${r.id}">
        <div class="name">${r.name}${r.dnc === "Yes" ? '<span class="tag dnc">DO NOT CALL</span>' : ""}</div>
        <div class="meta">${r.id} · ${r.city} · ${r.language}<span class="tag">${r.segment}</span></div>
      </div>`).join("");
}
$("retailerList").addEventListener("click", (e) => {
  const el = e.target.closest(".ret");
  if (!el || busy) return;
  selected = retailers.find((r) => r.id === el.dataset.id);
  $("callTitle").textContent = selected.name;
  $("callMeta").textContent = `${selected.id} · ${selected.city} · ${selected.language} · distributor ${selected.distributor} · best time ${selected.window}`;
  $("callBtn").disabled = false;
  renderRetailers();
});
$("search").addEventListener("input", renderRetailers);

// ---------- chat ----------
function addMsg(role, text) {
  const d = document.createElement("div");
  d.className = `msg ${role}`;
  if (role === "agent" || role === "retailer") {
    d.innerHTML = `<div class="who">${role === "agent" ? "AI agent" : "Retailer (you)"}</div>`;
    d.appendChild(document.createTextNode(text));
  } else d.textContent = text;
  $("chat").appendChild(d);
  $("chat").scrollTop = $("chat").scrollHeight;
  return d;
}
function typing(on) {
  let t = document.querySelector(".typing");
  if (on && !t) { t = document.createElement("div"); t.className = "typing"; t.textContent = "Agent is speaking…"; $("chat").appendChild(t); }
  if (!on && t) t.remove();
  $("chat").scrollTop = $("chat").scrollHeight;
}
function setBusy(b) {
  busy = b;
  const live = callId && !b;
  $("msg").disabled = !live; $("sendBtn").disabled = !live;
  document.querySelectorAll("#quick button").forEach((x) => (x.disabled = !live));
}

// ---------- side panels ----------
function renderState(s) {
  const badge = $("stageBadge");
  badge.textContent = s.stage || "idle";
  badge.className = `badge ${s.stage || ""}`;
  const lines = (s.cart && s.cart.lines) || [];
  $("cart").className = "card" + (lines.length ? "" : " muted");
  $("cart").innerHTML = lines.length
    ? lines.map((l) => `<div class="cart-line"><span>${l.name} × ${l.qty}</span><span>₹${l.line_value.toFixed(0)}</span></div>`).join("")
      + `<div class="cart-total"><span>Total</span><span>₹${s.cart.total_inr.toFixed(0)}</span></div>`
    : "Empty";
  for (const e of s.events || []) {
    const d = document.createElement("div");
    if (e.tool) { d.className = "ev"; d.textContent = `→ ${e.tool}(${JSON.stringify(e.args)})`; }
    else {
      const r = e.result, blocked = r && typeof r === "object" && r.ok === false;
      d.className = "ev res" + (blocked ? " blocked" : "");
      d.textContent = `← ${e.result_of}: ${JSON.stringify(r).slice(0, 220)}`;
    }
    $("events").appendChild(d);
  }
  $("events").scrollTop = $("events").scrollHeight;
  if (s.order) { $("orderJson").className = "card json"; $("orderJson").textContent = JSON.stringify(s.order, null, 2); }
  if (s.ended) {
    addMsg("system", `Call ended · outcome: ${s.outcome}`);
    callId = null; setBusy(false); $("callBtn").disabled = !selected; loadDash();
  }
}

async function loadDash() {
  try {
    const d = await api("/api/dashboard");
    const outc = d.calls.map((c) => `<div class="dash-row"><span>${c.outcome}</span><b>${c.n}</b></div>`).join("") || '<span class="muted">No calls yet</span>';
    const total = d.orders.reduce((a, o) => a + o.total, 0);
    $("dash").innerHTML = outc
      + `<div class="dash-row" style="margin-top:6px"><span>Orders value</span><b>₹${total.toFixed(0)}</b></div>`
      + `<div class="dash-row"><span>Callbacks / escalations / insights</span><b>${d.callbacks.length} / ${d.escalations.length} / ${d.insights.length}</b></div>`;
  } catch (e) { /* ignore */ }
}

// ---------- actions ----------
$("callBtn").addEventListener("click", async () => {
  if (!selected || busy) return;
  $("chat").innerHTML = ""; $("events").innerHTML = "";
  $("orderJson").className = "card json muted"; $("orderJson").textContent = "—";
  addMsg("system", `📞 Calling ${selected.name}…`);
  $("callBtn").disabled = true; setBusy(true); typing(true);
  try {
    const s = await api("/api/calls", { retailer_id: selected.id });
    callId = s.call_id; typing(false);
    addMsg("agent", s.reply); setBusy(false); renderState(s); $("msg").focus();
  } catch (e) {
    typing(false); addMsg("error", e.message); setBusy(false); $("callBtn").disabled = false;
  }
});

async function sendText(text) {
  if (!callId || busy || !text.trim()) return;
  addMsg("retailer", text); $("msg").value = "";
  setBusy(true); typing(true);
  const t0 = performance.now();
  try {
    const s = await api(`/api/calls/${callId}/message`, { text });
    typing(false);
    const m = addMsg("agent", s.reply);
    m.title = `${((performance.now() - t0) / 1000).toFixed(1)} s`;
    setBusy(false); renderState(s); if (callId) $("msg").focus();
  } catch (e) { typing(false); addMsg("error", e.message); setBusy(false); }
}
$("composer").addEventListener("submit", (e) => { e.preventDefault(); sendText($("msg").value); });

$("resetBtn").addEventListener("click", async () => {
  if (!confirm("Reload data from Excel and clear all calls, orders, callbacks?")) return;
  await api("/api/reset", {}); location.reload();
});

// ---------- init ----------
QUICK.forEach((q) => {
  const b = document.createElement("button"); b.textContent = q; b.disabled = true;
  b.onclick = () => sendText(q); $("quick").appendChild(b);
});
api("/api/retailers").then((r) => { retailers = r; renderRetailers(); });
loadDash();

// ---------- tabs ----------
document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => {
  document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === t));
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("hidden", v.id !== t.dataset.view));
  if (t.dataset.view === "campaignView") loadCampaign();
}));

// ---------- campaign ----------
let campTimer = null;
async function loadCampaign() {
  const c = await api("/api/campaign");
  const rows = c.queue.map((q) => `<tr><td>${q.priority.toFixed(2)}</td><td><b>${q.name}</b><br><span class="muted">${q.retailer_id} · ${q.language}</span></td>
      <td>${q.slot}</td><td class="small">${q.reason}</td><td><span class="st ${q.status}">${q.status}</span>${q.attempts > 1 ? ` ×${q.attempts}` : ""}</td><td>${q.outcome || ""}</td></tr>`).join("");
  $("queueTable").innerHTML = `<tr><th>Priority</th><th>Retailer</th><th>Slot</th><th>Why call today</th><th>Status</th><th>Outcome</th></tr>`
    + (rows || `<tr><td colspan="6" class="muted">Queue empty. Press "Plan today's calls".</td></tr>`);
  $("campLog").innerHTML = c.log.map((l) => `<div class="ev">${l}</div>`).join("");
  const by = {}; c.queue.forEach((q) => { by[q.status] = (by[q.status] || 0) + 1; });
  $("campSum").innerHTML = Object.entries(by).map(([k, v]) => `<div class="dash-row"><span>${k}</span><b>${v}</b></div>`).join("")
    + `<div class="dash-row"><span>Running</span><b>${c.running ? "yes" : "no"}</b></div>`;
  $("runBtn").disabled = c.running;
  clearTimeout(campTimer);
  if (c.running) campTimer = setTimeout(loadCampaign, 2000); else loadDash();
}
$("planBtn").addEventListener("click", async () => { const r = await api("/api/campaign/plan", {}); loadCampaign(); alert(`Queued ${r.queued} calls, skipped ${r.skipped} (DNC / nothing due / cooldown).`); });
$("runBtn").addEventListener("click", async () => {
  try { await api("/api/campaign/run", { workers: +$("nWorkers").value, max_calls: +$("nCalls").value }); }
  catch (e) { alert(e.message); }
  setTimeout(loadCampaign, 500);
});

// ---------- voice: browser STT + server neural TTS + filler ----------
const STT_LANG = { Hindi: "hi-IN", Tamil: "ta-IN", Telugu: "te-IN", Gujarati: "gu-IN", Kannada: "kn-IN",
  Malayalam: "ml-IN", Marathi: "mr-IN", Bengali: "bn-IN", Assamese: "as-IN", Odia: "or-IN" };
const FILLER = { Hindi: "जी, एक second...", default: "One second, please..." };
let audio = null, fillerTimer = null;
const voiceOn = () => $("voiceOn").checked;

async function speak(text, onlyIfBusy = false) {
  if (!voiceOn() || !text) return;
  try {
    const r = await fetch("/api/tts", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, language: selected && selected.language }) });
    if (!r.ok) return;
    if (onlyIfBusy && !busy) return;  // reply already arrived: skip stale filler
    if (audio) audio.pause();
    audio = new Audio(URL.createObjectURL(await r.blob()));
    await audio.play();
    await new Promise((res) => (audio.onended = res));
  } catch (e) { /* audio is best-effort */ }
}
// While the agent is thinking > 1.2 s, play a short human filler (masks LLM latency on a call).
function startFiller() {
  clearTimeout(fillerTimer);
  if (!voiceOn()) return;
  fillerTimer = setTimeout(() => speak(FILLER[selected && selected.language] || FILLER.Hindi, true), 1200);
}
function stopFiller() { clearTimeout(fillerTimer); }

// Hook into the chat: speak each agent reply; filler while waiting.
const _addMsg = addMsg;
addMsg = function (role, text) {
  const d = _addMsg(role, text);
  if (role === "agent") { stopFiller(); speak(text).then(() => { if (voiceOn() && callId && !busy) listen(); }); }
  return d;
};
const _setBusy = setBusy;
setBusy = function (b) { _setBusy(b); $("micBtn").disabled = !(callId && !b); if (b && callId) startFiller(); else stopFiller(); };

const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
let rec = null;
function listen() {
  if (!SR) { alert("Speech recognition needs Chrome or Edge."); return; }
  if (rec) { rec.stop(); return; }
  rec = new SR();
  rec.lang = STT_LANG[selected && selected.language] || "hi-IN";
  rec.interimResults = false; rec.maxAlternatives = 1;
  $("micBtn").classList.add("rec");
  rec.onresult = (e) => { const t = e.results[0][0].transcript; if (t) sendText(t); };
  rec.onend = () => { rec = null; $("micBtn").classList.remove("rec"); };
  rec.onerror = () => { rec = null; $("micBtn").classList.remove("rec"); };
  rec.start();
}
$("micBtn").addEventListener("click", listen);
