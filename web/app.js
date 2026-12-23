"use strict";
const $ = (id) => document.getElementById(id);
const paths = {
  sheet: "M4 3h16v18H4zM4 9h16M4 15h16M10 9v12",
  keys: "M2 5h20v14H2z M5 9h.5m3 0H9m3 0h.5m3 0h.5m3 0h.5 M5 12h.5m3 0H9m3 0h.5m3 0h.5m3 0h.5 M8 15h8",
  film: "M3 4h18v16H3zM7 4v16M17 4v16M3 9h4m10 0h4M3 15h4m10 0h4",
  down: "M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5",
  search: "M18 10a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0M16 16l5 5",
  prev: "M15 5l-7 7 7 7",
  next: "M9 5l7 7-7 7",
  zoom: "M4 9V4h5m6 0h5v5M4 15v5h5m6 0h5v-5",
  replay: "M3 4v6h6M4 9a9 9 0 1 1 1 9",
  sound: "M3 9h4l5-5v16l-5-5H3zM16 8q4 4 0 8M19 5q7 7 0 14",
  mute: "M3 9h4l5-5v16l-5-5H3zM16 9l6 6m0-6-6 6",
  play: "M6 4l14 8-14 8z",
  pause: "M6 5h3v14H6zm9 0h3v14h-3z",
  tick: "M4 12l5 5L20 6",
  close: "M6 6l12 12M18 6L6 18",
};
const icon = (n) =>
  '<svg aria-hidden="true" class="ic" viewBox="0 0 24 24" stroke="currentColor" fill="' +
  (["play", "pause"].includes(n) ? "currentColor" : "none") +
  '" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8"><path d="' +
  paths[n] +
  '"/></svg>';
document.querySelectorAll("[data-icon]").forEach((i) => (i.innerHTML = icon(i.dataset.icon)));
const esc = (v) =>
  String(v ?? "").replace(
    /[&<>"']/g,
    (x) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[x],
  );
const pad = (n) => String(n).padStart(2, "0");
function stamp(value, decimal = false) {
  const t = Math.round((value || 0) * 10);
  return pad(Math.floor(t / 600)) + ":" + pad(Math.floor(t / 10) % 60) + (decimal ? "." + (t % 10) : "");
}
const type = { change: "参数变化", window: "界面窗口", instruction: "操作讲解", reason: "条件与原因" };
const states = { pending: "待审核", approved: "已通过", corrected: "已修正", rejected: "已驳回" };
const zones = Object.fromEntries(Array.from($("zone").options).map((o) => [o.value, o.text]));
const verdict = { match: "复读一致", unread: "复读缺失", conflict: "读数冲突" };
const video = $("video");
let catalog = [],
  job = {},
  id = "",
  data = null,
  mode = "events",
  items = [],
  current = -1,
  selected = null,
  shot = null,
  lastEvent = null;
let toastTimer,
  endPlay = null,
  taskTimer,
  request = 0,
  saving = false,
  editing = false;
const url = (name, params = {}) => "/api/" + name + "?" + new URLSearchParams({ id, ...params });
const frameUrl = (f) => url("frame", { f });
async function api(path, body) {
  const r = await fetch(
    path,
    body
      ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }
      : {},
  );
  const info = await r.json();
  if (!r.ok) throw Error(info.error || "请求失败");
  return info;
}
function notice(msg) {
  $("toast").textContent = msg;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("toast").hidden = true), 3500);
}
const fail = (e) => notice(e.message);
function modal(title, html, large = false) {
  $("dialogTitle").textContent = title;
  $("dialogContent").innerHTML = html;
  $("dialog").classList.toggle("large", large);
  $("dialog").showModal();
}
$("close").onclick = () => $("dialog").close();
$("keys").onclick = () =>
  modal(
    "键盘快捷键",
    [
      "J　下一条",
      "K　上一条",
      "空格　播放 / 暂停",
      "← / →　前后跳 1 秒",
      "F　放大当前证据帧",
      "Esc　关闭弹窗",
    ]
      .map((x) => "<article>" + x + "</article>")
      .join(""),
  );
function progress() {
  const n = data?.items.length || 0,
    completed = data?.items.filter((e) => e.state !== "pending").length || 0;
  $("pct").textContent = "已审 " + completed + " / " + n;
  $("progress").max = n || 1;
  $("progress").value = completed;
  const ready = data?.items.filter((e) => ["approved", "corrected"].includes(e.state)).length || 0;
  $("export").href = url("export");
  $("export").onclick = (e) => {
    if (!ready) {
      e.preventDefault();
      notice("尚无已通过或已修正的内容，当前导出为空");
    }
  };
  $("export").title = "导出 " + ready + " 条已通过和已修正的知识，格式为 JSONL";
  $("transcript").href = url("transcript");
}
function tab(jobs) {
  const full = location.hash === "#asr" && !!data;
  if (full) jobs = false;
  const viewing = /^#template(?:\/|$)/.test(location.hash);
  $("templatePage").hidden = !viewing;
  $("sourceBar").hidden = viewing;
  $("jobs").hidden = viewing || !jobs;
  $("desk").hidden = viewing || jobs;
  $("templateTab").classList.toggle("on", viewing);
  $("jobsTab").classList.toggle("on", !viewing && jobs);
  $("deskTab").classList.toggle("on", !viewing && !jobs && !full);
  $("asrTab").classList.toggle("on", full);
  $("desk").classList.toggle("asrPage", full);
  $("center").hidden = $("right").hidden = !full && !selected;
  document.querySelector(".progress").hidden = full;
  $("keys").hidden = viewing || full;
  $("export").hidden = viewing || full;
  if (full) {
    $("still").hidden = true;
    $("backToFrame").hidden = !shot;
  }
  if (!viewing && !jobs) {
    speechView.layout(full);
    if (!full) revealSelection();
  }
  document.title =
    "UG 知识提取 · " + (viewing ? "采集模板" : full ? "全文转写" : jobs ? "处理管线" : "证据审核");
  if (viewing || jobs) video.pause();
  if (viewing) templateView.open();
  else if (jobs) renderJobs();
}
function navigate(jobs) {
  if (!jobs && !data) {
    if (!id) return notice("请先在资源库添加视频");
    const entry=catalog.find(v=>v.id===id);
    return previewVideo(id,!!entry?.hasFrames).catch(fail);
  }
  history.replaceState(null, "", location.pathname + location.search);
  tab(jobs);
}
$("jobsTab").onclick = () => navigate(true);
$("deskTab").onclick = () => navigate(false);
$("asrTab").onclick = $("fullText").onclick = () => {
  if (!data) return notice(id ? "尚无转写结果。语音转写需要连接提取服务器。" : "请先选择视频");
  location.hash = "asr";
};
$("templateTab").onclick = () => {
  location.hash = "template/" + templateView.current();
};
window.addEventListener("hashchange", () => tab(!data));
async function loadVideo(name, keepJobTab = false) {
  const ticket = ++request;
  video.pause();
  id = name;
  $("videoList").value = id;
  selected = null;
  lastEvent = null;
  shot = null;
  data = null;
  $("meta").textContent = "";
  if (!catalog.find((v) => v.id === id)?.ready) {
    progress();
    tab(true);
    return;
  }
  const response = await api(url("data"));
  if (ticket !== request) return;
  data = response;
  video.src = url("video");
  speechView.load(data.speech);
  const info = data.video;
  $("meta").textContent =
    stamp(info.duration) + "  ·  " + info.size.join(" × ") + "  ·  " + Math.round(info.fps) + " fps";
  $("seek").max = info.duration;
  $("total").textContent = stamp(info.duration);
  $("kind").value = data.items.some((e) => e.kind === "change") ? "change" : "";
  $("filter").value = "";
  $("state").value = "";
  for (const opt of $("kind").options) {
    opt.textContent =
      (type[opt.value] || "全部事件") +
      " " +
      data.items.filter((e) => !opt.value || e.kind === opt.value).length;
  }
  $("markers").innerHTML = data.items
    .filter((e) => e.kind === "change")
    .map((e) => '<i style="left:' + (100 * e.t) / info.duration + '%"></i>')
    .join("");
  progress();
  tab(keepJobTab);
  const focus = new URLSearchParams(location.search).get("event");
  const start =
    data.items.find((e) => e.id === focus) ||
    data.items.find((e) => e.kind === "change" && e.title === "每刀切削深度" && e.state === "pending") ||
    data.items.find((e) => e.kind === "change" && e.state === "pending");
  if (start) $("kind").value = start.kind;
  switchMode("events", start?.id);
  if (location.hash === "#asr") {
    seek(0);
    speechView.layout(true);
  }
}
async function initialize(keep = false) {
  const r = await api("/api/videos");
  catalog = r.videos;
  job = r.job;
  $("videoList").innerHTML =
    catalog.map((v) => '<option value="' + esc(v.id) + '">' + esc(v.title) + "</option>").join("") ||
    "<option>暂无视频</option>";
  const wanted = id || new URLSearchParams(location.search).get("id");
  await loadVideo(
    catalog.find((v) => v.id === wanted)?.id || catalog.find((v) => v.ready)?.id || catalog[0]?.id || "",
      keep || location.hash==="#jobs",
  );
  trackJob();
}
$("videoList").onchange = (e) => loadVideo(e.target.value, !$("jobs").hidden).catch(fail);
function switchMode(next, preferred) {
  mode = next;
  const find = next === "search";
  $("searchTab").classList.toggle("on", find);
  $("eventsTab").classList.toggle("on", !find);
  $("eventFilters").hidden = find;
  $("searchForm").hidden = !find;
  if (find) {
    if (!$("query").value) $("query").value = selected?.title || "拉伸";
    lookup().catch(fail);
    $("query").select();
  } else {
    filter(preferred);
  }
}
$("eventsTab").onclick = () => switchMode("events", lastEvent);
$("searchTab").onclick = () => switchMode("search");
const needs = (e) => e.stale || ["unread", "conflict"].includes(e.check);
function filter(key, index = 0) {
  const q = $("filter").value.trim().toLowerCase(),
    k = $("kind").value,
    s = $("state").value;
  const ok = (e) =>
    (!k || k === e.kind) &&
    (!s || (s === "check" ? needs(e) : s === e.state)) &&
    (!q ||
      [
        e.title,
        e.module,
        e.window,
        e.summary,
        e.caption,
        e.reviewed_text,
        ...e.topics,
        ...e.speech.map((a) => data.speech.find((v) => v.id === a)?.text),
      ]
        .join(" ")
        .toLowerCase()
        .includes(q));
  items = data.items.filter(ok);
  const i = items.findIndex((e) => e.id === key);
  choose(i >= 0 ? i : Math.min(index, items.length - 1));
}
["state", "kind"].forEach((k) => ($(k).onchange = () => filter()));
$("filter").oninput = () => filter();
async function lookup() {
  const q = $("query").value.trim();
  if (!q) return;
  const token = ++request;
  $("count").textContent = "查找中…";
  const raw = await api(url("search", { q, zone: $("zone").value }));
  if (token !== request || mode !== "search") return;
  items = raw.map((r) => ({ ...r, kind: "hit", title: r.text, summary: r.text }));
  choose(0);
}
$("searchForm").onsubmit = (e) => {
  e.preventDefault();
  lookup().catch(fail);
};
$("zone").onchange = () => lookup().catch(fail);
const delta = (e) =>
  '<span class="delta">' +
  esc(e.before.value) +
  esc(e.before.unit) +
  '<span class="arrow">→</span><em>' +
  esc(e.after.value) +
  esc(e.after.unit) +
  "</em></span>";
function list() {
  const hits = mode === "search";
  $("count").textContent = items.length + (hits ? " 个出现区间" : " 条候选");
  $("order").textContent = hits ? "连续命中已合并" : "时间顺序";
  $("list").innerHTML =
    items
      .map((e, i) => {
        const status = e.state === "pending" && needs(e) ? "check" : e.state;
        const tag = hits
          ? esc(zones[e.zone] || e.zone)
          : '<i class="dot ' + status + '"></i>' + (status === "check" ? "需核对" : states[e.state]);
        const sub = hits
          ? "持续至 " + stamp(e.end, true) + " · " + e.hits + " 帧"
          : e.kind === "change"
            ? delta(e)
            : esc(e.kind === "window" ? e.module + " · " + type[e.kind] : e.summary);
        return (
          '<button class="entry ' +
          (i === current ? "selected" : "") +
          '" data-index="' +
          i +
          '" aria-pressed="' +
          (i === current) +
          '"><span class="rowmeta"><time>' +
          stamp(hits ? e.start : e.t, true) +
          "</time><span>" +
          tag +
          "</span></span><b>" +
          esc(e.title) +
          '</b><span class="sub">' +
          sub +
          "</span></button>"
        );
      })
      .join("") ||
    '<p class="empty">' +
      (hits
        ? "当前分区没找到该文字。可以缩短关键词，或切换到全部画面文字。"
        : "当前筛选下没有候选，请更换事件类型或审核状态。") +
      "</p>";
  revealSelection();
}
function revealSelection() {
  const wrap = $("list"),
    row = wrap.querySelector(".selected");
  if (!row || !wrap.clientWidth) return;
  const d = row.getBoundingClientRect(),
    w = wrap.getBoundingClientRect();
  if (d.right > w.right || d.left < w.left) wrap.scrollLeft += d.left - w.left - (w.width - d.width) / 2;
  if (d.bottom > w.bottom || d.top < w.top) wrap.scrollTop += d.top - w.top - (w.height - d.height) / 2;
}
$("list").onclick = (e) => {
  const b = e.target.closest("[data-index]");
  if (b) choose(+b.dataset.index);
};
function choose(i) {
  if (saving) return;
  current = i;
  selected = items[i];
  list();
  video.pause();
  endPlay = null;
  $("center").hidden = $("right").hidden = !selected && location.hash !== "#asr";
  if (!selected) return;
  const e = selected;
  if (e.id) lastEvent = e.id;
  $("prev").disabled = i < 1;
  $("next").disabled = i + 1 >= items.length;
  $("position").textContent = i + 1 + " / " + items.length;
  $("headline").innerHTML = esc(e.title) + (e.kind === "change" ? delta(e) : "");
  $("crumb").textContent = (
    e.kind === "hit"
      ? ["文字找帧", zones[e.zone]]
      : [type[e.kind], e.module, e.window !== e.title ? e.window : ""]
  )
    .filter(Boolean)
    .join("   /   ");
  detail(e);
  $("caption").textContent = e.caption ? "证据帧字幕　" + e.caption : "";
  controls(e);
  evidence(e);
  const f = data.frames.find((row) => row.id === e.frame);
  displayFrame(e.kind === "change" ? e.after : { frame: e.frame, t: f?.t ?? e.t, bbox: e.bbox });
}
function step(dir) {
  if (items[current + dir]) choose(current + dir);
}
$("prev").onclick = () => step(-1);
$("next").onclick = () => step(1);
function image(f, crop = false) {
  const [w, h] = data.video.size,
    b = f.bbox,
    label = f.label_bbox || b;
  let view = [0, 0, w, h];
  if (crop && b) {
    const width = Math.min(w, Math.max((245 * w) / 1920, b[2] - label[0] + (44 * w) / 1920));
    const height = Math.max((b[3] - b[1]) * 2.3, width * 0.205);
    const x = Math.min(w - width, Math.max(0, (label[0] + b[2] - width) / 2));
    const y = Math.min(h - height, Math.max(0, (b[1] + b[3] - height) / 2));
    view = [x, y, width, height];
  }
  function box(r, stroke, fill) {
    if (!r) return "";
    const s = w / 1920,
      pad = crop ? 3 * s : 6 * s;
    return (
      '<rect x="' +
      (r[0] - pad) +
      '" y="' +
      (r[1] - pad) +
      '" width="' +
      (r[2] - r[0] + 2 * pad) +
      '" height="' +
      (r[3] - r[1] + 2 * pad) +
      '" rx="' +
      4 * s +
      '" fill="' +
      fill +
      '" fill-opacity=".09" stroke="' +
      stroke +
      '" stroke-width="' +
      (crop ? 1.6 : 4) * s +
      '"/>'
    );
  }
  return (
    '<svg role="img" aria-label="证据帧 ' +
    esc(f.frame) +
    '" xmlns="http://www.w3.org/2000/svg" viewBox="' +
    view.join(" ") +
    '"><image href="' +
    esc(frameUrl(f.frame)) +
    '" width="' +
    w +
    '" height="' +
    h +
    '"/>' +
    (f.label_bbox && !crop ? box(f.label_bbox, "#038f79", "#30d3b2") : "") +
    box(b, "#ef841a", "#ffaf19") +
    "</svg>"
  );
}
function displayFrame(f) {
  shot = f;
  endPlay = null;
  video.pause();
  video.currentTime = f.t;
  $("still").innerHTML = image(f);
  $("still").hidden = false;
  $("backToFrame").hidden = true;
  speechView.follow(true);
  clock(f.t);
  document.querySelectorAll(".shot").forEach((b) => b.classList.toggle("on", b.dataset.frame === f.frame));
}
function zoom() {
  if (shot) modal("原始证据帧　" + stamp(shot.t, true) + "　·　" + shot.frame, image(shot), true);
}
$("expand").onclick = zoom;
$("still").onclick = zoom;
function evidence(e) {
  const hit = e.kind === "hit",
    change = e.kind === "change";
  $("evidenceTitle").textContent = hit ? "文字命中" : change ? "参数前后对照" : "前后画面";
  const sides = hit ? [e] : [e.before, e.after];
  $("evidence").innerHTML = sides
    .map((f, i) => {
      const m = f.mineru?.status;
      const label = hit ? zones[f.zone] : change ? (i ? "变化后" : "变化前") : i ? "后帧" : "前帧";
      const pic = f.bbox
        ? image(f, true)
        : '<img loading="lazy" alt="前后画面" src="' + esc(frameUrl(f.frame)) + '">';
      return (
        '<button class="shot ' +
        (hit ? "single" : "") +
        '" data-frame="' +
        esc(f.frame) +
        '"><span class="rowmeta"><b>' +
        esc(label) +
        '</b><span class="num">' +
        esc(f.raw) +
        esc(f.unit) +
        "</span><time>" +
        stamp(f.t, true) +
        "</time></span>" +
        pic +
        (change
          ? '<span class="foot"><span>' +
            f.support +
            ' 帧支持</span><span class="' +
            (m === "match" ? "good" : "warn") +
            '">' +
            verdict[m] +
            "</span></span>"
          : "") +
        "</button>"
      );
    })
    .join("");
  document.querySelectorAll(".shot").forEach((b, i) => (b.onclick = () => displayFrame(sides[i])));
  $("evidenceNote").textContent = hit
    ? "橙框标出匹配文字。点击画面可放大查看原图。"
    : change
      ? "橙框标记读数，选择任一侧可查看对应原帧。帧数表示相同读数的观测次数。"
      : "选择截图可定位原帧。窗口变化和讲解只记录可观察到的内容。";
}
function fact(k, v) {
  return '<div class="facts"><span>' + esc(k) + "</span><b>" + esc(v) + "</b></div>";
}
function pill(text, cls = "") {
  return '<span class="pill ' + cls + '">' + esc(text) + "</span>";
}
function detail(e) {
  const change = e.kind === "change",
    hit = e.kind === "hit";
  const status = hit ? "画面文字" : e.stale ? "证据有更新" : states[e.state];
  let html =
    '<div class="sectionTitle"><h2>' +
    (hit ? "关键帧信息" : "候选详情") +
    "</h2>" +
    pill(status, e.stale ? "warn" : e.state === "pending" ? "" : "good") +
    "</div>";
  if (change) {
    html +=
      fact("发生时间", stamp(e.t, true)) +
      fact("参数名称", e.title) +
      fact("读数变化", e.before.raw + " → " + e.after.raw + (e.after.unit ? " " + e.after.unit : ""));
    const m = e.check;
    html +=
      '<div class="facts"><span>MinerU 复读</span>' +
      pill(verdict[m], m === "match" ? "good" : "warn") +
      "</div>";
    const warning =
      m === "match" ? "" : m === "unread" ? "有读数未能复现，请检查原帧。" : "两次读数有出入，请检查原帧。";
    if (m !== "match")
      html += fact(
        "复读原文",
        (e.before.mineru.text || "未读出") + " → " + (e.after.mineru.text || "未读出"),
      );
    html +=
      '<p class="advice">' +
      esc(
        warning +
          (e.after.unit || ["刀具号", "刀刃数"].includes(e.title) ? "" : "画面未标明单位。") +
          "只观察到界面数值变化，是否提交尚未确认。",
      ) +
      "</p>";
  } else if (hit) {
    html +=
      fact("匹配文字", e.text) +
      fact("出现区间", stamp(e.start, true) + " – " + stamp(e.end, true)) +
      fact("命中帧数", e.hits) +
      fact("代表帧", e.frame) +
      fact("识别分数", (100 * e.score).toFixed(1) + "%");
    html += '<button class="smallbtn" id="near">查看附近事件 →</button>';
  } else {
    html +=
      '<p class="summary">' +
      esc(e.summary) +
      "</p>" +
      fact("时间范围", stamp(e.start, true) + " – " + stamp(e.end, true));
    if (e.fields) for (const [k, v] of Object.entries(e.fields)) html += fact(k, v.raw + (v.unit || ""));
    if (e.kind !== "window") html += '<p class="advice">来自语音转写，请回听讲解并核对实际操作。</p>';
  }
  $("detail").innerHTML = html;
  if (hit)
    $("near").onclick = () => {
      $("kind").value = $("state").value = $("filter").value = "";
      const near = data.items.reduce(
        (a, b) => (!a || Math.abs(b.t - e.t) < Math.abs(a.t - e.t) ? b : a),
        null,
      );
      switchMode("events", near?.id);
    };
}
function clock(t) {
  $("current").textContent = stamp(t, true);
  $("seek").value = t;
  $("seek").style.setProperty("--played", (100 * t) / Number($("seek").max) + "%");
  speechView.sync(t);
}
function seek(t) {
  $("still").hidden = true;
  $("backToFrame").hidden = !shot;
  endPlay = null;
  video.currentTime = Math.max(0, Math.min(+$("seek").max, t));
  clock(video.currentTime);
}
function playAt(t, end = null) {
  seek(t);
  endPlay = end;
  video.playbackRate = parseFloat($("speed").value);
  video.play().catch(() => notice("无法播放，请检查本地 MP4 文件或浏览器解码支持"));
}
function togglePlay() {
  if (video.paused) playAt(video.currentTime);
  else video.pause();
}
$("play").onclick = togglePlay;
video.onclick = togglePlay;
// Some ASR phrases are shorter than the interval between media timeupdate events.
let speechTick;
function syncPlayback(updateClock = false) {
  if (!$("still").hidden) return;
  const t = video.currentTime;
  if (endPlay !== null && t >= endPlay) {
    // Keep the last word selected so 重听本句 can be used repeatedly.
    const stop = Math.max(0, endPlay - 0.01);
    video.pause();
    seek(stop);
    return;
  }
  if (updateClock) clock(t);
  else speechView.sync(t);
}
function followPlayback() {
  syncPlayback();
  if (!video.paused) speechTick = requestAnimationFrame(followPlayback);
}
video.onplay = () => {
  $("play").innerHTML = icon("pause");
  $("still").hidden = true;
  cancelAnimationFrame(speechTick);
  followPlayback();
};
video.onpause = () => {
  cancelAnimationFrame(speechTick);
  $("play").innerHTML = icon("play");
};
video.ontimeupdate = () => syncPlayback(true);
$("seek").oninput = () => {
  speechView.follow(true);
  seek(+$("seek").value);
};
$("backToFrame").onclick = () => {
  if (shot) displayFrame(shot);
};
$("sound").onclick = () => {
  video.muted = !video.muted;
  $("sound").innerHTML = icon(video.muted ? "mute" : "sound");
};
$("speed").onchange = () => (video.playbackRate = parseFloat($("speed").value));
$("replay").onclick = () => playAt(selected.t - 3, selected.t + 3);

function controls(e) {
  $("decision").hidden = e.kind === "hit";
  editing = false;
  $("edit").hidden = true;
  $("approve").innerHTML = icon("tick") + "通过";
  $("correct").textContent = "修正";
  $("note").value = e.stale ? "" : e.review?.note || "";
  $("correction").value = e.reviewed_text || e.summary;
  $("history").textContent = "记录 (" + (e.rev || 0) + ")";
  $("last").textContent = e.stale
    ? "原结论对应旧证据，请重新核对。"
    : e.reviewed_text && e.state === "corrected"
      ? "已修正为 " + e.reviewed_text
      : "";
}
$("correct").onclick = () => {
  editing = !editing;
  $("edit").hidden = !editing;
  $("approve").innerHTML = icon("tick") + (editing ? "保存修正" : "通过");
  $("correct").textContent = editing ? "取消" : "修正";
  if (editing) {
    $("correction").focus();
    $("correction").select();
  }
};
async function save(decision) {
  if (saving || !selected?.id) return;
  const e = selected;
  const correction = decision === "corrected" ? $("correction").value.trim() : "";
  if (decision === "corrected" && !correction) {
    notice("请填写完整修正内容");
    return;
  }
  const original = id,
    index = current,
    next = items[current + 1]?.id;
  saving = true;
  try {
    const patch = await api("/api/review", {
      video: id,
      id: e.id,
      rev: e.rev,
      evidence_hash: e.evidence_hash,
      decision,
      correction,
      note: $("note").value,
    });
    if (!data || id !== original) return;
    Object.assign(e, patch);
    saving = false;
    progress();
    filter(decision === "pending" ? e.id : next || e.id, index);
    notice(states[decision] + " · " + e.title);
  } catch (error) {
    fail(error);
  } finally {
    saving = false;
  }
}
$("approve").onclick = () => save(editing ? "corrected" : "approved");
$("reject").onclick = () => save("rejected");
$("history").onclick = async () => {
  const e = selected;
  try {
    const rows = await api(url("history", { key: e.id }));
    if (selected !== e) return;
    let html = rows
      .map(
        (r) =>
          "<article><b>" +
          esc(states[r.decision]) +
          "</b> · " +
          esc(r.actor) +
          " · " +
          esc(new Date(r.at).toLocaleString()) +
          (r.evidence_hash !== e.evidence_hash ? " · 旧证据" : "") +
          "<br>" +
          esc(r.correction || r.note || "无备注") +
          (r.correction && r.note ? "<br>" + esc(r.note) : "") +
          "</article>",
      )
      .join("");
    if (e.state !== "pending") html += '<button class="secondary" id="reset">恢复待审核</button>';
    modal("审核记录 · " + e.title, html || '<p class="empty">当前候选尚未审核。</p>');
    if ($("reset"))
      $("reset").onclick = () => {
        $("dialog").close();
        save("pending");
      };
  } catch (error) {
    fail(error);
  }
};
async function previewVideo(name, frames=false) {
  const entry=catalog.find(v=>v.id===name);
  if (!entry) return;
  const endpoint=(kind)=>"/api/"+kind+"?id="+encodeURIComponent(name);
  const rows=frames ? await api(endpoint("frames")) : [];
  const detail=rows.length>0;
  modal(entry.title, '<div class="clipView"><video id="sourceClip" controls playsinline preload="metadata"></video>'+
    (detail ? '<div class="clipTools"><button class="smallbtn" id="framePrev">上一帧</button>'+
      '<span id="frameNow"></span><button id="frameNext" class="smallbtn">下一帧</button>'+
      '<input type="range" id="frameRange" min="0" max="'+(rows.length-1)+'" value="0" aria-label="选择关键帧">'+
      '<button id="framePlay" class="smallbtn">从此处播放</button></div>'+
      '<a id="rawFrame" target="_blank" rel="noopener"><img id="frameImage" alt="原始关键帧"></a>' : '')+
      '</div>',true);
  const clip=$("sourceClip");
  clip.src=endpoint("video");
  $("dialog").addEventListener("close",()=>{
    clip.pause();clip.removeAttribute("src");clip.load();
  },{once:true});
  if (!detail) {
    clip.play().catch(()=>{});
    return;
  }
  const slider=$("frameRange");
  const update=(index)=>{
    const i=Math.max(0,Math.min(rows.length-1,index));
    slider.value=i;
    $("frameNow").textContent=(i+1)+" / "+rows.length+" · "+stamp(rows[i].t,true);
    $("framePrev").disabled=i===0;
    $("frameNext").disabled=i===rows.length-1;
    $("rawFrame").href=$("frameImage").src=endpoint("frame")+"&f="+encodeURIComponent(rows[i].id);
    clip.pause();clip.hidden=true;$("rawFrame").hidden=false;
    $("framePlay").textContent="从此处播放";
  };
  $("framePrev").onclick=()=>update(Number(slider.value)-1);
  $("frameNext").onclick=()=>update(Number(slider.value)+1);
  slider.oninput=()=>update(Number(slider.value));
  $("framePlay").onclick=()=>{
    if(!clip.hidden) return update(Number(slider.value));
    $("rawFrame").hidden=true;clip.hidden=false;
    clip.currentTime=rows[Number(slider.value)].t;
    clip.play().catch(fail);
    $("framePlay").textContent="返回关键帧";
  };
  update(0);
}
function renderJobs() {
  const stage = data?.run.stages;
  const allScanned = job.testing && catalog.length && catalog.every(v=>v.hasFrames||v.ready);
  const fmt = (n) => Number(n).toLocaleString("zh-CN");
  let html =
    '<div class="jobhead"><div><h1>处理管线</h1><p id="jobText">' +
    esc(job.phase || "") +
    '</p></div><button id="refresh" class="secondary">刷新列表</button><button class="primary" id="run" ' +
      (job.running || !catalog.length ? "disabled" : "") +
    ">" +
      (job.running ? "正在处理…" : allScanned ? "查看所选视频" : job.testing ? "提取关键帧" : "处理所选视频") +
    "</button></div>";
  html +=
    '<div class="jobbody"><table><thead><tr><th>视频</th><th>提取状态</th><th>审核进度</th><th>操作</th></tr></thead><tbody>';
  for (const v of catalog) {
    const active = job.running && job.videos.includes(v.id);
    const counts =
      v.id === id && data
        ? data.items.reduce((a, e) => {
            a[e.state] = (a[e.state] || 0) + 1;
            return a;
          }, {})
        : v.counts;
    const n = Object.values(counts).reduce((x, y) => x + y, 0);
    html +=
      '<tr><td>' + (job.testing && (v.hasFrames||v.ready) ? "" : '<input type="checkbox" aria-label="选择 '+esc(v.id)+'" name="videos" value="' +
      esc(v.id) +
      '" ' +
      (v.id === id || (job.testing && !catalog.find(x=>x.id===id && !x.hasFrames)) ? "checked" : "") +
      ">") +
      '<button class="clipTitle" data-preview="'+esc(v.id)+'">'+esc(v.title)+'</button>' +
      (v.title!==v.id?'<small class="clipCode">'+esc(v.id)+'</small>':"") +
      "</td><td>" +
      pill(active ? "运行中" : v.ready ? "已完成" : v.hasFrames ? "关键帧已就绪" : "待处理", v.ready||v.hasFrames ? "good" : "") +
      "</td><td>" +
      (v.ready ? (n-(counts.pending||0))+" / "+n : "—") +
      '</td><td><div class="clipActions"><button class="smallbtn" data-preview="'+esc(v.id)+'">播放</button>' +
      (v.hasFrames ? '<button class="smallbtn" data-frames="'+esc(v.id)+'">查看关键帧 · '+(v.run?.stages?.scan?.frames||"")+'</button>' : "")+
      (v.ready ? '<button class="smallbtn" data-open="' + esc(v.id) + '">审核 →</button>' : "") +
      "</div></td></tr>";
  }
  html +=
    "</tbody></table>" +
    (catalog.length ? "" : job.testing
      ? '<p class="empty">暂无可提取的视频。请先在<a class="smallbtn" href="http://127.0.0.1:8766/library">视频资源库 ↗</a>确认视频已入库，再点击「刷新列表」。</p>'
      : '<p class="empty">暂无可提取的视频。请先完成视频入库，或将 MP4 放入项目的 inputs 目录后刷新。</p>') +
    "</div>";
  if(job.testing && catalog.length) {
    html+='<div class="facts"><a class="smallbtn" href="http://127.0.0.1:8766/library">视频资源库 ↗</a>'+
      '<span>语音转写、文字识别和知识提取需要连接提取服务器。</span></div>';
  }
  if (stage) {
    const a = stage.asr,
      s = stage.scan,
      o = stage.ocr,
      f = stage.fusion,
      m = stage.mineru,
      x = stage.index;
    const rows = [
      ["界面抽帧", data.video.hz + " Hz · 分区变化检测", fmt(s.frames) + " 帧", s.seconds],
      [
        "语音转写",
        "Qwen3-ASR-1.7B · vLLM",
        fmt(a.utterances) + " 段语音 · 启动另计 " + a.startup_s.toFixed(1) + " 秒",
        a.seconds,
      ],
      ["画面文字", "PP-OCRv5 mobile 检测 + v6 small 识别", fmt(o.lines) + " 条读数（含复用）", o.seconds],
      [
        "证据合并",
        "同窗字段跟踪 · 讲解时间对齐",
        f.change + " 个参数变化 · " + f.window + " 个窗口 · " + (f.instruction + f.reason) + " 段讲解",
        f.seconds,
      ],
      ["数值复读", "MinerU · PP-OCRv6", m.frames + " 帧 · " + x.cross_checked + " 组读数一致", m.seconds],
      ["生成候选", "证据版本与检索索引", x.candidates + " 条候选", x.seconds],
    ];
    const time = data.run.elapsed_s;
    html +=
      '<div class="jobhead"><div><h2>处理记录　' +
      esc(id) +
      "</h2><p>语音与画面并行处理，分项用时存在重叠。节点用时不含文件传输。</p></div><strong>" +
      (time
        ? "上次全量 " + time.toFixed(1) + " 秒 · " + (data.video.duration / time).toFixed(1) + " 倍速"
        : "按阶段复用") +
      "</strong></div>";
    html +=
      '<div class="jobbody"><table><thead><tr><th>处理阶段</th><th>方法</th><th>结果</th><th>用时</th></tr></thead><tbody>' +
      rows
        .map(
          (r) =>
            "<tr><td>" +
            esc(r[0]) +
            "</td><td>" +
            esc(r[1]) +
            "</td><td>" +
            esc(r[2]) +
            '</td><td class="num">' +
            r[3].toFixed(2) +
            " s</td></tr>",
        )
        .join("") +
      '</tbody></table><div class="facts"><span>原始转写</span><a class="smallbtn" download href="' +
      esc(url("transcript")) +
      '">下载 TXT</a><a class="smallbtn" download href="' +
      esc(url("transcript", { type: "srt" })) +
      '">下载 SRT</a></div></div>';
  }
  $("jobs").innerHTML = html;
  document.querySelectorAll("[data-preview]").forEach(b=>b.onclick=()=>previewVideo(b.dataset.preview).catch(fail));
  document.querySelectorAll("[data-frames]").forEach(b=>b.onclick=()=>previewVideo(b.dataset.frames,true).catch(fail));
  $("refresh").onclick = async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    button.textContent = "正在刷新…";
    try {
      await initialize(true);
      notice(catalog.length ? "已刷新，共 " + catalog.length + " 条视频" : "已刷新，暂无可提取的视频");
    } catch (e) {
      fail(e);
    } finally {
      button.disabled = false;
      button.textContent = "刷新列表";
    }
  };
  $("run").onclick = async () => {
    if(allScanned) return previewVideo(id,!!catalog.find(v=>v.id===id)?.hasFrames).catch(fail);
    const videos = Array.from(document.querySelectorAll("input[name=videos]:checked"), (i) => i.value);
    if (!videos.length) {
      notice("请选择视频");
      return;
    }
    try {
      $("run").disabled = true;
      await api(job.testing?"/api/scan":"/api/run", { videos });
      job = { testing:job.testing,phase:job.testing?"正在提取关键帧":"准备同步", videos, running: true };
      renderJobs();
      trackJob();
    } catch (e) {
      $("run").disabled = false;
      fail(e);
    }
  };
  document
    .querySelectorAll("[data-open]")
    .forEach((el) => (el.onclick = () => loadVideo(el.dataset.open).catch(fail)));
}
function trackJob() {
  clearTimeout(taskTimer);
  $("jobHint").hidden = !job.running;
  $("jobHint").textContent = job.running ? job.phase : "";
  if (!job.running) return;
  taskTimer = setTimeout(async () => {
    try {
      job = await api("/api/job");
      if (!job.running) {
        notice(job.phase);
        await initialize(!$("jobs").hidden);
        return;
      }
      if ($("jobText")) $("jobText").textContent = job.phase;
      trackJob();
    } catch (e) {
      fail(e);
      trackJob();
    }
  }, 2600);
}
document.addEventListener("keydown", (e) => {
  if (
    e.metaKey ||
    e.ctrlKey ||
    e.altKey ||
    (!selected && location.hash !== "#asr") ||
    $("desk").hidden ||
    $("dialog").open ||
    e.target.matches("input,textarea,select")
  )
    return;
  if (e.code === "Space" && e.target.matches("button,a")) return;
  const shortcuts = {
    KeyJ: () => step(1),
    KeyK: () => step(-1),
    Space: togglePlay,
    KeyF: zoom,
    ArrowLeft: () => seek(video.currentTime - 1),
    ArrowRight: () => seek(video.currentTime + 1),
  };
  if (location.hash === "#asr") {
    delete shortcuts.KeyF;
    shortcuts.KeyJ = () => speechView.step(1);
    shortcuts.KeyK = () => speechView.step(-1);
  }
  if (shortcuts[e.code]) {
    e.preventDefault();
    shortcuts[e.code]();
  }
});
document.addEventListener("DOMContentLoaded", () => {
  if (location.hash.startsWith("#template")) tab(false);
  initialize().then(()=>{
    if(location.hash==="#frames"){
      const wanted=new URLSearchParams(location.search).get("id")||id;
      const row=catalog.find(v=>v.id===wanted);
      if(!row)return notice("该视频尚未入库或已删除。");
      history.replaceState(null,"",location.pathname+location.search+"#jobs");
      tab(true);
      return previewVideo(row.id,!!row.hasFrames);
    }
  }).catch(fail);
});
