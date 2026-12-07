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
