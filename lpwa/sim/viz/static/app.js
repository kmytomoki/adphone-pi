// LoRa メッシュ可視化の画面。計算はすべてサーバー側の本物のシミュレータが行い、
// ここはイベント列を時刻 T まで読んで絵にする。巻き戻しは「T までのイベントを読み直す」だけで済む。
"use strict";

const ICONS = {
  pointer: '<path d="m3 3 7.07 16.97 2.51-7.39 7.39-2.51L3 3z"/><path d="m13 13 6 6"/>',
  send: '<path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/>',
  power: '<path d="M12 2v10"/><path d="M18.4 6.6a9 9 0 1 1-12.77.04"/>',
  unlink: '<path d="m18.84 12.25 1.72-1.71a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="m5.17 11.75-1.71 1.71a5 5 0 0 0 7.07 7.07l1.71-1.71"/><path d="M8 2v3M2 8h3M16 19v3M19 16h3"/>',
  plus: '<path d="M5 12h14M12 5v14"/>',
  link: '<path d="M9 17H7A5 5 0 0 1 7 7h2"/><path d="M15 7h2a5 5 0 1 1 0 10h-2"/><path d="M8 12h8"/>',
  trash: '<path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/>',
  fit: '<path d="M8 3H5a2 2 0 0 0-2 2v3M21 8V5a2 2 0 0 0-2-2h-3M3 16v3a2 2 0 0 0 2 2h3M16 21h3a2 2 0 0 0 2-2v-3"/>',
  play: '<path d="M6 3 20 12 6 21Z"/>',
  pause: '<path d="M7 4v16M17 4v16"/>',
  next: '<path d="M5 4l10 8-10 8Z"/><path d="M19 5v14"/>',
  back: '<path d="M19 20 9 12l10-8Z"/><path d="M5 19V5"/>',
};
const KIND = {
  origin: { label: "送信", color: "var(--op)" }, relay: { label: "中継", color: "var(--op)" },
  retry: { label: "再送", color: "var(--notice)" }, ack: { label: "ACK", color: "var(--ack)" },
  hop_ack: { label: "区間ACK", color: "var(--ack)" }, nack: { label: "NACK", color: "var(--notice)" },
  announce: { label: "広告", color: "var(--muted)" },
};
const WHY = {
  ok: { label: "受信", cls: "ok", text: "受信できた" },
  weak: { label: "弱い", cls: "warn", text: "フェージングで受信感度を下回った" },
  collision: { label: "衝突", cls: "ng", text: "別の送信と時間が重なり、どちらも強さが足りなかった" },
  half_duplex: { label: "送信中", cls: "ng", text: "受信側も送信中で聞けなかった（半二重）" },
  noise: { label: "雑音", cls: "warn", text: "その他の要因で失われた" },
  outage: { label: "途絶", cls: "ng", text: "リンクが切れていた" },
  masked: { label: "遮断", cls: "ng", text: "配線にないリンクなので受信側が捨てた" },
};
const DECISION = {
  relay_cancelled: "他の中継が聞こえたので中継を取りやめた", duplicates: "同じパケットなので捨てた（重複）",
  retries: "ACK が来ないので送り直した", hop_retries: "次のノードの転送が聞こえないので区間を送り直した",
  hop_failures: "区間の送り直しをあきらめた", links_failed: "届かないリンクとして記録した",
  nacks_received: "経路が切れたという通知を受けた", budget_drops: "送信予算を超えそうなので中継を止めた",
  broadcast_retries: "中継が聞こえないので同報を送り直した", key_requests: "相手の鍵を要求した",
  send_expired: "鍵が届かず送信を破棄した",
};
const ROUTER_EVENT = {
  send_failed: { text: "ACK が来ず、ルーターがあきらめた", cls: "ng" }, delivered: { text: "ACK を受け取った", cls: "ok" },
  key_wait: { text: "相手の鍵を待っている", cls: "warn" }, key_ready: { text: "鍵が届いたので送る", cls: "" },
  broadcast_relayed: { text: "同報が中継されたのを聞いた", cls: "" },
  broadcast_unconfirmed: { text: "同報の中継を確認できなかった", cls: "warn" },
};
const ROLE_LABEL = { CLIENT: "通常", ROUTER: "中継役", CLIENT_MUTE: "中継しない" };
const PROMPTS = {
  select: "ノードを動かすとドラッグした距離で電波の強さが変わります。ノードやリンクを押すと詳細が出ます。背景のドラッグで移動、ホイールで拡大。",
  send: "送信元のノードを押してください。",
  power: "ノードを押すと止まります。もう一度押すと再起動します。",
  cut: "リンクを押すと切れます。もう一度押すと戻ります。",
  add: "空いている場所を押すとノードを置きます。時刻は 0 に戻ります。",
  wire: "2 台のノードを順に押すとリンクを足す・外します。最初の配線は今届いているリンクです。",
  remove: "ノードを押すと消します。時刻は 0 に戻ります。",
};
const BROADCAST = 0xFFFF;
const HOLD = 0.2;          // 受信の結果を残す時間（シミュレーションの秒）
const AIR_REAL = 0.6;      // 1 回の送信・結果の表示に最低これだけ実時間をかける（秒）
const NO_PACING_SPEED = 100;
const $ = (id) => document.getElementById(id);
const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

const S = {
  snap: null, events: [], cursor: 0, head: 0, T: 0, playing: false, speed: 10, skip: false,
  txs: [], txById: new Map(), maxAir: 0.2, ptr: 0, lastT: 0, curSeq: null, tween: null,
  fetching: false, tool: "select", pick: null, lastFlow: null, detail: null, nodeInfo: null,
  view: { s: 0.1, ox: 0, oy: 0 }, dirtyMap: true, dirtyLists: true, airShown: false,
  showAnnounce: false, showDecision: true, drag: null, error: "", errorUntil: 0, rate: 0,
};
let W = emptyWorld();

function emptyWorld() {
  return { alive: {}, cuts: new Set(), msgs: new Map(), sent: 0, delivered: 0, latencies: [], txCount: 0, rx: {},
           airByNode: {}, airTotal: 0, midExp: new Map() };
}

// ── サーバーとのやり取り（順番を保つために 1 本につなぐ） ───────
let chain = Promise.resolve();
function call(path, body, opts = {}) {
  const run = async () => {
    const res = await fetch(path, body === undefined ? undefined : {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(opts.noCursor ? body : { ...body, cursor: S.cursor }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "サーバーが要求を受け付けませんでした");
    return data;
  };
  const p = chain.then(run);
  chain = p.catch(() => {});
  return p;
}
function fail(e) { S.error = e.message; S.errorUntil = performance.now() + 5000; renderPrompt(); }

function resetClientState() {
  S.events = []; S.cursor = 0; S.head = 0; S.T = 0; S.lastT = 0; S.ptr = 0; S.txs = []; S.txById = new Map();
  S.maxAir = 0.2; S.curSeq = null; S.tween = null; S.pick = null; S.detail = null; S.nodeInfo = null;
  W = emptyWorld();
}
function ingest(r) {
  if (r.snapshot) applySnapshot(r.snapshot);
  for (const e of r.events) {
    if (e.seq < S.events.length) continue;
    S.events.push(e);
    if (e.k === "tx") {
      const tx = { ...e, rx: null, overlap: [] };
      S.txs.push(tx); S.txById.set(e.id, tx);
      S.maxAir = Math.max(S.maxAir, e.air);
    } else if (e.k === "txe") {
      const tx = S.txById.get(e.id);
      if (tx) { tx.rx = e.rx; tx.overlap = e.overlap; }
    }
  }
  S.cursor = r.cursor; S.head = r.t;
  S.dirtyLists = true;
}
function applySnapshot(snap) {
  S.snap = snap; S.dirtyMap = true;
  $("traffic-on").checked = snap.traffic.on;
  const flows = snap.config.flows;
  $("flow-note").textContent = flows.length ? "流れ: " + flows.map((f) => f[0] + " から " + f[1]).join("、") : "生きているノードからランダムに選びます";
}
async function newSession(cfg, keepView) {
  const r = await call("/api/session", cfg, { noCursor: true });
  resetClientState();
  ingest(r);
  syncHeader();
  if (!keepView) fitView();
  S.dirtyMap = S.dirtyLists = true;
  renderDetail();
}
function action(body) { return call("/api/action", body).then(ingest).catch(fail); }

// ── 時刻 T の世界（イベントを順に読む） ──────────────────────
function applyEvent(e) {
  const key = (x) => x.join("-");
  switch (e.k) {
    case "send": {
      W.msgs.set(key(e.exp), { key: key(e.exp), t: e.t, src: e.src, dest: e.dest, receivers: new Map(), dup: 0, tx: 0, air: 0,
                               resends: 0, failed: false, acked: false, txs: [] });
      if (e.dest !== BROADCAST) W.sent++;
      break;
    }
    case "tx": {
      W.txCount++;
      W.airByNode[e.node] = (W.airByNode[e.node] || 0) + e.air;
      W.airTotal += e.air;
      if (e.exp) {
        const m = W.msgs.get(key(e.exp));
        if (m) { m.tx++; m.air += e.air; m.txs.push(e.id); }
        if (e.key) W.midExp.set(e.key[0] + ":" + e.key[1], key(e.exp));
      }
      break;
    }
    case "txe":
      for (const r of e.rx) W.rx[r.why] = (W.rx[r.why] || 0) + 1;
      break;
    case "deliver": {
      const m = e.exp && W.msgs.get(key(e.exp));
      if (m && (m.dest === BROADCAST || m.dest === e.node)) {
        if (m.receivers.has(e.node)) m.dup++;
        else {
          m.receivers.set(e.node, e.t);
          if (m.dest === e.node) { W.delivered++; W.latencies.push(e.t - m.t); }
        }
      }
      break;
    }
    case "router": {
      const m = W.msgs.get(W.midExp.get(e.node + ":" + e.info.msg_id));
      if (m && e.event === "send_failed") m.failed = true;
      if (m && e.event === "delivered") m.acked = true;
      break;
    }
    case "resend": {
      const m = W.msgs.get(key(e.exp));
      if (m) { m.resends++; m.failed = false; }
      W.midExp.set(e.node + ":" + e.msg_id, key(e.exp));
      break;
    }
    case "node": W.alive[e.node] = e.state === "start"; S.dirtyMap = true; break;
    case "link":
      if (e.state === "cut") W.cuts.add(e.a + "-" + e.b); else W.cuts.delete(e.a + "-" + e.b);
      S.dirtyMap = true;
      break;
  }
}
function syncWorld() {
  if (S.T < S.lastT - 1e-9) { W = emptyWorld(); S.ptr = 0; S.dirtyMap = true; S.dirtyLists = true; }
  S.lastT = S.T;
  while (S.ptr < S.events.length && S.events[S.ptr].t <= S.T + 1e-9) { applyEvent(S.events[S.ptr]); S.ptr++; S.dirtyLists = true; }
}
const isAlive = (a) => W.alive[a] !== false;
function activeTxs(T) {
  const out = [];
  for (let i = S.txs.length - 1; i >= 0; i--) {
    const tx = S.txs[i];
    if (tx.t > T) continue;
    if (tx.t < T - S.maxAir - HOLD) break;
    if (T < tx.end + HOLD) out.push(tx);
  }
  return out;
}
function eventVisible(e) {
  if (e.k === "tx" || e.k === "txe") {
    const tx = S.txById.get(e.id);
    if (tx && tx.kind === "announce") return S.showAnnounce;
    return true;
  }
  if (e.k === "decision") return e.stat === "duplicates" ? S.showAnnounce : S.showDecision;
  if (e.k === "router") return S.showDecision && !!ROUTER_EVENT[e.event];
  return true;
}

// ── 時計 ────────────────────────────────────────────────────
function lookahead() { return Math.max((S.snap ? S.snap.airtime_30b : 0.2) + 0.4, S.speed * 0.3); }
function clockRate(active) {
  if (S.speed >= NO_PACING_SPEED || !active.length) return S.speed;
  let rate = S.speed;
  for (const tx of active) rate = Math.min(rate, (S.T < tx.end ? tx.air : HOLD) / AIR_REAL);
  return rate;
}
function nextEventAfter(T) {
  let lo = S.ptr;
  while (lo < S.events.length && S.events[lo].t <= T + 1e-9) lo++;
  return lo < S.events.length ? S.events[lo] : null;
}
function fetchMore(active) {
  if (S.fetching) return;
  const need = S.head < S.T + lookahead();
  if (!need) return;
  S.fetching = true;
  const useStep = S.skip && !active.length && !nextEventAfter(S.T);
  const req = useStep ? call("/api/step", {}) : call("/api/advance", { until: S.T + lookahead() });
  req.then(ingest).catch(fail).finally(() => { S.fetching = false; });
}
let lastFrame = performance.now(), lastLists = 0, lastNode = 0;
function frame(now) {
  const dt = Math.min(0.1, (now - lastFrame) / 1000);
  lastFrame = now;
  if (S.snap) {
    if (S.tween) {
      const u = Math.min(1, (now - S.tween.start) / S.tween.dur);
      S.T = S.tween.from + (S.tween.to - S.tween.from) * u;
      if (u >= 1) S.tween = null;
    } else if (S.playing) {
      const active = activeTxs(S.T);
      S.rate = clockRate(active);
      if (S.skip && !active.length) {
        const nxt = nextEventAfter(S.T);
        if (nxt) S.T = nxt.t;
      } else {
        S.T += S.rate * dt;
      }
      S.T = Math.min(S.T, S.head);
      fetchMore(active);
    }
    syncWorld();
    if (S.dirtyMap) { renderMap(); S.dirtyMap = false; }
    renderAir();
    renderClock();
    if (S.dirtyLists && now - lastLists > 200) { renderLists(); lastLists = now; S.dirtyLists = false; }
    if (S.playing && S.detail && S.detail.type === "node" && now - lastNode > 1000) { lastNode = now; loadNode(S.detail.addr); }
    if (S.error && now > S.errorUntil) { S.error = ""; renderPrompt(); }
  }
  requestAnimationFrame(frame);
}

// 1 イベントずつ進める・戻す
async function stepForward() {
  setPlaying(false);
  let target = null;
  for (let tries = 0; tries < 40 && !target; tries++) {
    target = findVisible(1);
    if (!target) ingest(await call("/api/step", {}));
  }
  if (target) goTo(target);
}
function stepBack() {
  setPlaying(false);
  const target = findVisible(-1);
  if (target) goTo(target); else { S.curSeq = null; S.T = 0; S.tween = null; S.dirtyLists = true; }
}
function findVisible(dir) {
  const cur = S.curSeq;
  if (dir > 0) {
    for (let i = cur === null ? 0 : cur + 1; i < S.events.length; i++) {
      const e = S.events[i];
      if ((cur !== null || e.t >= S.T) && eventVisible(e)) return e;
    }
    return null;
  }
  for (let i = (cur === null ? S.ptr : cur) - 1; i >= 0; i--) if (eventVisible(S.events[i])) return S.events[i];
  return null;
}
function goTo(e) {
  S.curSeq = e.seq;
  S.tween = (reduceMotion || e.t <= S.T) ? null : { from: S.T, to: e.t, start: performance.now(), dur: Math.min(500, 120 + (e.t - S.T) * 800) };
  if (!S.tween) S.T = e.t;
  S.dirtyLists = true;
}
function setPlaying(on) {
  S.playing = on;
  S.tween = null;
  const b = $("play");
  b.innerHTML = icon(on ? "pause" : "play");
  b.setAttribute("aria-label", on ? "一時停止" : "再生");
  if (on) S.curSeq = null;
}

// ── 地図 ────────────────────────────────────────────────────
const svg = $("map");
const NS = "http://www.w3.org/2000/svg";
const sx = (x) => S.view.ox + x * S.view.s;
const sy = (y) => S.view.oy - y * S.view.s;
const wx = (px) => (px - S.view.ox) / S.view.s;
const wy = (py) => (S.view.oy - py) / S.view.s;
function fitView() {
  if (!S.snap) return;
  const r = svg.getBoundingClientRect();
  const xs = S.snap.nodes.map((n) => n.x), ys = S.snap.nodes.map((n) => n.y);
  const minX = Math.min(...xs), maxX = Math.max(...xs), minY = Math.min(...ys), maxY = Math.max(...ys);
  const pad = 110, w = Math.max(1, r.width - pad * 2), h = Math.max(1, r.height - pad * 2 - 40);
  const s = Math.min(w / Math.max(maxX - minX, 1), h / Math.max(maxY - minY, 1));
  S.view.s = Math.min(s, 2);
  S.view.ox = r.width / 2 - ((minX + maxX) / 2) * S.view.s;
  S.view.oy = r.height / 2 + ((minY + maxY) / 2) * S.view.s + 10;
  S.dirtyMap = true;
}
function niceStep(px) {
  const m = px / S.view.s, p = Math.pow(10, Math.floor(Math.log10(m)));
  for (const k of [1, 2, 5, 10]) if (k * p >= m) return k * p;
  return 10 * p;
}
const fmtDist = (m) => (Math.abs(m) >= 1000 ? (m / 1000).toFixed(m % 1000 === 0 ? 0 : 1) + " km" : Math.round(m) + " m");
const linkKey = (a, b) => Math.min(a, b) + "-" + Math.max(a, b);
const nodePos = (a) => S.snap.nodes.find((n) => n.addr === a);

function renderMap() {
  const r = svg.getBoundingClientRect();
  const step = niceStep(90);
  let out = "";
  for (let x = Math.floor(wx(0) / step) * step; x <= wx(r.width); x += step) {
    out += `<line class="grid-line" x1="${sx(x)}" x2="${sx(x)}" y1="0" y2="${r.height}"/><text class="grid-label" x="${sx(x) + 3}" y="${r.height - 8}">${fmtDist(x)}</text>`;
  }
  for (let y = Math.floor(wy(r.height) / step) * step; y <= wy(0); y += step) {
    out += `<line class="grid-line" x1="0" x2="${r.width}" y1="${sy(y)}" y2="${sy(y)}"/><text class="grid-label" x="4" y="${sy(y) - 3}">${fmtDist(y)}</text>`;
  }
  const sel = S.detail;
  if (sel && sel.type === "node") {
    const n = nodePos(sel.addr);
    if (n) out += `<circle class="range-ring" cx="${sx(n.x)}" cy="${sy(n.y)}" r="${S.snap.range_m * S.view.s}"/>`;
  }
  const dense = S.snap.nodes.length > 8;
  for (const l of S.snap.links) {
    const a = nodePos(l.a), b = nodePos(l.b);
    const cut = W.cuts.has(l.a + "-" + l.b);
    const selected = sel && sel.type === "link" && sel.a === l.a && sel.b === l.b;
    const nearSel = sel && sel.type === "node" && (sel.addr === l.a || sel.addr === l.b);
    // 台数が多いと線で埋まるので、平均では届かないリンクは選んだノードの分だけ描く
    if (dense && l.margin < 0 && !l.wired && !cut && !selected && !nearSel) continue;
    const cls = ["link"];
    if (cut) cls.push("cut");
    else if (l.margin < 0) cls.push(l.wired ? "far" : "weak");
    if (selected) cls.push("selected");
    const x1 = sx(a.x), y1 = sy(a.y), x2 = sx(b.x), y2 = sy(b.y);
    out += `<line class="${cls.join(" ")}" x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}"/>`;
    out += `<line class="link-hit" data-link="${l.a},${l.b}" x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}"><title>${l.a}–${l.b}  ${l.rssi} dBm</title></line>`;
    const mx = (x1 + x2) / 2, my = (y1 + y2) / 2;
    if (cut) out += `<text class="link-label cut" x="${mx}" y="${my - 6}" text-anchor="middle">切断</text>`;
    else if (selected || nearSel) out += `<text class="link-label" x="${mx}" y="${my - 6}" text-anchor="middle">${l.rssi} dBm</text>`;
    else if (l.wired && l.margin < 0) out += `<text class="link-label" x="${mx}" y="${my - 6}" text-anchor="middle">遠すぎて届かない</text>`;
  }
  out += '<g id="air"></g>';
  for (const n of S.snap.nodes) {
    const x = sx(n.x), y = sy(n.y);
    const cls = ["node"];
    if (!isAlive(n.addr)) cls.push("stopped");
    if (sel && sel.type === "node" && sel.addr === n.addr) cls.push("selected");
    if (S.pick === n.addr) cls.push("pick");
    const role = !isAlive(n.addr) ? "停止" : (n.role && n.role !== "CLIENT" ? ROLE_LABEL[n.role] : "");
    out += `<g class="${cls.join(" ")}" data-node="${n.addr}" transform="translate(${x},${y})">
      <path class="ant" d="M10 -17 L10 -27 M6 -27 L14 -27"/>
      <rect x="-17" y="-17" width="34" height="34" rx="4"/>
      <text class="num" x="0" y="0">${n.addr}</text>
      ${role ? `<text class="role" x="0" y="29">${role}</text>` : ""}
    </g>`;
  }
  svg.innerHTML = out;
  S.airShown = true;
}
function renderAir() {
  const active = activeTxs(S.T);
  const g = svg.querySelector("#air");
  if (!g) return;
  if (!active.length && !S.airShown) return;
  S.airShown = active.length > 0;
  document.querySelectorAll(".node.sending").forEach((n) => n.classList.remove("sending"));
  let waves = "", links = "", marks = "";
  for (const tx of active) {
    const from = nodePos(tx.node);
    if (!from) continue;
    const kind = KIND[tx.kind] || { label: tx.kind, color: "var(--op)" };
    const p = Math.min(1, Math.max(0, (S.T - tx.t) / Math.max(tx.air, 1e-6)));
    const x1 = sx(from.x), y1 = sy(from.y);
    if (S.T < tx.end) {
      const el = svg.querySelector(`.node[data-node="${tx.node}"]`);
      if (el) el.classList.add("sending");
      const radius = S.snap.range_m * S.view.s * (reduceMotion ? 1 : p);
      waves += `<circle class="wave" style="fill:${kind.color};stroke:${kind.color}" cx="${x1}" cy="${y1}" r="${radius}"/>`;
    }
    if (!tx.rx) continue;
    const showRssi = tx.rx.length <= 4;
    for (const r of tx.rx) {
      const to = nodePos(r.n);
      if (!to) continue;
      const x2 = sx(to.x), y2 = sy(to.y);
      const ok = r.why === "ok";
      if (S.T < tx.end) {
        links += `<line class="air-link" stroke="${kind.color}" stroke-opacity=".4" x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}"/>`;
        // 届かないパケットは手前で止める
        const q = ok ? p : Math.min(p, 0.8);
        const cx = x1 + (x2 - x1) * q, cy = y1 + (y2 - y1) * q;
        const w = kind.label.length * 12 + 10;
        marks += `<g class="chip" transform="translate(${cx},${cy})"><rect x="${-w / 2}" y="-9" width="${w}" height="18" rx="3" fill="${kind.color}"/><text>${kind.label}</text></g>`;
      } else {
        const why = WHY[r.why] || { label: r.why, cls: "ng" };
        const dx = x2 - x1, dy = y2 - y1, len = Math.hypot(dx, dy) || 1;
        if (ok) {
          links += `<line class="air-link" stroke="var(--safe)" stroke-opacity=".55" x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}"/>`;
          marks += `<rect class="ok-ring" x="${x2 - 22}" y="${y2 - 22}" width="44" height="44" rx="6"/>`;
          if (showRssi) marks += `<text class="outcome" fill="var(--safe)" x="${x2}" y="${y2 - 34}">${r.rssi} dBm</text>`;
        } else {
          const mx = x2 - (dx / len) * 34, my = y2 - (dy / len) * 34;
          const color = why.cls === "warn" ? "var(--notice)" : "var(--danger)";
          links += `<line class="air-link" stroke="${color}" stroke-opacity=".55" stroke-dasharray="6 5" x1="${x1}" y1="${y1}" x2="${mx}" y2="${my}"/>`;
          marks += `<text class="outcome" fill="${color}" x="${mx}" y="${my}">× ${why.label}</text>`;
        }
      }
    }
  }
  g.innerHTML = waves + links + marks;
}

// ── 地図の操作 ──────────────────────────────────────────────
function localPoint(ev) {
  const r = svg.getBoundingClientRect();
  return { x: ev.clientX - r.left, y: ev.clientY - r.top };
}
svg.addEventListener("pointerdown", (ev) => {
  const p = localPoint(ev);
  const nodeEl = ev.target.closest && ev.target.closest("[data-node]");
  const linkEl = ev.target.dataset && ev.target.dataset.link;
  if (nodeEl) {
    const addr = +nodeEl.dataset.node;
    if (S.tool === "select") {
      S.drag = { type: "node", addr, moved: false, sent: 0 };
      svg.setPointerCapture(ev.pointerId);
    } else onNodeClick(addr);
  } else if (linkEl) {
    const [a, b] = linkEl.split(",").map(Number);
    onLinkClick(a, b);
  } else if (S.tool === "add") {
    addNode(wx(p.x), wy(p.y));
  } else {
    S.drag = { type: "pan", x: p.x, y: p.y, ox: S.view.ox, oy: S.view.oy, moved: false };
    svg.setPointerCapture(ev.pointerId);
  }
});
svg.addEventListener("pointermove", (ev) => {
  const d = S.drag;
  if (!d) return;
  const p = localPoint(ev);
  if (d.type === "pan") {
    S.view.ox = d.ox + p.x - d.x; S.view.oy = d.oy + p.y - d.y;
    d.moved = d.moved || Math.abs(p.x - d.x) + Math.abs(p.y - d.y) > 3;
    S.dirtyMap = true;
  } else {
    const n = nodePos(d.addr);
    n.x = wx(p.x); n.y = wy(p.y);
    d.moved = true;
    S.dirtyMap = true;
    const now = performance.now();
    if (now - d.sent > 80) {
      d.sent = now;
      action({ op: "move", addr: d.addr, x: n.x, y: n.y });
    }
  }
});
function endDrag() {
  const d = S.drag;
  S.drag = null;
  if (!d) return;
  if (d.type === "node") {
    if (d.moved) { const n = nodePos(d.addr); action({ op: "move", addr: d.addr, x: n.x, y: n.y }); }
    else onNodeClick(d.addr);
  } else if (!d.moved && S.detail) { select(null); }
}
svg.addEventListener("pointerup", endDrag);
svg.addEventListener("pointercancel", endDrag);
svg.addEventListener("wheel", (ev) => {
  ev.preventDefault();
  const p = localPoint(ev), f = Math.exp(-ev.deltaY * 0.0012);
  const x = wx(p.x), y = wy(p.y);
  S.view.s *= f;
  S.view.ox = p.x - x * S.view.s; S.view.oy = p.y + y * S.view.s;
  S.dirtyMap = true;
}, { passive: false });

function atHeadForAction() { if (S.head - S.T > lookahead() * 2) S.T = S.head; }
function onNodeClick(addr) {
  switch (S.tool) {
    case "select": select({ type: "node", addr }); break;
    case "power": atHeadForAction(); action({ op: isAlive(addr) ? "stop" : "start", addr }); break;
    case "remove": removeNode(addr); break;
    case "send":
      if (S.pick === null) { S.pick = addr; }
      else if (S.pick !== addr) { sendMessage(S.pick, addr); S.pick = null; }
      else S.pick = null;
      S.dirtyMap = true; renderPrompt();
      break;
    case "wire":
      if (S.pick === null) { S.pick = addr; }
      else if (S.pick !== addr) { action({ op: "wire", a: S.pick, b: addr }); S.pick = null; }
      else S.pick = null;
      S.dirtyMap = true; renderPrompt();
      break;
  }
}
function onLinkClick(a, b) {
  if (S.tool === "cut") {
    atHeadForAction();
    action({ op: W.cuts.has(a + "-" + b) ? "restore" : "cut", a, b });
  } else if (S.tool === "select") select({ type: "link", a, b });
}
function sendMessage(src, dest) {
  atHeadForAction();
  S.lastFlow = [src, dest];
  action({ op: "send", src, dest }).then(renderPrompt);
}
function currentConfig() { return JSON.parse(JSON.stringify(S.snap.config)); }
function addNode(x, y) {
  const cfg = currentConfig();
  const next = Math.max(...Object.keys(cfg.positions).map(Number)) + 1;
  cfg.positions[next] = [x, y];
  newSession(cfg, true).catch(fail);
}
function removeNode(addr) {
  const cfg = currentConfig();
  if (Object.keys(cfg.positions).length <= 2) { fail(new Error("ノードは 2 台以上必要です")); return; }
  delete cfg.positions[addr];
  delete cfg.roles[addr];
  if (cfg.links) cfg.links = cfg.links.filter((l) => !l.includes(addr));
  cfg.flows = cfg.flows.filter((f) => !f.includes(addr));
  newSession(cfg, true).catch(fail);
}
function select(sel) {
  S.detail = sel; S.nodeInfo = null; S.dirtyMap = true;
  if (sel && sel.type === "event") S.curSeq = sel.seq;
  renderDetail();
  if (sel && sel.type === "node") loadNode(sel.addr);
}
function setTool(tool) {
  S.tool = tool; S.pick = null; S.dirtyMap = true;
  document.querySelectorAll("[data-tool]").forEach((b) => b.setAttribute("aria-pressed", b.dataset.tool === tool));
  renderPrompt();
}
function renderPrompt() {
  const el = $("prompt");
  let html = "";
  if (S.error) html = `<span class="text error">${esc(S.error)}</span>`;
  else {
    let text = PROMPTS[S.tool];
    if (S.tool === "send" && S.pick !== null) text = `ノード ${S.pick} から送ります。宛先のノードを押してください。`;
    if (S.tool === "wire" && S.pick !== null) text = `ノード ${S.pick} とつなぐ相手を押してください。`;
    html = `<span class="text">${text}</span>`;
    if (S.tool === "send" && S.pick !== null) html += `<button type="button" id="p-broadcast">全員へ送る</button>`;
    if (S.tool === "send" && S.pick === null && S.lastFlow) {
      const [a, b] = S.lastFlow;
      html += `<button type="button" id="p-again">もう一度 ${a} から ${b === BROADCAST ? "全員" : b} へ</button>`;
    }
    if (S.tool === "wire" && S.snap && S.snap.wired) html += `<button type="button" id="p-unwire">配線をやめて距離で決める</button>`;
  }
  el.innerHTML = html;
  const on = (id, fn) => { const b = $(id); if (b) b.onclick = fn; };
  on("p-broadcast", () => { const src = S.pick; S.pick = null; S.dirtyMap = true; sendMessage(src, BROADCAST); });
  on("p-again", () => sendMessage(...S.lastFlow));
  on("p-unwire", () => action({ op: "unwire" }).then(renderPrompt));
}

// ── 一覧 ────────────────────────────────────────────────────
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const dest = (d) => (d === BROADCAST ? "全員" : d);
const fmtT = (t) => t.toFixed(2);
function fmtSec(s) {
  if (s === null || s === undefined) return "";
  if (s < 1) return Math.round(s * 1000) + " ms";
  if (s < 120) return s.toFixed(1) + " 秒";
  if (s < 7200) return (s / 60).toFixed(1) + " 分";
  return (s / 3600).toFixed(1) + " 時間";
}
function describe(e) {
  switch (e.k) {
    case "send": return `メッセージを渡した（宛先 ${dest(e.dest)}）`;
    case "tx": {
      const k = KIND[e.kind] || { label: e.kind };
      return `<b>${k.label}</b> 電波を出した（${e.pkt.type || "?"}${e.pkt.dest !== undefined ? "、宛先 " + dest(e.pkt.dest) : ""}）`;
    }
    case "txe": {
      if (!e.rx.length) return "送信終了（届く相手なし）";
      return e.rx.map((r) => {
        const w = WHY[r.why] || { label: r.why, cls: "ng" };
        return `<span class="${w.cls}">${r.n}: ${r.why === "ok" ? r.rssi + " dBm" : w.label}</span>`;
      }).join("　");
    }
    case "deliver": return `<span class="ok">届いた</span>（${e.src} から${e.hops !== null && e.hops !== undefined ? "、" + e.hops + " ホップ" : ""}）`;
    case "router": {
      const r = ROUTER_EVENT[e.event] || { text: e.event, cls: "" };
      return `<span class="${r.cls === "ng" ? "ng" : r.cls === "warn" ? "warn" : r.cls === "ok" ? "ok" : ""}">${r.text}</span>`;
    }
    case "decision": return (DECISION[e.stat] || e.stat) + (e.n > 1 ? `（${e.n} 件）` : "");
    case "resend": return `<span class="warn">送信箱から送り直した</span>`;
    case "node": return e.state === "stop" ? `<span class="ng">停止した</span>` : "再起動した";
    case "link": return e.state === "cut" ? `<span class="ng">リンク ${e.a}–${e.b} を切った</span>` : `リンク ${e.a}–${e.b} を戻した`;
    default: return esc(e.k);
  }
}
function who(e) {
  if (e.k === "send") return e.src;
  if (e.k === "link") return "";
  return e.node ?? "";
}
let lastEventsKey = "";
function renderLists() {
  // イベント
  const list = $("events");
  const atEnd = list.scrollTop + list.clientHeight >= list.scrollHeight - 12;
  const rows = [];
  for (let i = S.ptr - 1; i >= 0 && rows.length < 150; i--) {
    const e = S.events[i];
    if (eventVisible(e)) rows.push(e);
  }
  rows.reverse();
  const key = rows.length + ":" + (rows.length ? rows[rows.length - 1].seq : "") + ":" + S.curSeq;
  if (key !== lastEventsKey) {
    lastEventsKey = key;
    const prev = list.scrollTop;
    list.innerHTML = rows.map((e) => `<li data-seq="${e.seq}" class="${e.seq === S.curSeq ? "current" : ""}"><span class="time">${fmtT(e.t)}</span><span class="who">${who(e)}</span><span>${describe(e)}</span></li>`).join("");
    if (S.curSeq !== null) { const cur = list.querySelector(".current"); if (cur) cur.scrollIntoView({ block: "nearest" }); }
    else list.scrollTop = atEnd ? list.scrollHeight : prev;
  }
  // 数字
  const uni = W.sent, ratio = uni ? (W.delivered / uni * 100).toFixed(1) + "%" : "なし";
  const lat = [...W.latencies].sort((a, b) => a - b);
  const median = lat.length ? fmtSec(lat[Math.min(lat.length - 1, Math.floor(lat.length * 0.5))]) : "なし";
  const fails = (W.rx.collision || 0);
  $("stats").innerHTML = `<span class="item">到達率 <span class="big">${ratio}</span> ${W.delivered}/${uni} 件</span>
    <span class="item">遅延の中央値 <b>${median}</b></span>
    <span class="item">送信 <b>${W.txCount}</b> 回</span>
    <span class="item">衝突 <b>${fails}</b> 回</span>
    <span class="item">電波の占有 <b>${fmtSec(W.airTotal)}</b></span>`;
  // メッセージ
  const msgs = [...W.msgs.values()].slice(-100).reverse();
  $("messages-empty").hidden = W.msgs.size > 0;
  $("messages").innerHTML = msgs.map((m) => {
    const st = msgStatus(m);
    const lat = m.dest !== BROADCAST && m.receivers.has(m.dest) ? fmtSec(m.receivers.get(m.dest) - m.t) : "";
    const cur = S.detail && S.detail.type === "msg" && S.detail.key === m.key;
    return `<tr data-msg="${m.key}" class="${cur ? "current" : ""}"><td>${fmtT(m.t)}</td><td>${m.src}</td><td>${dest(m.dest)}</td><td class="${st.cls}">${st.text}</td><td class="num">${lat}</td><td class="num">${m.tx}</td><td class="num">${fmtSec(m.air)}</td><td class="num">${m.resends || ""}</td></tr>`;
  }).join("");
  if (S.detail && (S.detail.type === "msg" || S.detail.type === "event")) renderDetail();
}
function msgStatus(m) {
  if (m.dest === BROADCAST) return { text: `${m.receivers.size} 台に届いた`, cls: m.receivers.size ? "tag-ok" : "" };
  if (m.receivers.has(m.dest)) return { text: m.dup ? `届いた（重複 ${m.dup}）` : "届いた", cls: "tag-ok" };
  if (m.failed) return S.snap.store_forward === "on" ? { text: "送信箱で待機", cls: "tag-warn" } : { text: "あきらめた", cls: "tag-ng" };
  if (m.resends) return { text: "送り直し中", cls: "tag-warn" };
  return { text: "未着", cls: "" };
}

// ── 詳細 ────────────────────────────────────────────────────
function row(th, td) { return `<tr><th>${th}</th><td>${td}</td></tr>`; }
function renderDetail() {
  const c = $("detail-controls"), b = $("detail-body");
  const d = S.detail;
  if (!d) {
    c.innerHTML = "";
    b.innerHTML = `<p class="lead">何も選んでいません</p><p>イベントを押すとパケットの中身と受信の判定が、ノードを押すと経路表と送信箱が、メッセージを押すとそのメッセージのために出た電波の一覧が出ます。</p>`;
    return;
  }
  if (d.type === "event") renderEventDetail(d, c, b);
  else if (d.type === "msg") renderMsgDetail(d, c, b);
  else if (d.type === "link") renderLinkDetail(d, c, b);
  else if (d.type === "node") renderNodeDetail(d, c, b);
}
function renderEventDetail(d, c, b) {
  const e = S.events[d.seq];
  c.innerHTML = "";
  if (!e) { b.innerHTML = ""; return; }
  if (e.k !== "tx" && e.k !== "txe") {
    b.innerHTML = `<p class="lead">時刻 ${fmtT(e.t)} 秒</p><p>${who(e) !== "" ? "ノード " + who(e) + ": " : ""}${describe(e)}</p>`;
    return;
  }
  const tx = S.txById.get(e.id);
  if (!tx) { b.innerHTML = ""; return; }
  const p = tx.pkt, kind = KIND[tx.kind] || { label: tx.kind };
  const radio = S.snap.config.radio;
  let html = `<p class="lead">ノード ${tx.node} の${kind.label}（${p.type || "不明"}）</p>`;
  html += `<h3>受信の判定</h3>`;
  if (!tx.rx) html += `<p>送信が終わった時点で判定します。</p>`;
  else if (!tx.rx.length) html += `<p>電波が届く相手がいませんでした。</p>`;
  else {
    html += "<table><tr><th>ノード</th><th>結果</th><th>RSSI</th></tr>";
    for (const r of tx.rx) {
      const w = WHY[r.why] || { label: r.why, cls: "ng", text: r.why };
      html += `<tr><td>${r.n}</td><td class="tag-${w.cls === "warn" ? "warn" : w.cls === "ok" ? "ok" : "ng"}" title="${w.text}">${w.text}</td><td>${r.rssi === null ? "" : r.rssi + " dBm"}</td></tr>`;
    }
    html += "</table>";
  }
  if (tx.overlap && tx.overlap.length) {
    html += "<p>時間が重なった送信: " + tx.overlap.map((id) => {
      const o = S.txById.get(id);
      return o ? `<button class="linklike" data-tx="${id}">ノード ${o.node} の${(KIND[o.kind] || { label: o.kind }).label}</button>` : "";
    }).join("、") + "</p>";
  }
  html += `<h3>無線</h3><table>
    ${row("電波を出した時間", `${(tx.air * 1000).toFixed(1)} ms（${fmtT(tx.t)}〜${fmtT(tx.end)} 秒）`)}
    ${row("E220 との UART 転送", `送信前・受信後に各 ${(tx.uart * 1000).toFixed(1)} ms`)}
    ${row("変調", `SF${radio.sf}、125 kHz、出力 ${radio.tx_power_dbm} dBm`)}
  </table>`;
  html += `<h3>パケットのヘッダ</h3><table>`;
  if (p.format === "v2") {
    html += row("形式", "v2") + row("種類", p.type) + row("送信元 / 宛先", `${p.src} / ${dest(p.dest)}`) +
      row("msg_id", "0x" + p.msg_id.toString(16).padStart(8, "0")) +
      row("中継の残り", `${p.hop_limit}（最初 ${p.hop_start}、これまで ${p.hops_taken} 回）`) +
      row("フラグ", p.flags.length ? p.flags.join(" ") : "なし") + row("何回目の送信", p.attempt + 1) +
      row("経路 path", p.path.length ? p.path.map((h) => h.addr + (h.q === null ? "" : `（余裕 ${h.q} dB）`)).join(" → ") : "なし") +
      row("大きさ", `ヘッダ ${p.header_len} B + 本文 ${p.body_len} B = ${p.len} B`);
  } else if (p.format === "v1") {
    html += row("形式", "v1") + row("種類", p.type) + row("送信元 / 宛先", `${p.src} / ${dest(p.dest)}`) +
      row("msg_id", p.msg_id) + row("TTL", p.ttl) + row("大きさ", `ヘッダ ${p.header_len} B + 本文 ${p.body_len} B = ${p.len} B`);
  } else html += row("形式", "読み取れません") + row("大きさ", p.len + " B");
  html += "</table><h3>バイト列（色付きがヘッダ）</h3>";
  const hlen = (p.header_len || 0) * 2;
  html += `<div class="hex"><span class="h">${spaced(p.raw.slice(0, hlen))}</span> ${spaced(p.raw.slice(hlen))}</div>`;
  b.innerHTML = html;
}
const spaced = (hex) => hex.replace(/(..)/g, "$1 ").trim();
function renderMsgDetail(d, c, b) {
  c.innerHTML = "";
  const m = W.msgs.get(d.key);
  if (!m) { b.innerHTML = `<p class="lead">この時刻より後に送ったメッセージです</p>`; return; }
  const st = msgStatus(m);
  let html = `<p class="lead">${m.src} から ${dest(m.dest)} へ（${fmtT(m.t)} 秒）</p><p class="${st.cls}">${st.text}</p>`;
  html += `<h3>このメッセージのために出た電波（${m.tx} 回）</h3><table><tr><th>時刻</th><th>ノード</th><th>種類</th><th>結果</th></tr>`;
  for (const id of m.txs) {
    const tx = S.txById.get(id);
    if (!tx) continue;
    const res = tx.rx ? tx.rx.map((r) => `${r.n}: ${(WHY[r.why] || { label: r.why }).label}`).join("、") : "";
    html += `<tr><td><button class="linklike" data-tx="${id}">${fmtT(tx.t)}</button></td><td>${tx.node}</td><td>${(KIND[tx.kind] || { label: tx.kind }).label}</td><td>${res}</td></tr>`;
  }
  b.innerHTML = html + "</table>";
}
function renderLinkDetail(d, c, b) {
  const l = S.snap.links.find((x) => x.a === d.a && x.b === d.b);
  if (!l) { c.innerHTML = ""; b.innerHTML = "<p>このリンクは今はありません。</p>"; return; }
  const cut = W.cuts.has(d.a + "-" + d.b);
  const a = nodePos(d.a), e = nodePos(d.b);
  c.innerHTML = `<p class="lead">リンク ${d.a}–${d.b}</p><div class="controls-row"><button id="d-cut" type="button">${cut ? "リンクを戻す" : "リンクを切る"}</button>
    <label>切る長さ <input id="d-dur" type="number" min="1" placeholder="戻すまで"> 秒</label></div>`;
  $("d-cut").onclick = () => {
    atHeadForAction();
    const dur = parseFloat($("d-dur").value);
    action({ op: cut ? "restore" : "cut", a: d.a, b: d.b, ...(isFinite(dur) && !cut ? { duration: dur } : {}) }).then(() => renderDetail());
  };
  b.innerHTML = `<table>
    ${row("距離", fmtDist(Math.hypot(a.x - e.x, a.y - e.y)))}
    ${row("平均 RSSI", l.rssi + " dBm")}
    ${row("受信感度との差", (l.margin >= 0 ? "+" : "") + l.margin + " dB")}
    ${row("状態", cut ? '<span class="tag-ng">切断中</span>' : l.margin >= 0 ? "届く" : '<span class="tag-warn">平均では届かない（ばらつきで届くことがある）</span>')}
  </table>`;
}
async function loadNode(addr) {
  try {
    const info = await call(`/api/node?addr=${addr}`);
    if (S.detail && S.detail.type === "node" && S.detail.addr === addr) {
      S.nodeInfo = info;
      renderNodeBody(info);
    }
  } catch (e) { fail(e); }
}
function renderNodeDetail(d, c, b) {
  const n = nodePos(d.addr);
  if (!n) { c.innerHTML = ""; b.innerHTML = ""; return; }
  const alive = isAlive(d.addr);
  let roleSel = "";
  if (n.role) roleSel = `<label>役割 <select id="d-role">${["CLIENT", "ROUTER", "CLIENT_MUTE"].map((r) => `<option value="${r}" ${r === n.role ? "selected" : ""}>${ROLE_LABEL[r]}</option>`).join("")}</select></label>`;
  const cutAny = S.snap.nodes.some((o) => o.addr !== d.addr && W.cuts.has(linkKey(o.addr, d.addr)));
  c.innerHTML = `<p class="lead">ノード ${d.addr}</p><div class="controls-row">
    <button id="d-power" type="button">${alive ? "止める" : "再起動する"}</button>
    <button id="d-iso" type="button">${cutAny ? "孤立を解く" : "孤立させる"}</button>
    ${cutAny ? "" : `<label>長さ <input id="d-iso-dur" type="number" min="1" placeholder="解くまで"> 秒</label>`}
    ${roleSel}</div>`;
  $("d-power").onclick = () => { atHeadForAction(); action({ op: alive ? "stop" : "start", addr: d.addr }).then(() => renderDetail()); };
  $("d-iso").onclick = () => {
    atHeadForAction();
    const durEl = $("d-iso-dur"), dur = durEl ? parseFloat(durEl.value) : NaN;
    action({ op: cutAny ? "rejoin" : "isolate", addr: d.addr, ...(isFinite(dur) ? { duration: dur } : {}) }).then(() => renderDetail());
  };
  const rs = $("d-role");
  if (rs) rs.onchange = () => action({ op: "role", addr: d.addr, role: rs.value });
  if (S.nodeInfo) renderNodeBody(S.nodeInfo); else b.innerHTML = "";
}
function renderNodeBody(i) {
  let html = `<p>最新の時刻（${fmtT(i.t)} 秒）の状態です。</p><table>
    ${row("ルーティング", i.router)}
    ${row("電波の占有", fmtSec(i.airtime_total) + (i.budget_used !== undefined ? `（直近 1 時間 ${i.budget_used.toFixed(1)} 秒 / 仮の予算 ${i.budget} 秒）` : ""))}
    ${row("送信待ち", i.queue + " 件")}
    ${row("再起動", i.restarts + " 回")}
    ${row("電波が届く相手", i.reach.join("、") || "なし")}
  </table>`;
  if (i.routes) {
    html += `<h3>経路（学んだリンクから今計算したもの）</h3><table><tr><th>宛先</th><th>経路</th></tr>`;
    html += i.routes.map((r) => `<tr><td>${r.dest}</td><td>${r.path === null ? "知らない（フラッディング）" : [i.addr, ...r.path, r.dest].join(" → ")}</td></tr>`).join("");
    html += "</table>";
  }
  if (i.outbox) {
    html += `<h3>送信箱</h3>`;
    html += i.outbox.length ? "<table><tr><th>宛先</th><th>状態</th><th>送り直し</th><th>次の送り直し</th></tr>" +
      i.outbox.map((o) => `<tr><td>${dest(o.dest)}</td><td>${outboxState(o.state)}</td><td>${o.retries}</td><td>${o.next_try_in === null || o.state !== "waiting" ? "" : fmtSec(Math.max(0, o.next_try_in)) + " 後"}</td></tr>`).join("") + "</table>" : "<p>空です。</p>";
  }
  if (i.neighbors) {
    html += `<h3>聞こえた隣のノード</h3>`;
    html += i.neighbors.length ? "<table><tr><th>ノード</th><th>RSSI</th><th>最後に聞いた</th></tr>" +
      i.neighbors.map((n) => `<tr><td>${n.addr}</td><td>${n.rssi ?? ""} dBm</td><td>${fmtSec(n.age)}前</td></tr>`).join("") + "</table>" : "<p>まだありません。</p>";
  }
  if (i.link_table && i.link_table.length) {
    html += `<h3>リンク品質の表</h3><table><tr><th>リンク</th><th>余裕</th><th>更新</th></tr>` +
      i.link_table.map((l) => `<tr><td>${l.a}–${l.b}</td><td>${l.failed ? '<span class="tag-ng">失敗</span>' : l.q + " dB"}</td><td>${fmtSec(l.age)}前</td></tr>`).join("") + "</table>";
  }
  if (i.stats && Object.keys(i.stats).length) {
    html += `<h3>ルーターの集計</h3><table>` + Object.entries(i.stats).map(([k, v]) => row(k, v)).join("") + "</table>";
  }
  $("detail-body").innerHTML = html;
}
function outboxState(s) {
  return { queued: "待ち", sent: "送信済み", relayed: "中継を確認", delivered: `<span class="tag-ok">届いた</span>`, waiting: `<span class="tag-warn">送り直し待ち</span>`, failed: `<span class="tag-ng">失敗</span>` }[s] || s;
}

// ── 時計と上の帯 ────────────────────────────────────────────
function renderClock() {
  $("clock").textContent = fmtClock(S.T);
  const review = S.head - S.T > lookahead() * 1.5 + 0.5;
  $("to-head").hidden = !review;
  let note = "";
  if (review) note = `過去を表示中（最新 ${fmtClock(S.head)}）`;
  else if (S.playing && S.rate < S.speed - 1e-6) note = `電波の間は ×${S.rate.toFixed(2)} に減速`;
  if ($("clock-note").textContent !== note) $("clock-note").textContent = note;
  const tl = $("timeline");
  if (document.activeElement !== tl || S.playing) {
    tl.max = Math.max(S.head, 0.01);
    tl.value = S.T;
  } else tl.max = Math.max(S.head, 0.01);
}
function fmtClock(t) {
  if (t < 600) return t.toFixed(2) + " 秒";
  const m = Math.floor(t / 60), h = Math.floor(m / 60);
  return (h ? h + " 時間 " : "") + (m % 60) + " 分 " + (t % 60).toFixed(0) + " 秒";
}
function syncHeader() {
  const cfg = S.snap.config;
  $("preset").value = cfg.preset; $("method").value = cfg.method; $("seed").value = cfg.seed;
  const f = $("settings");
  for (const k of Object.keys(cfg.radio)) if (f.elements[k]) f.elements[k].value = cfg.radio[k];
  f.elements.hop_limit.value = cfg.hop_limit;
  f.elements.retry_base.value = cfg.retry_base;
  renderPrompt();
}
function wire() {
  document.querySelectorAll("[data-icon]").forEach((b) => { b.innerHTML = icon(b.dataset.icon) + b.innerHTML; });
  document.querySelectorAll("[data-tool]").forEach((b) => { b.onclick = () => setTool(b.dataset.tool); });
  $("fit").onclick = fitView;
  $("play").onclick = () => setPlaying(!S.playing);
  $("next").onclick = () => stepForward().catch(fail);
  $("back").onclick = stepBack;
  $("speed").onchange = (e) => { S.speed = +e.target.value; };
  $("skip").onchange = (e) => { S.skip = e.target.checked; };
  $("to-head").onclick = () => { S.curSeq = null; S.T = S.head; S.dirtyLists = true; };
  $("timeline").oninput = (e) => { setPlaying(false); S.curSeq = null; S.T = Math.min(+e.target.value, S.head); S.dirtyLists = true; };
  $("restart").onclick = () => { const cfg = currentConfig(); cfg.flows = cfg.flows; newSession(cfg, true).catch(fail); };
  $("preset").onchange = (e) => { setPlaying(false); newSession({ preset: e.target.value, method: $("method").value, seed: +$("seed").value }).catch(fail); };
  $("seed").onchange = (e) => {
    const cfg = { preset: S.snap.config.preset, method: S.snap.config.method, seed: +e.target.value, radio: S.snap.config.radio };
    newSession(cfg).catch(fail);
  };
  $("method").onchange = (e) => {
    const cfg = currentConfig();
    if (cfg.method === "M0") delete cfg.hop_limit;      // M0 の 0 を次の方式へ持ち越さない
    cfg.method = e.target.value;
    cfg.roles = {};
    newSession(cfg, true).catch(fail);
  };
  $("settings").onsubmit = (ev) => {
    ev.preventDefault();
    const f = ev.target, cfg = currentConfig();
    for (const k of Object.keys(cfg.radio)) if (f.elements[k]) cfg.radio[k] = +f.elements[k].value;
    cfg.hop_limit = +f.elements.hop_limit.value;
    cfg.retry_base = +f.elements.retry_base.value;
    newSession(cfg, true).then(() => { f.closest("details").open = false; }).catch(fail);
  };
  $("traffic-on").onchange = (e) => action({ op: "traffic", on: e.target.checked, interval: +$("traffic-interval").value });
  $("traffic-interval").onchange = (e) => { if ($("traffic-on").checked) action({ op: "traffic", on: true, interval: +e.target.value }); };
  $("show-announce").onchange = (e) => { S.showAnnounce = e.target.checked; lastEventsKey = ""; S.dirtyLists = true; };
  $("show-decision").onchange = (e) => { S.showDecision = e.target.checked; lastEventsKey = ""; S.dirtyLists = true; };
  $("events").onclick = (ev) => {
    const li = ev.target.closest("li");
    if (!li) return;
    const e = S.events[+li.dataset.seq];
    setPlaying(false);
    S.curSeq = e.seq; S.T = Math.min(e.t, S.head); S.tween = null; lastEventsKey = "";
    select({ type: "event", seq: e.seq });
    S.dirtyLists = true;
  };
  $("messages").onclick = (ev) => {
    const tr = ev.target.closest("tr");
    if (tr) { select({ type: "msg", key: tr.dataset.msg }); S.dirtyLists = true; }
  };
  $("detail-body").addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-tx]");
    if (!btn) return;
    const tx = S.txById.get(+btn.dataset.tx);
    if (!tx) return;
    setPlaying(false);
    S.T = tx.t + Math.min(tx.air * 0.5, 0.05); S.curSeq = tx.seq; S.tween = null; lastEventsKey = "";
    select({ type: "event", seq: tx.seq });
    S.dirtyLists = true;
  });
  $("save").onclick = () => {
    const blob = new Blob([JSON.stringify({ config: S.snap.config }, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `lora-mesh-${S.snap.config.preset}-${S.snap.config.method}.json`;
    a.click();
    URL.revokeObjectURL(a.href);
  };
  $("load").onchange = async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    try {
      const data = JSON.parse(await file.text());
      await newSession(data.config);
    } catch (err) { fail(new Error("構成のファイルを読めませんでした: " + err.message)); }
    e.target.value = "";
  };
  document.addEventListener("keydown", (ev) => {
    if (ev.target.matches("input, select, textarea")) return;
    if (ev.code === "Space") { ev.preventDefault(); setPlaying(!S.playing); }
    else if (ev.key === "ArrowRight") { ev.preventDefault(); stepForward().catch(fail); }
    else if (ev.key === "ArrowLeft") { ev.preventDefault(); stepBack(); }
    else if ("1234567".includes(ev.key)) setTool(["select", "send", "power", "cut", "add", "wire", "remove"][+ev.key - 1]);
    else if (ev.key === "Escape") { S.pick = null; S.dirtyMap = true; renderPrompt(); }
  });
  new ResizeObserver(() => { S.dirtyMap = true; }).observe($("map-wrap"));
}
const icon = (name) => `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">${ICONS[name]}</svg>`;

async function main() {
  wire();
  const meta = await call("/api/meta");
  $("preset").innerHTML = meta.presets.map((p) => `<option value="${p.name}" title="${esc(p.description)}">${esc(p.description)}</option>`).join("");
  $("method").innerHTML = meta.methods.map((m) => `<option value="${m.name}">${esc(m.label)}</option>`).join("");
  setTool("select");
  setPlaying(false);
  await newSession({ preset: "diamond4", method: "M3", seed: 1 });
  renderDetail();
  requestAnimationFrame(frame);
}
main().catch(fail);
