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
  let r;
  try {
    r = await fetch(path, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {});
  } catch (e) {
    throw new Error("Server not reachable (was it restarted?). Wait a moment and try again; if it persists, run: python -m app.server");
  }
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
function clearCallView() {
  $("chat").innerHTML = ""; $("events").innerHTML = "";
  $("cart").className = "card muted"; $("cart").textContent = "Empty";
  $("orderJson").className = "card json muted"; $("orderJson").textContent = "—";
  $("stageBadge").textContent = "idle"; $("stageBadge").className = "badge";
}
function setCallButton() {
  const b = $("callBtn");
  b.textContent = callId ? "⏹ End call" : "📞 Call";
  b.classList.toggle("danger", !!callId);
  b.disabled = callId ? false : !selected;  // End call is always allowed
}
// Hang up the live call (retailer switch or End call button). Saved as NO_ORDER on the server.
async function hangUp() {
  if (!callId) return;
  const id = callId;
  if (typeof stopSpeaking === "function") stopSpeaking();
  if (typeof recorder !== "undefined" && recorder && recorder.state === "recording") { recorder.onstop = null; recorder.stop(); }
  callId = null; busy = false;
  try { await api(`/api/calls/${id}/hangup`, {}); } catch (e) { /* call is closed client-side anyway */ }
  addMsg("system", "Call ended by you.");
  setBusy(false); setCallButton(); loadDash();
}

$("retailerList").addEventListener("click", async (e) => {
  const el = e.target.closest(".ret");
  if (!el) return;
  if (selected && el.dataset.id === selected.id) return;
  if (callId) {
    if (!confirm(`End the current call with ${selected.name} and switch?`)) return;
    await hangUp();
  }
  clearCallView();
  selected = retailers.find((r) => r.id === el.dataset.id);
  $("callTitle").textContent = selected.name;
  $("callMeta").textContent = `${selected.id} · ${selected.city} · ${selected.language} · distributor ${selected.distributor} · best time ${selected.window}`;
  setCallButton();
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
    callId = null; setBusy(false); setCallButton(); loadDash();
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
  if (callId) { await hangUp(); return; }   // button acts as "End call" during a call
  if (!selected || busy) return;
  clearCallView();
  addMsg("system", `📞 Calling ${selected.name}…`);
  const who = selected.id;
  $("callBtn").disabled = true; setBusy(true); typing(true);
  try {
    const s = await api("/api/calls", { retailer_id: who });
    typing(false);
    if (!selected || selected.id !== who) return;  // user switched retailer meanwhile
    callId = s.call_id;
    addMsg("agent", s.reply); setBusy(false); renderState(s); setCallButton(); $("msg").focus();
  } catch (e) {
    typing(false); addMsg("error", e.message); setBusy(false); setCallButton();
  }
});

async function sendText(text) {
  if (!callId || busy || !text.trim()) return;
  addMsg("retailer", text); $("msg").value = "";
  setBusy(true); typing(true);
  const t0 = performance.now(), id = callId;
  try {
    const s = await api(`/api/calls/${id}/message`, { text });
    typing(false);
    if (callId !== id) return;  // call was hung up / switched while waiting
    const m = addMsg("agent", s.reply);
    m.title = `${((performance.now() - t0) / 1000).toFixed(1)} s`;
    setBusy(false); renderState(s); if (callId) $("msg").focus();
  } catch (e) { typing(false); if (callId === id) { addMsg("error", e.message); setBusy(false); } }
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

// TTS: 1) the browser's own voice engine (instant; Edge ships Microsoft neural Indian voices,
// Chrome has Google voices), 2) fallback: server neural TTS (edge-tts) if the browser has no
// voice for that language.
const SCRIPT_LANG = [[/[ऀ-ॿ]/g, "hi-IN"], [/[஀-௿]/g, "ta-IN"], [/[ఀ-౿]/g, "te-IN"],
  [/[઀-૿]/g, "gu-IN"], [/[ಀ-೿]/g, "kn-IN"], [/[ഀ-ൿ]/g, "ml-IN"], [/[ঀ-৿]/g, "bn-IN"]];
function langOf(text) {
  let best = "en-IN", n = 0;
  for (const [rx, code] of SCRIPT_LANG) { const k = (text.match(rx) || []).length; if (k > n) { n = k; best = code; } }
  if (best === "hi-IN" && selected && selected.language === "Marathi") best = "mr-IN";
  return best;
}
let voices = [];
const loadVoices = () => { voices = window.speechSynthesis ? speechSynthesis.getVoices() : []; };
if (window.speechSynthesis) { loadVoices(); speechSynthesis.onvoiceschanged = loadVoices; }
// One consistent MALE agent voice per language for the whole call (no male/female jumps).
const MALE = /madhur|prabhat|valluvar|mohan|niranjan|gagan|midhun|bashkar|manohar|hemant|ravi|male/i;
const FEMALE = /swara|neerja|pallavi|shruti|dhwani|sapna|sobhana|tanishaa|aarohi|heera|kalpana|female|google/i;
const voiceCache = {};
function browserVoice(lang) {
  if (voiceCache[lang] !== undefined) return voiceCache[lang];
  if (!voices.length) return null;  // voice list not loaded yet: use server TTS this time, decide later
  const cands = voices.filter((v) => v.lang.replace("_", "-").toLowerCase() === lang.toLowerCase());
  const score = (v) => (MALE.test(v.name) ? 4 : 0) - (FEMALE.test(v.name) ? 3 : 0)
    + (/natural|online|neural/i.test(v.name) ? 2 : 0);
  const best = cands.sort((a, b) => score(b) - score(a))[0];
  // No male voice for this language in the browser -> use the server's male neural voice.
  voiceCache[lang] = best && score(best) > 0 ? best : null;
  return voiceCache[lang];
}
function stopSpeaking() {
  if (audio) audio.pause();
  if (window.speechSynthesis) speechSynthesis.cancel();
}

async function speak(text, onlyIfBusy = false) {
  if (!voiceOn() || !text) return;
  if (onlyIfBusy && !busy) return;  // reply already arrived: skip stale filler
  const lang = langOf(text), v = browserVoice(lang);
  if (v) {
    stopSpeaking();
    const u = new SpeechSynthesisUtterance(text);
    u.voice = v; u.lang = v.lang; u.rate = 1.2;
    await new Promise((res) => { u.onend = res; u.onerror = res; speechSynthesis.speak(u); });
    return;
  }
  try {
    const r = await fetch("/api/tts", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, language: selected && selected.language }) });
    if (!r.ok) return;
    if (onlyIfBusy && !busy) return;
    stopSpeaking();
    audio = new Audio(URL.createObjectURL(await r.blob()));
    await audio.play();
    await new Promise((res) => (audio.onended = res));
  } catch (e) { /* audio is best-effort */ }
}
// Filler only when the agent is genuinely slow (> 2.5 s), at most once every 3 turns, and
// varied, so it masks latency without sounding robotic.
const FILLERS = { Hindi: ["जी, एक second...", "हम्म, देख रहा हूँ...", "जी..."],
                  default: ["One second, please...", "Hmm, let me check...", "Okay..."] };
let turnNo = 0, lastFillerTurn = -10;
function startFiller() {
  clearTimeout(fillerTimer);
  turnNo++;
  if (!voiceOn() || turnNo - lastFillerTurn < 3) return;
  fillerTimer = setTimeout(() => {
    const list = FILLERS[selected && selected.language] || FILLERS.Hindi;
    lastFillerTurn = turnNo;
    speak(list[turnNo % list.length], true);
  }, 2500);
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

// Speech-to-text: record in the browser (any modern browser), transcribe on the server with
// Whisper. Recording stops by itself after ~1.3 s of silence once you have spoken, or when
// you click the mic again.
let stream = null, recorder = null, chunks = [], vadTimer = null;
const SILENCE_MS = 3000;  // pause this long after speaking = end of your turn (click 🎙 to send sooner)
function micStatus(text) { $("msg").placeholder = text || "Reply as the retailer (Hindi / English / Hinglish)…"; }

async function getStream() {
  if (stream) return stream;
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia)
    throw new Error("This browser cannot access the microphone (open http://127.0.0.1:5000, not a file).");
  stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
  return stream;
}

async function listen() {
  if (recorder && recorder.state === "recording") { recorder.stop(); return; }  // click again = stop
  if (!callId || busy) return;
  let s;
  try { s = await getStream(); }
  catch (e) { addMsg("error", "Microphone blocked: " + e.message + " Click the 🔒 in the address bar → allow microphone, then reload."); return; }
  stopSpeaking();  // barge-in: stop the agent talking
  chunks = [];
  recorder = new MediaRecorder(s);
  recorder.ondataavailable = (e) => e.data.size && chunks.push(e.data);
  recorder.onstop = () => {
    if (loudFrames >= 3) return transcribe();  // real speech (~0.3 s+), not a click or noise
    $("micBtn").classList.remove("rec"); micStatus("Didn't hear you. Click 🎙 and speak");
  };
  recorder.start();
  $("micBtn").classList.add("rec"); micStatus("🎙 Listening… speak now (sends after a 3 s pause, or click 🎙 to send now)");

  // Simple voice-activity detection on the mic level.
  const ctx = new (window.AudioContext || window.webkitAudioContext)();
  const an = ctx.createAnalyser(); an.fftSize = 512;
  ctx.createMediaStreamSource(s).connect(an);
  const buf = new Uint8Array(an.fftSize);
  let spoke = false, loudFrames = 0, lastLoud = performance.now(); const t0 = performance.now();
  clearInterval(vadTimer);
  vadTimer = setInterval(() => {
    an.getByteTimeDomainData(buf);
    let peak = 0; for (const v of buf) peak = Math.max(peak, Math.abs(v - 128));
    const now = performance.now();
    // hysteresis: a clear voice (>18) starts the turn; once talking, even soft speech (>7) counts
    if (peak > (spoke ? 7 : 18)) { loudFrames++; if (loudFrames >= 3) spoke = true; lastLoud = now; }
    const done = (spoke && now - lastLoud > SILENCE_MS) || now - t0 > 30000 || (!spoke && now - t0 > 8000);
    if (done && recorder.state === "recording") { clearInterval(vadTimer); ctx.close(); recorder.stop(); }
    if (recorder.state !== "recording") { clearInterval(vadTimer); ctx.close().catch(() => {}); }
  }, 100);
}

async function transcribe() {
  $("micBtn").classList.remove("rec");
  const blob = new Blob(chunks, { type: recorder.mimeType || "audio/webm" });
  if (blob.size < 2000) { micStatus("Didn't hear anything — click 🎙 and speak"); return; }
  micStatus("⏳ Recognising speech…");
  const fd = new FormData();
  fd.append("audio", blob, "speech." + ((recorder.mimeType || "").includes("mp4") ? "mp4" : "webm"));
  fd.append("language", (selected && selected.language) || "Hindi");
  try {
    const r = await fetch("/api/stt", { method: "POST", body: fd });
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || r.statusText);
    micStatus();
    if (d.text) sendText(d.text); else micStatus("Didn't catch that — click 🎙 and try again");
  } catch (e) { micStatus(); addMsg("error", e.message); }
}
$("micBtn").addEventListener("click", listen);
