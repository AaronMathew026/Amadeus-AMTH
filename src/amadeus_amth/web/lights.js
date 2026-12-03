/* The "lights": AMADEUS's pixel face for the chat sidebar. Hand-drawn sprites on a
   35x24 LED grid, one animation per emotion, over a dot-matrix panel with falling
   data rain and the "A" crest from icon.svg. Most faces tear with a small glitch
   now and then; the confident ones also surge: the eyes charge white, the star
   clips flare into the icon's four-point sparkle and the rain speeds up.
   Lights.set(name) swaps the emotion being animated. */
(() => {
const W = 35, H = 24, S = 8;
const TICK_MS = 60;          // rain, glitches and surges
const FRAME_TICKS = 8;       // sprite frames swap every 480 ms
const CYCLE = 120;           // one surge cycle, 7.2 s

// The app's palette (app.css): --accent, --amber, --danger and deeper violets.
const COLORS = {
  k: "#d8b4fe", u: "#a855f7", d: "#6d28d9", w: "#ffffff", s: "#e9d5ff",
  a: "#5b21b6", A: "#c084fc", r: "#ff4f7b", b: "#f0abfc", c: "#8fd0ff",
  o: "#f5d0fe", v: "#ff6b7a", R: "#7f1d2d",
};
const RAIN = ["#c4b5fd", "#8b5cf6", "#5b21b6", "#3b1773", "#22113f"];
const DOT = "#150f24";
const GLOW = "rgba(168,85,247,.28)";
const SCAN = ["rgba(216,180,254,.14)", "rgba(216,180,254,.05)"];
const FRINGE = ["rgba(255,107,122,.55)", "rgba(168,85,247,.6)"];

const mirror = rows => rows.map(r => [...r].reverse().join(""));

// eye sprites sit in a 4-wide slot with their bottom row on y=13: a violet "u"
// iris with a white "w" glint under a lavender "k" lash
const EYES = {
  up:      [".kk.", "k..k"],
  down:    ["k..k", ".kk."],
  line:    ["kkkk"],
  dot:     ["kkkk", "uwuu", ".dd."],
  half:    ["kkkk", "uwuu"],
  side:    ["kkkk", "..wu", "..du"],
  charged: ["kkkk", "wwwu", ".ww."],
  gt:      ["k.", ".k", "k."],
  angry:   ["kk..", ".kkk", "uwuu"],
  cry:     ["kkkk", "wuuu", "uuuu", "uwuu"],
  ring:    [".kk.", "kwuk", "kuuk", ".kk."],
  x:       ["k.k", ".k.", "k.k"],
  spark:   ["kkkk", "wwuu", "uwuu", "uuuu"],
  heart:   ["rr.rr", "rrrrr", ".rrr.", "..r.."],
};
const MOUTHS = {
  grin:  ["kkkkk", "krrrk", ".kkk."],
  beam:  ["kkkkk", "kwwwk", ".kkk."],
  smile: ["k...k", ".kkk."],
  w:     ["k.k.k", ".kkk."],
  pout:  [".k.", "k.k"],
  flat:  ["kkkkk"],
  frown: [".kkk.", "k...k"],
  wail:  ["kkkkk", "k...k", ".kkk."],
  grit:  ["kkkkk", "k.k.k"],
  o:     [".k.", "k.k", ".k."],
  wavy:  ["k.k.k", ".k.k."],
  smirk: ["...kk", "kkk.."],
  side:  ["..kkk"],
};
// left brow over rows 7-9; the right one is its mirror image
const BROWS = {
  set:  ["....", "kk..", "..kk"],
  flat: ["....", "kkkk", "...."],
  up:   [".kk.", "k..k", "...."],
  sad:  ["....", "..kk", "kk.."],
};
const EXTRAS = {
  spark: [".#.", "###", ".#."],
  heart: ["#.#", "###", ".#."],
  tear:  ["c", "c"],
  drop:  [".c.", "ccc", ".c."],
  vein:  ["##.##", "#...#", ".....", "#...#", "##.##"],
  bang:  ["#", "#", "#", ".", "#"],
  q:     ["##.", "..#", ".#.", "...", ".#."],
  z:     ["####", "..#.", ".#..", "####"],
  dots1: ["#"],
  dots2: ["#.#"],
  dots3: ["#.#.#"],
};
const STAR = [".s.", "sws", ".s."];
const FLARE = ["..s..", "..s..", "sswss", "..s..", "..s.."];
const CREST = ["..#..", ".#.#.", ".###.", "#...#"];

// fx: "surge" glitches and powers up every cycle, "glitch" tears once a cycle,
// "alert" tears more often under a red crest, "power" stays charged, "scan"
// sweeps a scanline, "calm" holds still
const F = (e, m, p, x = [], b = 1) => ({ e, m, p, x, b });
const E = (name, jp, text, br, fx, rain, frames, blink = false) => ({ name, jp, text, br, fx, rain, frames, blink });
const think = n => [["dots" + n, 28, 4, "A"]];
const EMOTIONS = [
  // the agent's own faces
  E("Confident",   "自信",     "(￣ー￣)",    "set",  "surge", 1, [
    F("dot","smirk",0,[],0),                                F("dot","smirk",1,[],0) ], true),
  E("Focused",     "集中",     "(•̀ᴗ•́)",      "set",  "scan", .6, [
    F("half","flat",0,[],0) ]),
  E("Thinking",    "考え中",   "(・・ )?",    ["up","flat"], "calm", .6, [
    F(["side","side"],"side",0,think(1),0),                 F(["side","side"],"side",0,think(2),0),
    F(["side","side"],"side",0,think(3),0),                 F(["side","side"],"side",1,think(3),0) ]),
  E("Powered Up",  "全開",     "ᕦ(ò_óˇ)ᕤ",   "set",  "power", 2.2, [
    F("charged","beam",0,[],0),                             F("charged","beam",1,[["spark",30,2,"o"]],0) ]),
  E("Alert",       "警告",     "(⊙_⊙)!",     "up",   "alert", 1.6, [
    F("ring","flat",0,[["bang",31,2,"v"]],0),               F("ring","flat",0,[],0) ]),
  // the original expressions, restyled
  E("Happy",       "嬉しい",   "＼(＾▽＾)／", "up",   "glitch", 1, [
    F("up","grin",0,[["spark",1,4,"o"]]),                   F("up","grin",1,[["spark",31,5,"o"]]) ]),
  E("Overjoyed",   "大喜び",   "＼(≧▽≦)／", "up",   "glitch", 1.4, [
    F("gt","grin",-1,[["spark",1,3,"o"],["spark",31,6,"o"]]), F("gt","grin",0,[["spark",2,7,"o"],["spark",30,2,"o"]]) ]),
  E("Smiling",     "にこにこ", "(◕‿◕)✿",     "flat", "glitch", 1, [
    F("dot","smile",0),                                     F("line","smile",1) ]),
  E("Pouting",     "ぷくー",   "(｀ε´)",      null,   "glitch", 1, [
    F("angry","pout",0),                                    F("angry","flat",1,[["vein",30,1,"v"]]) ]),
  E("Sad",         "悲しい",   "(´；ω；`)",  "sad",  "calm", .6, [
    F("dot","frown",1),                                     F("dot","frown",2,[["tear",13,14]]) ]),
  E("Crying",      "泣いてる", "(╥_╥)",       "sad",  "calm", .5, [
    F("cry","wail",0,[["tear",13,14],["tear",21,14]]),      F("cry","frown",1,[["tear",13,16],["tear",21,16]]) ]),
  E("Angry",       "怒り",     "(╬ಠ益ಠ)",     null,   "alert", 1.6, [
    F("angry","grit",0,[["vein",30,1,"v"]],0),              F("angry","grit",1,[["vein",30,3,"v"]],0) ]),
  E("Surprised",   "びっくり", "Σ(°□°)",      "up",   "glitch", 1, [
    F("ring","o",0,[["bang",31,2]]),                        F("ring","o",1,[["bang",30,2],["bang",32,2]]) ]),
  E("Embarrassed", "照れる",   "(〃▽〃)",     "flat", "calm", 1, [
    F("line","w",0,[],2),                                   F("down","w",1,[["drop",2,4]],2) ]),
  E("Sleepy",      "眠い",     "(－ω－) zzZ", null,   "calm", .35, [
    F("line","flat",0,[["z",30,5,"u"]]),                    F("line","o",1,[["z",30,5,"u"],["z",31,0,"u"]]) ]),
  E("In Love",     "大好き",   "(♡´▽`♡)",    "up",   "glitch", 1, [
    F("heart","smile",0,[["heart",1,4,"r"]]),               F("heart","smile",1,[["heart",31,3,"r"]]) ]),
  E("Winking",     "ウインク", "(＾_－)☆",    "flat", "glitch", 1, [
    F("dot","w",0),                                         F(["dot","line"],"w",1,[["spark",31,5,"o"]]) ]),
  E("Confused",    "困惑",     "(・_・?)",     ["up","flat"], "glitch", 1, [
    F("dot","flat",0,[["q",30,2,"u"]]),                     F("dot","wavy",1,[["q",30,3,"u"]]) ]),
  E("Cool",        "クール",   "(⌐■_■)",      "set",  "surge", 1, [
    F("half","smirk",0,[],0),                               F("dot","smirk",1,[["spark",31,5,"o"]],0) ]),
  E("Dizzy",       "目が回る", "(@_@)",       null,   "glitch", 1.4, [
    F("x","wavy",0,[["spark",1,4,"o"]]),                    F("spark","wavy",1,[["spark",31,4,"o"]]) ]),
  E("Hug",         "ぎゅー",   "(づ｡◕‿‿◕｡)づ", "up", "glitch", 1, [
    F("up","smile",-1,[["heart",30,3,"r"]]),                F("up","smile",0,[["heart",30,2,"r"]]) ]),
];

// what one tick shows: the sprite frame plus the surge, blink and glitch state
function state(em, t, since) {
  const c = t % CYCLE;
  const power = em.fx === "power";
  const surging = em.fx === "surge" && c >= 84 && c < 104;
  const tear = surging ? c === 84 || c === 85 || c === 93
    : em.fx === "power" ? c % 25 === 0
    : em.fx === "alert" ? c % 40 === 0
    : (em.fx === "glitch" || em.fx === "surge") && c === 27;
  return {
    fr: em.frames[Math.floor((t - since) / FRAME_TICKS) % em.frames.length],
    surging, tear,
    peak: power || (surging && c >= 87 && c < 100),
    blink: em.blink && c >= 46 && c < 49,
    crest: power ? (Math.floor(t / 6) % 2 ? "w" : "A")
      : surging && c >= 87 && c < 100 ? "w"
      : em.fx === "alert" ? (Math.floor(t / 4) % 2 ? "v" : "R")
      : surging || em.fx === "scan" ? "A"
      : Math.floor(t / 16) % 2 ? "A" : "a",
  };
}

function build(em, st) {
  const g = Array.from({ length: H }, () => Array(W).fill("."));
  const put = (x, y, ch) => { if (x >= 0 && x < W && y >= 0 && y < H) g[y][x] = ch; };
  const stamp = (rows, x, y, c = "k") => rows.forEach((row, j) => [...row].forEach((ch, i) => {
    if (ch !== ".") put(x + i, y + j, ch === "#" ? c : ch);
  }));
  const { fr, peak, surging } = st;
  const d = surging ? 0 : fr.p;                  // the head bobs, and holds still to surge

  stamp(CREST, 15, 2 + d, st.crest);
  if (peak) { stamp(FLARE, 7, 8 + d); stamp(FLARE, 23, 5 + d); }
  else { stamp(STAR, 8, 9 + d); stamp(STAR, 24, 6 + d); }

  if (fr.b) {                                    // blush
    const big = fr.b === 2;
    stamp(big ? ["bbb", "bbb", "bbb"] : ["bb", "bb"], 11, (big ? 14 : 15) + d);
    stamp(big ? ["bbb", "bbb", "bbb"] : ["bb", "bb"], big ? 21 : 22, (big ? 14 : 15) + d);
  }

  if (em.br) {
    const [lb, rb] = Array.isArray(em.br) ? em.br : [em.br, em.br];
    stamp(BROWS[lb], 12, 7 + d);
    stamp(mirror(BROWS[rb]), 19, 7 + d);
  }

  const e = peak ? "charged" : st.blink ? "line" : fr.e;
  const pair = Array.isArray(e);
  const l = EYES[pair ? e[0] : e];
  const r = pair ? EYES[e[1]] : mirror(l);
  stamp(l, 12 + Math.floor((4 - l[0].length) / 2), 14 - l.length + d);
  stamp(r, 19 + Math.ceil((4 - r[0].length) / 2), 14 - r.length + d);

  const m = MOUTHS[surging ? "flat" : fr.m];
  stamp(m, 17 - Math.floor(m[0].length / 2), 16 + d);

  for (const [name, x, y, c] of fr.x) stamp(EXTRAS[name], x, y, c || "k");
  return g;
}

// a glitch: one or two bands of rows slide sideways, leaving colour fringes
function tear(g, bands) {
  const ghost = [];
  for (let n = 0; n < bands; n++) {
    const y0 = 4 + Math.floor(Math.random() * 14), h = 1 + Math.floor(Math.random() * 3);
    const dx = (Math.random() < .5 ? -1 : 1) * (1 + Math.floor(Math.random() * 3));
    for (let y = y0; y < Math.min(H, y0 + h); y++) {
      const row = g[y].slice(), moved = Array(W).fill(".");
      row.forEach((ch, x) => { if (x + dx >= 0 && x + dx < W) moved[x + dx] = ch; });
      g[y] = moved;
      ghost.push([y, row, dx]);
    }
  }
  return ghost;
}

const canvas = document.getElementById("lights");
if (!canvas) return;
const ctx = canvas.getContext("2d");
canvas.width = W * S;
canvas.height = H * S;

// the unlit LED dots, drawn once
const panel = document.createElement("canvas");
panel.width = W * S;
panel.height = H * S;
const pctx = panel.getContext("2d");
pctx.fillStyle = DOT;
for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) pctx.fillRect(x * S + 3, y * S + 3, 2, 2);

const rain = [1, 4, 7, 11, 14, 17, 20, 23, 27, 30, 33].map(x => ({
  x, y: Math.random() * H, v: .25 + Math.random() * .45, n: 3 + Math.floor(Math.random() * 3),
}));

const byName = Object.fromEntries(EMOTIONS.map(e => [e.name, e]));
let current = byName.Confident;
let t = 0, since = 0;

function draw() {
  const st = state(current, t, since);
  const g = build(current, st);
  const ghost = st.tear ? tear(g, current.fx === "glitch" ? 1 : 2) : null;
  const cell = (x, y, color) => { ctx.fillStyle = color; ctx.fillRect(x * S, y * S, S - 1, S - 1); };

  ctx.clearRect(0, 0, W * S, H * S);
  ctx.drawImage(panel, 0, 0);
  for (const drop of rain) {
    const head = Math.floor(drop.y);
    for (let i = 0; i < drop.n; i++) {
      if (head - i < 0 || head - i >= H) continue;
      cell(drop.x, head - i, st.peak && i === 0 ? "#ffffff" : RAIN[Math.min(i + (st.peak ? 0 : 2), RAIN.length - 1)]);
    }
  }
  if (current.fx === "scan") {
    const y = (t - since) % 40;
    ctx.fillStyle = SCAN[0]; ctx.fillRect(0, y * S, W * S, S);
    ctx.fillStyle = SCAN[1]; ctx.fillRect(0, (y - 1) * S, W * S, S);
  }
  if (st.peak) {
    ctx.fillStyle = GLOW;
    g.forEach((row, y) => row.forEach((ch, x) => {
      if (ch === "w" || ch === "s") ctx.fillRect(x * S - 4, y * S - 4, S + 7, S + 7);
    }));
  }
  if (ghost) for (const [y, row, dx] of ghost) row.forEach((ch, x) => {
    if (ch === ".") return;
    ctx.fillStyle = FRINGE[0]; ctx.fillRect((x - 1) * S, y * S, S - 1, S - 1);
    ctx.fillStyle = FRINGE[1]; ctx.fillRect((x + dx + 1) * S, y * S, S - 1, S - 1);
  });
  g.forEach((row, y) => row.forEach((ch, x) => { if (ch !== ".") cell(x, y, COLORS[ch]); }));
}

function tick() {
  const c = t % CYCLE;
  const fast = current.fx === "surge" && c >= 84 && c < 104 ? 2.2 : 1;
  for (const drop of rain) {
    drop.y += drop.v * current.rain * fast;
    if (drop.y - drop.n > H) {
      drop.y = -Math.random() * 6;
      drop.v = .25 + Math.random() * .45;
    }
  }
  t++;
  draw();
}

draw();

// The face only animates while it is enabled and the tab is visible, and not at
// all for people who ask the OS for less motion: they get the first frame of
// each emotion.
const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
let timer = null;
let enabled = true;

function run() {
  stop();
  if (!reduced && enabled && !document.hidden) timer = setInterval(tick, TICK_MS);
}

function stop() {
  clearInterval(timer);
  timer = null;
}

document.addEventListener("visibilitychange", run);
run();

window.Lights = {
  names: EMOTIONS.map(e => e.name),
  set(name) {
    if (!byName[name]) return;
    current = byName[name];
    since = t;
    draw();
  },
  enable(on) {
    enabled = on;
    run();
  },
};
})();
