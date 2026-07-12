// tinytown frontend — plain canvas, no framework.
"use strict";

const TILE = 26;
const TILE_COLORS = [
  "#5f8a46", // GRASS
  "#c7b487", // PATH
  "#4c7fa6", // WATER
  "#b5651d", // CAFE
  "#cf8a3b", // MARKET
  "#8a5e46", // HOUSE
  "#3f7a37", // PARK
  "#265f26", // TREE
  "#d8caa0", // PLAZA
];
const BUILDING_TILES = new Set([3, 4, 5]);

const canvas = document.getElementById("world");
const ctx = canvas.getContext("2d");

let world = null;
let state = null;
let render = new Map();      // villager id -> {x, y} interpolated pixel-tile pos
let selected = null;
let hovered = null;
let showGraph = false;
let voicesOn = false;
const lastSpoken = {};        // villager id -> last line we voiced
const talkThreads = {};       // villager id -> [{who, text}]

// --------------------------------------------------------------------- //
// Networking
// --------------------------------------------------------------------- //
function connect() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws`);
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === "world") onWorld(msg.data);
    else if (msg.type === "state") onState(msg.data);
  };
  ws.onclose = () => setTimeout(connect, 1000);
}

function onWorld(data) {
  world = data;
  canvas.width = world.width * TILE;
  canvas.height = world.height * TILE;
  const sel = document.getElementById("event-loc");
  if (sel.options.length <= 1) {
    for (const [key, loc] of Object.entries(world.locations)) {
      const o = document.createElement("option");
      o.value = key;
      o.textContent = loc.label;
      sel.appendChild(o);
    }
  }
}

function onState(data) {
  state = data;
  for (const v of data.villagers) {
    if (!render.has(v.id)) render.set(v.id, { x: v.x, y: v.y });
  }
  const s = data.llm;
  setText("s-real", s.real_calls);
  setText("s-free", s.free_calls);
  setText("s-cache", s.cache_hits);
  setText("s-mock", s.mock_calls);
  setText("s-skip", s.budget_skips);
  setText("s-tok", fmt(s.input_tokens + s.output_tokens));
  setText("cost", "$" + s.est_cost_usd.toFixed(4));
  const badge = document.getElementById("mode-badge");
  badge.textContent = data.mock_mode ? "mock mode" : "live LLM";
  badge.className = "badge " + (data.mock_mode ? "mock" : "live");
  setText("clock", data.clock);
  setText("phase", data.phase);
  syncSpeedButtons(data.speed);
  renderFeed(data.feed);
  if (voicesOn) speakNew(data.villagers);
  if (selected && panelStale() && !talkBusy()) refreshPanel();
}

// Don't rebuild the panel (which would wipe the input) while the user types.
function talkBusy() {
  const input = document.getElementById("talk-input");
  return input && (document.activeElement === input || input.value.trim() !== "");
}

// --------------------------------------------------------------------- //
// Text-to-speech (browser SpeechSynthesis — no key, no cost)
// --------------------------------------------------------------------- //
function speakNew(villagers) {
  if (!("speechSynthesis" in window)) return;
  const voices = speechSynthesis.getVoices();
  for (const v of villagers) {
    if (v.speech && lastSpoken[v.id] !== v.speech) {
      lastSpoken[v.id] = v.speech;
      const u = new SpeechSynthesisUtterance(v.speech);
      if (voices.length) u.voice = voices[hash(v.name) % voices.length];
      u.pitch = 0.7 + (hash(v.name) % 60) / 100;
      u.rate = 0.9 + (hash(v.job) % 30) / 100;
      speechSynthesis.speak(u);
    }
  }
}
function hash(s) { let h = 0; for (const c of s) h = (h * 31 + c.charCodeAt(0)) | 0; return Math.abs(h); }

function setText(id, v) { document.getElementById(id).textContent = v; }
function fmt(n) { return n >= 1000 ? (n / 1000).toFixed(1) + "k" : String(n); }

// --------------------------------------------------------------------- //
// Render loop
// --------------------------------------------------------------------- //
function tick() {
  if (world) draw();
  requestAnimationFrame(tick);
}

function draw() {
  drawTiles();
  drawLocationLabels();
  if (state) {
    drawEvents(state.events);
    lerpVillagers(state.villagers);
    applyDayNight(state.phase);
    if (showGraph) drawRelationships(state.relationships, state.villagers);
    drawVillagers(state.villagers);
  }
}

function drawTiles() {
  for (let y = 0; y < world.height; y++) {
    for (let x = 0; x < world.width; x++) {
      const t = world.tiles[y][x];
      ctx.fillStyle = TILE_COLORS[t] || TILE_COLORS[0];
      ctx.fillRect(x * TILE, y * TILE, TILE, TILE);
      if (BUILDING_TILES.has(t)) {
        ctx.fillStyle = "rgba(0,0,0,.18)";
        ctx.fillRect(x * TILE, y * TILE, TILE, 6);
      }
      if (t === 7) {
        ctx.fillStyle = "#1e4a1e";
        circle(x * TILE + TILE / 2, y * TILE + TILE / 2, TILE * 0.36);
        ctx.fill();
      }
    }
  }
}

function drawLocationLabels() {
  ctx.font = "10px 'Segoe UI', sans-serif";
  ctx.textAlign = "center";
  ctx.fillStyle = "rgba(255,255,255,.55)";
  for (const loc of Object.values(world.locations)) {
    ctx.fillText(loc.label, loc.x * TILE + TILE / 2, loc.y * TILE - 4);
  }
}

function drawEvents(events) {
  const pulse = 0.5 + 0.5 * Math.sin(Date.now() / 250);
  for (const e of events) {
    const cx = e.x * TILE + TILE / 2;
    const cy = e.y * TILE + TILE / 2;
    ctx.strokeStyle = `rgba(240,120,90,${0.4 + 0.5 * pulse})`;
    ctx.lineWidth = 3;
    ctx.beginPath();
    ctx.arc(cx, cy, TILE * (0.5 + pulse * 0.4), 0, Math.PI * 2);
    ctx.stroke();
    ctx.fillStyle = "#f0785a";
    ctx.font = "16px sans-serif";
    ctx.textAlign = "center";
    ctx.fillText("✦", cx, cy + 5);
  }
}

function lerpVillagers(villagers) {
  for (const v of villagers) {
    const r = render.get(v.id);
    if (!r) continue;
    r.x += (v.x - r.x) * 0.2;
    r.y += (v.y - r.y) * 0.2;
  }
}

function applyDayNight(phase) {
  let color = null;
  if (phase === "night") color = "rgba(20,28,70,0.46)";
  else if (phase === "dusk") color = "rgba(80,40,90,0.26)";
  else if (phase === "dawn") color = "rgba(240,170,90,0.16)";
  if (color) {
    ctx.fillStyle = color;
    ctx.fillRect(0, 0, canvas.width, canvas.height);
  }
}

function centerOf(v) {
  const r = render.get(v.id) || { x: v.x, y: v.y };
  return { x: r.x * TILE + TILE / 2, y: r.y * TILE + TILE / 2 };
}

function drawRelationships(graph, villagers) {
  if (!graph) return;
  const byName = {};
  for (const v of villagers) byName[v.name] = v;
  for (const e of graph.edges) {
    const a = byName[e.a], b = byName[e.b];
    if (!a || !b) continue;
    const pa = centerOf(a), pb = centerOf(b);
    const pos = e.affinity >= 0;
    const mag = Math.min(1, Math.abs(e.affinity));
    ctx.strokeStyle = pos
      ? `rgba(108,196,161,${0.25 + 0.6 * mag})`
      : `rgba(217,99,111,${0.25 + 0.6 * mag})`;
    ctx.lineWidth = 1 + 4 * mag;
    ctx.beginPath();
    ctx.moveTo(pa.x, pa.y);
    ctx.lineTo(pb.x, pb.y);
    ctx.stroke();
  }
}

function drawVillagers(villagers) {
  for (const v of villagers) {
    const { x: cx, y: cy } = centerOf(v);
    drawSprite(cx, cy, v);
    ctx.fillStyle = "rgba(255,255,255,.9)";
    ctx.font = "11px 'Segoe UI', sans-serif";
    ctx.textAlign = "center";
    ctx.fillText(v.name, cx, cy + 22);
    if (v.asleep) {
      ctx.font = "13px sans-serif";
      ctx.fillText("💤", cx + 12, cy - 12);
    }
    if (v.speech) drawBubble(cx, cy - 16, v.speech);
  }
}

// A tiny character sprite: shadow, body, head, and a selection ring.
function drawSprite(cx, cy, v) {
  // shadow
  ctx.fillStyle = "rgba(0,0,0,.25)";
  ctx.beginPath();
  ctx.ellipse(cx, cy + 9, 8, 3, 0, 0, Math.PI * 2);
  ctx.fill();

  if (v.id === selected || v.id === hovered) {
    ctx.strokeStyle = "#fff";
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.arc(cx, cy, 13, 0, Math.PI * 2);
    ctx.stroke();
  }

  // body
  ctx.fillStyle = v.color;
  roundRect(cx - 6, cy - 2, 12, 12, 4);
  ctx.fill();
  ctx.strokeStyle = "rgba(0,0,0,.35)";
  ctx.lineWidth = 1;
  ctx.stroke();

  // head
  ctx.fillStyle = "#f1c9a5";
  circle(cx, cy - 6, 5);
  ctx.fill();
  ctx.strokeStyle = "rgba(0,0,0,.3)";
  ctx.stroke();

  // hair / cap in the villager colour
  ctx.fillStyle = shade(v.color, -0.25);
  ctx.beginPath();
  ctx.arc(cx, cy - 7, 5, Math.PI, 0);
  ctx.fill();
}

function drawBubble(cx, topY, text) {
  ctx.font = "12px 'Segoe UI', sans-serif";
  const maxW = 180;
  const lines = wrap(text, maxW);
  const lineH = 15;
  const w = Math.min(maxW, Math.max(...lines.map((l) => ctx.measureText(l).width))) + 16;
  const h = lines.length * lineH + 12;
  const x = cx - w / 2;
  const y = topY - h;
  roundRect(x, y, w, h, 8);
  ctx.fillStyle = "rgba(250,250,252,.96)";
  ctx.fill();
  ctx.beginPath();
  ctx.moveTo(cx - 6, y + h);
  ctx.lineTo(cx + 6, y + h);
  ctx.lineTo(cx, y + h + 8);
  ctx.closePath();
  ctx.fill();
  ctx.fillStyle = "#1a1a22";
  ctx.textAlign = "center";
  lines.forEach((l, i) => ctx.fillText(l, cx, y + 18 + i * lineH));
}

function wrap(text, maxW) {
  const words = text.split(" ");
  const lines = [];
  let cur = "";
  for (const w of words) {
    const test = cur ? cur + " " + w : w;
    if (ctx.measureText(test).width > maxW && cur) { lines.push(cur); cur = w; }
    else cur = test;
  }
  if (cur) lines.push(cur);
  return lines.slice(0, 4);
}

function circle(x, y, r) { ctx.beginPath(); ctx.arc(x, y, r, 0, Math.PI * 2); }
function roundRect(x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}
function shade(hex, amt) {
  const n = parseInt(hex.slice(1), 16);
  let r = (n >> 16) & 255, g = (n >> 8) & 255, b = n & 255;
  r = Math.max(0, Math.min(255, r + amt * 255));
  g = Math.max(0, Math.min(255, g + amt * 255));
  b = Math.max(0, Math.min(255, b + amt * 255));
  return `rgb(${r | 0},${g | 0},${b | 0})`;
}

// --------------------------------------------------------------------- //
// Activity feed
// --------------------------------------------------------------------- //
function renderFeed(feed) {
  if (!feed) return;
  const el = document.getElementById("feed");
  el.innerHTML = feed.slice().reverse().map((f) => `
    <div class="feed-item ${f.kind}">
      <span class="ft">${f.clock}</span>
      <span>${escapeHtml(f.text)}</span>
    </div>`).join("");
}

// --------------------------------------------------------------------- //
// Interaction
// --------------------------------------------------------------------- //
function canvasPos(evt) {
  const rect = canvas.getBoundingClientRect();
  const sx = canvas.width / rect.width;
  const sy = canvas.height / rect.height;
  return { x: (evt.clientX - rect.left) * sx, y: (evt.clientY - rect.top) * sy };
}

function pick(px, py) {
  if (!state) return null;
  for (const v of state.villagers) {
    const { x: cx, y: cy } = centerOf(v);
    if (Math.hypot(px - cx, py - cy) < 14) return v.id;
  }
  return null;
}

canvas.addEventListener("mousemove", (e) => {
  const p = canvasPos(e);
  hovered = pick(p.x, p.y);
  canvas.style.cursor = hovered ? "pointer" : "default";
});
canvas.addEventListener("click", (e) => {
  const p = canvasPos(e);
  const id = pick(p.x, p.y);
  if (id) { selected = id; refreshPanel(); }
});

let panelLoadedAt = 0;
function panelStale() { return Date.now() - panelLoadedAt > 1500; }

async function refreshPanel() {
  if (!selected) return;
  panelLoadedAt = Date.now();
  const res = await fetch(`/api/villager/${selected}`);
  if (!res.ok) return;
  renderPanel(await res.json());
}

function meter(value, color) {
  return `<div class="meter"><span style="width:${Math.round(value * 100)}%;background:${color}"></span></div>`;
}

function renderPanel(d) {
  const panel = document.getElementById("villager-panel");
  panel.classList.remove("empty");
  const color = (state?.villagers.find((v) => v.id === selected) || {}).color || "#ccc";
  const mems = d.memories.slice().reverse().map((m) => `
    <div class="mem ${m.kind}">
      <div>${escapeHtml(m.content)}</div>
      <div class="mem-meta">
        <span class="kind-tag">${m.kind}</span>
        ${m.source ? `<span>via ${escapeHtml(m.source)}</span>` : ""}
        <span>t${m.tick} · imp ${m.importance}</span>
      </div>
    </div>`).join("");
  const rels = d.relationships.map((r) => {
    const pos = r.affinity >= 0;
    const w = Math.min(50, Math.abs(r.affinity) * 50);
    const left = pos ? 50 : 50 - w;
    const col = pos ? "var(--good)" : "var(--bad)";
    return `<div class="rel-row">
      <span class="rel-name">${escapeHtml(r.name)}</span>
      <span class="rel-bar"><span style="left:${left}%;width:${w}%;background:${col}"></span></span>
      <span class="rel-val">${r.affinity > 0 ? "+" : ""}${r.affinity}</span>
    </div>`;
  }).join("") || "<div class='panel-hint'>No one yet.</div>";

  panel.innerHTML = `
    <div class="v-head">
      <span class="v-dot" style="background:${color}"></span>
      <span class="v-name">${escapeHtml(d.name)}</span>
    </div>
    <div class="v-job">${escapeHtml(d.job)} · ${escapeHtml(d.action || "")}${d.asleep ? " 💤" : ""}</div>

    <div class="needs">
      <div class="need"><div class="need-label"><span>energy</span><span>${Math.round(d.energy*100)}%</span></div>${meter(d.energy, "var(--accent)")}</div>
      <div class="need"><div class="need-label"><span>social</span><span>${Math.round(d.social*100)}%</span></div>${meter(d.social, "var(--accent-2)")}</div>
    </div>

    <div class="section-label">Current thought</div>
    <div class="thought">${escapeHtml(d.thought)}</div>

    <div class="section-label">Goals</div>
    <ul class="goals">${d.goals.map((g) => `<li>${escapeHtml(g)}</li>`).join("")}</ul>

    <div class="section-label">Relationships</div>
    ${rels}

    <div class="section-label">Talk to ${escapeHtml(d.name)}</div>
    <div class="talk">
      <div class="talk-thread" id="talk-thread"></div>
      <form class="talk-form" id="talk-form">
        <input id="talk-input" placeholder="Say something…" autocomplete="off" />
        <button type="submit">Say</button>
      </form>
    </div>

    <div class="section-label">Memory stream (${d.memories.length})</div>
    <div class="mem-stream">${mems || "<div class='panel-hint'>No memories yet.</div>"}</div>
  `;
  renderThread();
  document.getElementById("talk-form").addEventListener("submit", onSay);
}

function renderThread() {
  const el = document.getElementById("talk-thread");
  if (!el) return;
  const thread = talkThreads[selected] || [];
  el.innerHTML = thread.map((m) =>
    `<div class="talk-line ${m.who}">${escapeHtml(m.text)}</div>`).join("");
  el.scrollTop = el.scrollHeight;
}

async function onSay(e) {
  e.preventDefault();
  const input = document.getElementById("talk-input");
  const text = input.value.trim();
  if (!text || !selected) return;
  const id = selected;
  (talkThreads[id] = talkThreads[id] || []).push({ who: "you", text });
  input.value = "";
  renderThread();
  const res = await fetch(`/api/villager/${id}/say`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text }),
  });
  if (!res.ok) return;
  const d = await res.json();
  (talkThreads[id] = talkThreads[id] || []).push({ who: "them", text: d.reply });
  if (selected === id) renderThread();
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// --------------------------------------------------------------------- //
// Controls
// --------------------------------------------------------------------- //
async function setSpeed(speed) {
  await fetch("/api/control/speed", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ speed }),
  });
  syncSpeedButtons(speed);
}
function syncSpeedButtons(speed) {
  document.getElementById("btn-pause").classList.toggle("active", speed === 0);
  document.getElementById("btn-1x").classList.toggle("active", speed === 1);
  document.getElementById("btn-5x").classList.toggle("active", speed === 5);
}
document.getElementById("btn-pause").onclick = () => setSpeed(0);
document.getElementById("btn-1x").onclick = () => setSpeed(1);
document.getElementById("btn-5x").onclick = () => setSpeed(5);

document.getElementById("btn-graph").onclick = (e) => {
  showGraph = !showGraph;
  e.target.classList.toggle("active", showGraph);
};
document.getElementById("btn-reset").onclick = async () => {
  if (!confirm("Start a fresh town? This wipes all memories and relationships.")) return;
  await fetch("/api/reset", { method: "POST" });
  selected = null;
  const panel = document.getElementById("villager-panel");
  panel.classList.add("empty");
  panel.innerHTML = '<div class="panel-hint">Click a villager to inspect their mind.</div>';
};

document.getElementById("btn-voices").onclick = (e) => {
  voicesOn = !voicesOn;
  e.target.classList.toggle("active", voicesOn);
  if (!voicesOn && "speechSynthesis" in window) speechSynthesis.cancel();
};

// ---- modal ---- //
const modal = document.getElementById("modal");
const modalBody = document.getElementById("modal-body");
function openModal(html) { modalBody.innerHTML = html; modal.classList.remove("hidden"); }
function closeModal() { modal.classList.add("hidden"); }
document.getElementById("modal-close").onclick = closeModal;
modal.addEventListener("click", (e) => { if (e.target === modal) closeModal(); });

// ---- Gazette ---- //
document.getElementById("btn-gazette").onclick = async () => {
  const d = await (await fetch("/api/gazette")).json();
  const editions = d.editions.slice().reverse();
  const body = editions.length
    ? editions.map((e) => `
        <div class="gazette-edition">
          <div class="gazette-title">${escapeHtml(e.title)}</div>
          <div class="gazette-body">${escapeHtml(e.body)}</div>
        </div>`).join("")
    : "<p class='panel-hint'>No editions yet — the Gazette publishes at midnight. Try 5× speed.</p>";
  openModal(`<h2>📰 The Tinytown Gazette</h2>${body}`);
};

// ---- Rumor distortion tree ---- //
document.getElementById("btn-rumors").onclick = async () => {
  const d = await (await fetch("/api/rumors")).json();
  const items = d.rumors.filter((r) => r.hops > 0);
  const list = items.length
    ? `<div class="rumor-list">${items.map((r) => `
        <div class="rumor-item" data-root="${r.root_id}">
          <div class="hops">${r.hops} tellings · started by ${escapeHtml(r.origin_agent)}</div>
          <div>${escapeHtml(r.content)}</div>
        </div>`).join("")}</div>`
    : "<p class='panel-hint'>No rumors have spread yet. Give the town a little time.</p>";
  openModal(`<h2>🌱 Rumor mill</h2><p class="panel-hint">Click a rumor to see how it mutated as it traveled.</p>${list}`);
  modalBody.querySelectorAll(".rumor-item").forEach((el) =>
    el.addEventListener("click", () => showChain(el.dataset.root)));
};

async function showChain(rootId) {
  const d = await (await fetch(`/api/rumor/${rootId}`)).json();
  const chain = d.chain;
  const byId = {};
  chain.forEach((c) => (byId[c.id] = c));
  const nodes = chain.map((c, i) => {
    const parent = c.parent_id ? byId[c.parent_id] : null;
    const mutated = parent && parent.content !== c.content;
    const who = c.source
      ? `<b>${escapeHtml(c.agent)}</b> heard it from ${escapeHtml(c.source)}`
      : `<b>${escapeHtml(c.agent)}</b> (origin)`;
    return `
      <div class="chain-node">
        <div class="chain-rail"><div class="chain-dot"></div>${i < chain.length - 1 ? '<div class="chain-line"></div>' : ""}</div>
        <div class="chain-body">
          <div class="chain-who">${who}</div>
          <div class="chain-text ${mutated ? "mutated" : ""}">${escapeHtml(c.content)}</div>
        </div>
      </div>`;
  }).join("");
  openModal(`<h2>🌱 How the rumor traveled</h2>
    <p class="panel-hint">Lines in <span style="color:var(--accent)">orange</span> mutated from the previous telling.</p>
    <div class="chain">${nodes}</div>`);
}

document.getElementById("event-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = document.getElementById("event-text");
  const loc = document.getElementById("event-loc").value;
  const text = input.value.trim();
  if (!text) return;
  await fetch("/api/event", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text, location: loc || null }),
  });
  input.value = "";
});

connect();
requestAnimationFrame(tick);
