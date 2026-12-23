"use strict";
const $ = id => document.getElementById(id);
const videos = [$("a"), $("b")];
const sides = ["A", "B"];
const choices = {duplicate: "确认重复", keep: "保留两条", partial: "部分重复", defer: "暂不处理", reopen: "重新审核"};
const tips = {
  duplicate: "主表保留 A，B 归入转载明细。原始登记记录和上传文件均保留。",
  keep: "A 和 B 都保留在主表，不再提示本组待审核。",
  partial: "填写 B 的重复区间。累计达到 B 时长的 80% 将排除 B，低于 80% 保留并标注区间。",
  defer: "这组视频留在待审核列表末尾，预览继续保留。"
};
const samples = [10,30,50,70,90];
let rows = [], current, position = 0, done = false, verdict = "", saving = false;
let generation = 0, timer, active = false, sound = 0, autoOffset = false;
let localFiles = [null, null], sources = ["", ""];
const node = (tag, text) => {
  const result = document.createElement(tag);
  result.textContent = text || "";
  return result;
};
function message(text, error = false) {
  $("flash").textContent = text;
  $("flash").classList.toggle("bad", error);
}
function failure(text = "") {
  $("problem").hidden = !text;
  $("problem").textContent = text;
}
async function request(path, body) {
  const options = body ? {method: "POST", headers: {"Content-Type":"application/json"}, body: JSON.stringify(body)} : {};
  const r = await fetch("/api/" + path, {...options, cache:"no-store", signal:AbortSignal.timeout(25000)});
  const data = await r.json();
  if (!r.ok) throw new Error(data.error || "加载失败，请刷新重试。");
  return data;
}
function clock(time, fraction = false) {
  const n = Math.max(0, Math.round((time || 0) * 100));
  const prefix = String(Math.floor(n/6000)).padStart(2,"0") + ":" + String(Math.floor(n/100)%60).padStart(2,"0");
  return prefix + (fraction && n%100 ? "." + String(n%100).padStart(2,"0") : "");
}
function seconds(value) {
  const s = value.trim().split(":");
  if (s.length > 3 || !s.every((t,i) => (i === s.length-1 ? /^\d+(\.\d{1,2})?$/ : /^\d+$/).test(t) && (i === 0 || +t < 60))) return NaN;
  return s.reduce((a,b) => a*60 + Number(b), 0);
}
function shortTitle(url) {
  if (url.startsWith("上传文件/")) return url.split("/").at(-1);
  const parsed = new URL(url);
  if (parsed.hostname === "www.bilibili.com") return parsed.pathname.split("/").at(-1) + parsed.search;
  return parsed.hostname.replace(/^www\./,"") + parsed.pathname;
}
function caption(side) {
  const k = side.toLowerCase(), url = current[k+"url"];
  const link = node(url.startsWith("上传文件/") ? "span" : "a", shortTitle(url));
  if (link.tagName === "A") {
    link.href = url;
    link.target = "_blank";
    link.rel = "noreferrer";
  }
  const who = current[k+"name"];
  $("source"+side).replaceChildren(link, " · " + clock(current[k+"seconds"]) + (who ? " · " + who : ""));
}
function showEvidence() {
  const status = done ? choices[current.action] || "系统判定重复" : current.action === "defer" ? "暂不处理" : "疑似转载";
  $("signals").replaceChildren(node("span", status));
  for (const piece of (current.detail || "").split("，")) {
    const parts = piece.match(/^(.*) ([\d.%-]+)$/);
    const item = node("span", parts ? parts[1]+" " : piece);
    if (parts) item.append(node("b",parts[2]));
    $("signals").append(item);
  }
  sides.forEach(caption);
}
function audio(index) {
  sound = index;
  videos.forEach((v,i) => {
    v.muted = i !== sound;
    $("sound"+sides[i]).setAttribute("aria-pressed",String(i === sound));
  });
}
function pause() {
  active = false;
  videos.forEach(v => v.pause());
  $("play").textContent = "▶ 同步播放";
}
function resetMedia() {
  generation++;
  clearTimeout(timer);
  pause();
  videos.forEach((v,i) => {
    v.removeAttribute("src");
    v.load();
    if (localFiles[i]) URL.revokeObjectURL(localFiles[i]);
    localFiles[i] = null;
    sources[i] = "";
    $("file"+sides[i]).value = "";
    $("fallback"+sides[i]).hidden = true;
    $("msg"+sides[i]).hidden = false;
    $("msg"+sides[i]).textContent = "准备预览中…";
  });
  autoOffset = true;
  $("shift").value = 0;
  $("retry").hidden = true;
  $("play").disabled = true;
  $("seek").value = 0;
  $("now").textContent = "00:00";
  $("samples").replaceChildren();
}
function span() {
  const shift = Number($("shift").value) || 0;
  const left = Math.max(0,-shift);
  const right = Math.min(videos[1].duration || current.bseconds, (videos[0].duration || current.aseconds) - shift);
  return {left, right, shift};
}
function showTime(t) {
  $("now").textContent = clock(t);
  $("seek").value = t;
  for (const item of $("samples").children) item.setAttribute("aria-current", String(Math.abs(+item.dataset.time-t)<1));
}
function seek(t) {
  if (!current || done) return;
  const {left, right, shift} = span();
  if (left >= right) return;
  const value = Math.max(left,Math.min(t,right));
  if (videos[0].readyState) videos[0].currentTime = value+shift;
  if (videos[1].readyState) videos[1].currentTime = value;
  showTime(value);
}
function ready() {
  if (!current || done) return;
  const valid = videos.every(v => v.readyState >= 1 && !v.error && Number.isFinite(v.duration));
  const {left,right} = span();
  $("play").disabled = !valid || left >= right;
  if (valid && !active) seek(Number($("seek").value));
}
async function play() {
  if (active) return pause();
  if ($("play").disabled) return;
  const id = generation;
  if (videos[1].currentTime >= span().right - 0.1) seek(span().left);
  audio(sound);
  active = true;
  $("play").textContent = "Ⅱ 暂停";
  try {
    for (const v of videos) v.playbackRate = +$("speed").value;
    await Promise.all(videos.map(v => v.play()));
  } catch {
    if (id === generation && active) {
      pause();
      message("未能同时播放，请检查两个视频是否就绪后重试。", true);
    }
  }
}
function onTick() {
  if (!active || !current) return;
  const [a,b] = videos;
  if (b.currentTime >= span().right) return pause();
  const desired = b.currentTime + span().shift;
  if (!a.seeking && !b.seeking && a.readyState > 1 && Math.abs(a.currentTime-desired) > .18) a.currentTime = Math.max(0,desired);
  showTime(b.currentTime);
}
function noMedia(i) {
  pause();
  const side = sides[i];
  $("fallback"+side).hidden = false;
  $("msg"+side).hidden = false;
  $("msg"+side).textContent = "预览暂不可用，可打开原链接或选择本地文件";
  $("retry").hidden = false;
  $("play").disabled = true;
}
function assign(i, src) {
  if (sources[i] === src) return;
  sources[i] = src;
  $("msg"+sides[i]).textContent = "正在加载视频…";
  $("msg"+sides[i]).hidden = false;
  videos[i].src = src;
}
function thumbnails(i) {
  const side = sides[i].toLowerCase();
  for (const pct of samples) {
    const image = $("shot-"+side+pct);
    if (!image.hasAttribute("src")) image.src = "/api/review-media/"+current.id+"/"+side+"/"+pct+".jpg";
  }
}
function makeSamples() {
  for (const pct of samples) {
    const t = current.bseconds*pct/100;
    const button = node("button");
    button.dataset.time = t;
    for (const side of ["a", "b"]) {
      const img = node("img");
      img.alt = side.toUpperCase()+" · "+pct+"%";
      img.id = "shot-"+side+pct;
      button.append(img);
    }
    button.append(node("span",pct+"% · "+clock(t)));
    button.onclick = () => { seek(t); if (!active) play(); };
    $("samples").append(button);
  }
}
async function previews(retry = false) {
  clearTimeout(timer);
  const seq = ++generation;
  if (retry) {
    pause();
    $("retry").hidden = true;
    videos.forEach((v,i) => {
      if (v.error || !v.readyState) {
        if (localFiles[i]) URL.revokeObjectURL(localFiles[i]);
        sources[i] = "";
        localFiles[i] = null;
      }
    });
  }
  try {
    const data = await request("review-media", {id:current.id,retry});
    if (generation !== seq) return;
    if (autoOffset) {
      $("shift").value = data.offset;
      autoOffset = false;
    }
    data.states.forEach((state,i) => {
      if (state === "ready") thumbnails(i);
      if (localFiles[i]) return;
      if (state === "ready") assign(i, "/api/review-media/"+current.id+"/"+sides[i].toLowerCase()+"/preview.mp4");
      else if (state === "error") noMedia(i);
      else $("msg"+sides[i]).textContent = "正在准备预览，请稍候…";
    });
    if (data.states.includes("loading")) timer = setTimeout(() => previews(), 3000);
  } catch (e) {
    if (generation !== seq) return;
    $("retry").hidden = false;
    message(e.message, true);
  }
}
function percent(){
  const spans=Array.from($("ranges").children,row=>Array.from(row.querySelectorAll("input"),i=>seconds(i.value))).sort((a,b)=>a[0]-b[0]);
  const invalid=spans.some(([a,b],i)=>!Number.isFinite(a+b)||a>=b||b>current.bseconds||(i && a<spans[i-1][1]));
  const total=spans.reduce((s,[a,b])=>s+(b-a),0);
  $("percent").textContent=!spans.length||invalid?"填写完整且互不重叠的区间后显示占比。":
    "重复 "+clock(total,true)+" · 占 B 的 "+(100*total/current.bseconds).toFixed(2)+"% · "+
    (total+1e-8>=.8*current.bseconds?"保存后按重复排除":"保存后保留两条");
}
function addInterval(start = +$("seek").value, end = null) {
  const row = node("div");
  row.className = "spanRow";
  for (const [label, value] of [["开始",start],["结束",end]]) {
    const input = node("input");
    input.placeholder = "分:秒";
    input.setAttribute("aria-label", "重复区间"+label);
    if (value !== null) input.value = clock(value,true);
    const mark = node("button", "取当前时间");
    input.oninput=percent;
    mark.onclick = () => {input.value = clock(+$("seek").value,true);percent();};
    row.append(node("span", label),input,mark);
  }
  const remove = node("button","移除");
  remove.onclick = () => {row.remove();percent();};
  row.append(remove);
  $("ranges").append(row);
  percent();
}
function selectAction(value) {
  verdict = value;
  for (const b of document.querySelectorAll("[data-verdict]")) b.setAttribute("aria-pressed",String(b.dataset.verdict === value));
  $("hint").textContent = tips[value] || "请选择结论，保存后生效。";
  $("partial").hidden = value !== "partial";
  if (value === "partial" && !$("ranges").children.length) addInterval();
  $("save").disabled = !value;
  failure();
}
function show(index) {
  resetMedia();
  position = index;
  current = rows[index];
  $("workspace").hidden = !current;
  $("empty").hidden = !!current;
  $("emptyText").textContent = done ? "还没有已审核记录" : "当前没有待审核视频";
  $("queue").value = String(index);
  $("prev").disabled = index <= 0;
  $("next").disabled = index >= rows.length-1;
  $("queue").disabled = rows.length === 0;
  if (!current) return;
  $("compare").hidden = false;
  for (const area of ["transport","samples"]) $(area).hidden = done;
  document.querySelectorAll(".movie,.strip").forEach(item => item.hidden = done);
  $("saved").hidden = $("reopen").hidden = !done;
  $("edit").hidden = done;
  showEvidence();
  if (done) {
    const text = [current.action ? choices[current.action]+" · "+current.created.slice(0,16).replace("T"," ") : "系统判定重复，可重新审核"];
    if (current.intervals.length) text.push("B 重复区间："+current.intervals.map(([a,b]) => clock(a,true)+" – "+clock(b,true)).join("、"));
    if (current.note) text.push(current.note);
    $("saved").textContent = text.join("\n");
    return;
  }
  $("note").value = current.note || "";
  $("ranges").replaceChildren();
  selectAction("");
  $("seek").max = current.bseconds;
  $("end").textContent = clock(current.bseconds);
  makeSamples();
  previews();
}
async function reload(id = 0, skip = 0) {
  const data = await request("reviews");
  const chosen = data.items.find(item => item.id === id);
  if (chosen) done = chosen.state !== "review";
  rows = data.items.filter(r => (r.state !== "review") === done);
  $("pending").textContent = "待审核 "+data.pending;
  $("done").textContent = "已审核 "+(data.items.length-data.pending);
  $("pending").setAttribute("aria-pressed", String(!done));
  $("done").setAttribute("aria-pressed", String(done));
  $("queue").replaceChildren(...rows.map((r,i) => {
    const option = node("option",(i+1)+"/"+rows.length+" · "+shortTitle(r.burl));
    option.value = i;
    return option;
  }));
  const target = rows.findIndex(r => id ? r.id === id : r.id !== skip);
  show(Math.max(0,target));
  history.replaceState(null,"",current ? "/review?id="+current.id : "/review");
}
async function save(action) {
  if (!current || saving || !action) return;
  const intervals = [];
  if (action === "partial") {
    for (const row of $("ranges").children) {
      const pair = Array.from(row.querySelectorAll("input"), input => seconds(input.value));
      if (pair.some(n => !Number.isFinite(n)) || pair[1] <= pair[0] || pair[1] > current.bseconds)
        return failure("请检查 B 的起止时间。结束须晚于开始，且不能超过视频时长。");
      intervals.push(pair);
    }
    if (!intervals.length) return failure("请至少添加一段重复时间。");
    const sorted = intervals.slice().sort((a,b)=>a[0]-b[0]);
    if (sorted.some((x,i)=>i && x[0]<sorted[i-1][1])) return failure("请合并相互重叠的区间。");
    const duration = intervals.reduce((sum,[a,b])=>sum+b-a,0);
    if (duration+1e-8>=current.bseconds*.8 &&
        !window.confirm("重复区间占 B 的 "+(duration*100/current.bseconds).toFixed(2)+"%，将按重复视频移出有效库。仍可重新审核。继续保存吗？")) return;
  }
  pause();
  saving = true;
  const id = current.id;
  const body = {id, ref:current.ref, revision:current.revision, action, intervals, note:$("note").value};
  if (action === "reopen") body.note = current.note || "";
  document.querySelectorAll("button,select").forEach(b => {
    if (!b.disabled) {b.dataset.busy = "1"; b.disabled = true;}
  });
  try {
    await request("reviews", body);
    const excluded = action === "partial" && intervals.reduce((sum,[a,b])=>sum+b-a,0)+1e-8>=current.bseconds*.8;
    message("已保存 · "+choices[excluded ? "duplicate" : action]+" · "+shortTitle(current.burl));
    done = false;
    await reload(action === "reopen" ? id : 0,id);
    window.scrollTo(0,0);
  } catch(e) {
    if (done) message(e.message,true);
    else failure(e.message);
  } finally {
    saving = false;
    for (const b of document.querySelectorAll("[data-busy]")) {
      b.disabled = false;
      delete b.dataset.busy;
    }
    $("prev").disabled = position <= 0;
    $("next").disabled = position >= rows.length-1;
    $("queue").disabled = !rows.length;
    $("save").disabled = !verdict;
    ready();
  }
}
function change(index) {
  message("");
  show(index);
  history.replaceState(null,"","/review?id="+current.id);
}
for (const [i,v] of videos.entries()) {
  const side = sides[i];
  v.onloadedmetadata = ready;
  v.onloadeddata = () => { $("msg"+side).hidden = true; ready(); };
  v.onerror = () => { if (v.hasAttribute("src")) noMedia(i); };
  v.onended = pause;
  v.onclick = play;
  $("sound"+side).onclick = () => audio(i);
  $("enlarge"+side).onclick = () => { if (v.readyState) v.requestFullscreen?.(); };
  $("file"+side).onchange = e => {
    if (!e.target.files.length) return;
    pause();
    if (localFiles[i]) URL.revokeObjectURL(localFiles[i]);
    localFiles[i] = URL.createObjectURL(e.target.files[0]);
    assign(i,localFiles[i]);
  };
}
$("pending").onclick = () => {done=false;message("");reload().catch(e=>message(e.message,true));};
$("done").onclick = () => {done=true;message("");reload().catch(e=>message(e.message,true));};
$("queue").onchange = e => change(+e.target.value);
$("prev").onclick = () => change(position-1);
$("next").onclick = () => change(position+1);
$("retry").onclick = () => previews(true);
$("play").onclick = play;
$("b").ontimeupdate = onTick;
$("seek").oninput = e => seek(+e.target.value);
$("shift").onchange = () => {
  autoOffset=false;
  if (span().left >= span().right) $("shift").value=0;
  seek(+$("seek").value);
};
$("speed").onchange = e => videos.forEach(v=>v.playbackRate=+e.target.value);
document.querySelectorAll("[data-verdict]").forEach(b => b.onclick = () => selectAction(b.dataset.verdict));
$("addRange").onclick = () => addInterval();
$("save").onclick = () => save(verdict);
$("reopen").onclick = () => save("reopen");
window.addEventListener("pagehide",pause);
audio(0);
reload(+new URLSearchParams(location.search).get("id")).then(()=>message("")).catch(e=>message(e.message,true));
