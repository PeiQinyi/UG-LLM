"use strict";

const $ = id => document.getElementById(id);
const labels = {
  pending: "正在查重", clear: "未发现重复", duplicate: "重复视频",
  kept: "人工保留两条", partial: "部分重复",
  review: "疑似转载", unavailable: "无法读取", limited: "依据不足"
};
let fileMode = false;
let target = null;
let busy = false;
let page = 1;
let hostReview = false;
let sequence = 0;
let previousResult = "";
let pollTimer;
const watch = new Set();

function el(tag, text, cls) {
  const item = document.createElement(tag);
  if (cls) item.className = cls;
  if (text) item.textContent = text;
  return item;
}

function action(text, click) {
  const b = el("button", text, "action");
  b.type = "button";
  b.addEventListener("click", click);
  return b;
}

function note(text = "", style = "", link = false) {
  const box = $("notice");
  box.className = style;
  box.textContent = text;
  if (link) {
    const a = el("a", "查看结果");
    a.href = "#results";
    box.append(" ", a);
  }
}

function title(url) {
  if (!url) return "";
  if (url.startsWith("上传文件/")) return url.split("/").at(-1);
  try {
    const u = new URL(url);
    if (u.hostname === "www.bilibili.com") {
      const part = u.searchParams.get("p");
      return u.pathname.split("/").at(-1) + (part ? " · 第 " + part + " 集" : "");
    }
    return u.hostname.replace(/^www\./, "") + u.pathname + u.search;
  } catch { return url; }
}

function source(url, cls, name) {
  const text = name || title(url);
  if (!/^https?:\/\//i.test(url)) return el("span", text, cls);
  const a = el("a", text, cls);
  a.href = url;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  a.title = url;
  return a;
}

function sizeLabel(bytes) {
  return bytes < 1048576 ? Math.ceil(bytes / 1024) + " KB" : (bytes / 1048576).toFixed(1) + " MB";
}

function chooseMode(upload, row = null) {
  if (busy) return;
  fileMode = upload;
  target = row;
  $("linkMode").setAttribute("aria-pressed", String(!upload));
  $("fileMode").setAttribute("aria-pressed", String(upload));
  $("fileField").hidden = !upload;
  $("linkField").hidden = upload;
  $("target").hidden = !row;
  $("nameField").hidden = !!row;
  $("source").textContent = row ? "补查 · " + title(row.url) : "";
  $("file").value = "";
  showFile();
  setBusy(false);
  note();
}

function showFile() {
  const file = $("file").files[0];
  $("filename").textContent = file ? file.name : "选择视频文件";
  $("filesize").textContent = file ? sizeLabel(file.size) + " · 点击更换" : "MP4、MOV、MKV 等，最大 2 GB";
  note();
}

function setBusy(value) {
  busy = value;
  for (const id of ["linkMode", "fileMode", "file", "url", "name", "submit", "cancel"]) {
    $(id).disabled = value;
  }
  $("submit").querySelector("span").textContent = value
    ? (fileMode ? "正在上传…" : "正在登记…")
    : (fileMode ? (target ? "上传并补查" : "上传并查重") : "查重并提交");
  $("progress").hidden = !value || !fileMode;
  $("progress").value = 0;
  document.querySelectorAll("#history button").forEach(b => b.disabled = value);
}

function offerUpload(row) {
  if (busy) return;
  chooseMode(true, row);
  $("entry").scrollIntoView({block: "nearest"});
  $("file").click();
}

function renderRow(row) {
  const li = el("li", "", "record " + row.state);
  const top = el("div", "", "row");
  const heading = source(row.url, "video", row.title || (row.url.startsWith("上传文件/") ? row.filename : null));
  const flag = row.quick===1 ? "已有同名同时长视频" :
    row.quick===3 ? "前 30% 音画一致，判定重复" :
    row.state==="pending" && row.detail?.startsWith("首条") ? "准备入库" : row.manual === "duplicate" ? "已确认重复" :
    row.manual === "defer" ? "暂不处理" : labels[row.state];
  top.append(heading, el("span", flag || "待核对", "badge"));
  const date = row.submitted_at ? row.submitted_at.slice(0, 16).replace("T", " ") : "原有视频";
  const meta = [date];
  if (row.seconds) {
    const time = Math.round(row.seconds);
    meta.push(Math.floor(time / 60) + ":" + String(time % 60).padStart(2, "0"));
  }
  if (row.name) meta.push(row.name);
  li.append(top, el("p", meta.join("  ·  "), "meta"));
  if (row.filename && !row.url.startsWith("上传文件/")) {
    li.append(el("p", "补传文件 · " + row.filename, "meta"));
  }
  if (row.state === "unavailable") {
    const reason = row.detail || "未能读取视频。";
    const text = row.url.startsWith("上传文件/") || row.filename
      ? "文件无法读取，请重新上传完整视频。"
      : reason.replace(/，请(?:老师)?用(?:本地|完整视频)文件补查。/g, "。") + "可以上传视频文件补查。";
    li.append(el("p", text, "reason"));
    const b = action("上传视频补查", () => offerUpload(row));
    b.disabled = busy;
    li.append(b);
  } else if (row.state === "duplicate" || row.state === "review") {
    const match = el("p", row.state === "review" ? "疑似匹配 " : "匹配记录 ", "match");
    match.append(row.related ? source(row.related, "other") : "库中其他视频");
    li.append(match);
    const metrics = /画面匹配 (\d+%)，音轨相关度 ([\d.]+)，/.exec(row.detail || "");
    if (metrics) {
      const m = el("div", "", "metrics");
      m.append(el("span", "画面匹配 " + metrics[1]), el("span", "音轨相关度 " + metrics[2]));
      li.append(m);
    }
    if (row.state === "review") {
      const difference = metrics && Number(metrics[2]) < 0.45
        ? "画面相似，音轨未匹配。已保留两条记录。" : "尚未确认重复，已保留两条记录。";
      li.append(el("p", difference, "reason"));
    } else {
      li.append(el("p", row.quick===3 ? "已提前停止下载，后续内容未核对。" : "已归入转载明细，主表只保留首次登记。", "reason"));
    }
    if (row.detail) {
      const detail = el("details");
      detail.append(el("summary", "比对依据"), el("p", row.detail));
      li.append(detail);
    }
  } else if (row.state === "limited") {
    li.append(el("p", row.detail, "reason"));
  } else if (row.state === "pending") {
    li.append(el("p", row.detail || "比对完成后自动更新。", "reason"));
  } else if (row.state === "partial") {
    li.append(el("p", "保留新增内容，重复区间已记录。", "reason"));
  }
  if (hostReview && row.state==="duplicate") {
    const link=el("a",[1,3].includes(row.quick)?"去资源库选择仍然入库或复查":"去资源库选择仍然入库","action review-action");
    link.href="/library?id="+row.id+"#excluded";li.append(link);
  }
  if (hostReview && ![1,3].includes(row.quick) && !["pending","unavailable"].includes(row.state)
      && (row.state === "review" || row.state === "duplicate" || row.manual)) {
    const link = el("a", row.state === "review" ? "对比审核" : "查看审核结论", "action review-action");
    link.href = "/review?id=" + row.id;
    li.append(link);
  }
  return li;
}

async function loadResults(requested = page) {
  const n = ++sequence;
  clearTimeout(pollTimer);
  $("refresh").disabled = true;
  let next = 15000;
  try {
    const r = await fetch("/api/results?page=" + requested, {cache: "no-store", signal: AbortSignal.timeout(12000)});
    if (!r.ok) throw new Error();
    const data = await r.json();
    if (n !== sequence) return;
    page = data.page;
    const pending = data.items.some(item => item.state === "pending");
    next = pending ? 2500 : 15000;
    $("total").textContent = String(data.total);
    hostReview = data.local;
    $("libraryLink").hidden = !hostReview;
    $("reviewLink").hidden = !hostReview;
    $("reviewLink").textContent = "待人工审核 " + data.reviews;
    $("state").hidden = !!data.total;
    $("state").textContent = data.total ? "" : "暂无提交记录";
    const serial = JSON.stringify(data.items);
    if (serial !== previousResult) {
      $("history").replaceChildren(...data.items.map(renderRow));
      previousResult = serial;
    }
    $("pages").hidden = data.pages <= 1;
    $("previous").disabled = page === 1;
    $("next").disabled = page === data.pages;
    $("position").textContent = page + " / " + data.pages;
    for (const item of data.items) {
      if (watch.has(item.ticket) && item.state !== "pending") {
        watch.delete(item.ticket);
        if(item.quick===1 && !busy)note("已有相同标题和时长的视频，无需重复登记。","warning",true);
        if(item.quick===3 && !busy)note("前 30% 音画一致，已判为重复并停止下载。","warning",true);
        if (item.state === "unavailable" && !busy && !target) {
          note("读取失败，可以上传视频文件补查。", "warning", true);
        }
      }
    }
  } catch {
    if (n !== sequence) return;
    $("state").hidden = false;
    $("state").textContent = "暂时无法获取结果，正在重连…";
    next = 5000;
  } finally {
    if (n === sequence) {
      $("refresh").disabled = false;
      pollTimer = setTimeout(() => loadResults(), next);
    }
  }
}

function upload(file, row) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/uploads");
    xhr.responseType = "json";
    xhr.setRequestHeader("X-File-Name", encodeURIComponent(file.name));
    if (row) xhr.setRequestHeader("X-Check-Ticket", row.ticket);
    else xhr.setRequestHeader("X-Student-Name", encodeURIComponent($("name").value.trim()));
    xhr.upload.onprogress = event => {
      if (!event.lengthComputable) return;
      const percent = Math.round(event.loaded * 100 / event.total);
      $("progress").value = percent;
      $("submit").querySelector("span").textContent = percent === 100 ? "正在保存…" : "上传中 " + percent + "%";
    };
    xhr.onload = () => {
      if (xhr.status === 201 && xhr.response?.ticket) resolve(xhr.response);
      else reject(new Error(xhr.response?.error || "未能上传，请重新选择视频。"));
    };
    xhr.onerror = () => reject(new Error("上传未完成，请检查网络或重新选择视频。"));
    xhr.send(file);
  });
}

$("linkMode").onclick = () => chooseMode(false);
$("fileMode").onclick = () => chooseMode(true);
$("cancel").onclick = () => chooseMode(false);
$("file").onchange = showFile;
$("url").oninput = () => note();
$("refresh").onclick = () => loadResults();
$("previous").onclick = () => loadResults(page - 1);
$("next").onclick = () => loadResults(page + 1);
$("entry").addEventListener("submit", async event => {
  event.preventDefault();
  if (busy) return;
  const file = $("file").files[0];
  if (fileMode && (!file || !file.size || file.size > 2147483648)) {
    note("请选择不超过 2 GB 的视频文件。", "error");
    return;
  }
  const link = $("url").value.trim();
  if (!fileMode && !link) {
    note("请粘贴视频链接。", "error");
    $("url").focus();
    return;
  }
  const oldPage = page;
  const attached = !!target;
  note();
  setBusy(true);
  try {
    let data;
    if (fileMode) {
      data = await upload(file, target);
    } else {
      const r = await fetch("/api/links", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({url: link, name: $("name").value.trim()}),
        signal: AbortSignal.timeout(20000)
      });
      data = await r.json();
      if (!r.ok) throw new Error(data.error || "链接登记失败。");
    }
    if (data.ticket) watch.add(data.ticket);
    if (data.added === false) {
      note("已有这条链接，无需重复登记。", "warning", true);
    } else {
      if (!fileMode) $("url").value = "";
      setBusy(false);
      chooseMode(fileMode && !attached);
      note(attached ? "补传成功，正在重新查重。" : "提交成功，正在查重。", "success", true);
    }
    await loadResults(attached ? oldPage : 1);
  } catch (err) {
    note(err instanceof TypeError || err.name === "TimeoutError" ? "未收到提交结果，请刷新后查看。" : err.message, "error");
    if (!fileMode) $("notice").append(" ", action("上传视频文件", () => chooseMode(true)));
  } finally {
    setBusy(false);
  }
});
loadResults();
window.addEventListener("pageshow", event => { if (event.persisted) loadResults(); });
