"use strict";

// Each video supplies one full transcript. Only the time cursor changes during playback.
const speechView = (() => {
  const box = $("speech"),
    search = $("phraseQuery");
  let rows = [],
    buttons = [],
    active = -1,
    anchor = -1,
    following = true,
    full = false;
  let hits = [],
    hit = -1,
    time = 0;
  const rowText = (s) => s.text + (s.alignment === "uncertain" ? "（时间待核）" : "");
  function load(speech) {
    rows = speech;
    active = anchor = hit = -1;
    time = 0;
    hits = [];
    search.value = "";
    $("asrTxt").href = url("transcript", { type: "txt" });
    $("asrSrt").href = url("transcript", { type: "srt" });
    $("speechCount").textContent = rows.length + " 句";
    box.innerHTML =
      rows
        .map(
          (s, i) =>
            '<button class="line" data-phrase="' +
            i +
            '"><time>' +
            stamp(s.start, true) +
            "</time><span>" +
            esc(rowText(s)) +
            "</span></button>",
        )
        .join("") || '<p class="empty">本视频没有可用的语音转写。</p>';
    buttons = Array.from(box.querySelectorAll(".line"));
    box.scrollTop = 0;
    sync(0, true);
    updateSearch();
    follow(true);
  }

  function locate(t) {
    let lo = 0,
      hi = rows.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (rows[mid].start <= t) lo = mid + 1;
      else hi = mid;
    }
    return lo - 1;
  }

  function center(i) {
    const el = buttons[i];
    if (!el || box.clientHeight === 0) return;
    box.scrollTop = el.offsetTop - (box.clientHeight - el.offsetHeight) * 0.42;
  }

  function follow(on) {
    following = on;
    const b = $("followSpeech");
    b.setAttribute("aria-pressed", String(on));
    b.textContent = on ? "跟随播放" : "恢复跟随";
    b.title = on ? "手动滚动可暂停跟随" : "回到当前语句并继续跟随";
    if (on) center(anchor);
  }

  function sync(t, force = false) {
    time = t;
    const i = locate(t);
    const now = i >= 0 && t < rows[i].end ? i : -1;
    // In a gap keep nearby context in view without pretending speech is playing.
    const focus =
      now >= 0 ? now : i < 0 || (i + 1 < rows.length && rows[i + 1].start - t < t - rows[i].end) ? i + 1 : i;
    if (!force && active === now && anchor === focus) return;
    if (buttons[active]) {
      buttons[active].classList.remove("active");
      buttons[active].removeAttribute("aria-current");
    }
    active = now;
    anchor = focus;
    if (buttons[active]) {
      buttons[active].classList.add("active");
      buttons[active].setAttribute("aria-current", "true");
    }
    if (following) center(anchor);
    const row = rows[now],
      next = rows[i + 1];
    $("phraseRange").textContent = row ? stamp(row.start, true) + " – " + stamp(row.end, true) : "";
    $("phraseText").textContent = row
      ? rowText(row)
      : next
        ? "这段没有转写，下一句在 " + stamp(next.start, true) + "。"
        : "这段没有转写。";
    $("phraseText").classList.toggle("gap", !row);
    $("asrPosition").textContent = row
      ? "第 " + (now + 1) + " / " + rows.length + " 句"
      : next
        ? "下一句 " + stamp(next.start, true)
        : "暂无讲解";
    $("prevPhrase").disabled = i < 0 || (i === 0 && now === 0);
    $("nextPhrase").disabled = !next;
    $("relisten").disabled = !row;
  }

  function jump(i, clip = false) {
    const row = rows[i];
    if (!row) return;
    follow(true);
    playAt(row.start, clip ? row.end : null);
    sync(row.start, true);
  }
  function step(dir) {
    const i = locate(time);
    jump(dir > 0 ? i + 1 : i - (active >= 0 ? 1 : 0));
  }
  function layout(isFull) {
    const changed = full !== isFull;
    full = isFull;
    $("speechTitle").textContent = full ? "全文转写" : "同步讲解";
    if (changed) {
      if (!full && search.value) {
        search.value = "";
        find();
      }
      follow(true);
    }
    requestAnimationFrame(() => {
      if (following) center(anchor);
    });
  }

  function updateSearch() {
    $("matchCount").textContent = search.value.trim()
      ? hits.length
        ? hit + 1 + " / " + hits.length
        : "无匹配"
      : "";
    $("prevMatch").disabled = $("nextMatch").disabled = !hits.length;
  }
  function moveMatch(delta) {
    if (!hits.length) return;
    buttons[hits[hit]]?.classList.remove("searchFocus");
    hit = (hit + delta + hits.length) % hits.length;
    const i = hits[hit];
    buttons[i].classList.add("searchFocus");
    follow(false);
    center(i);
    updateSearch();
  }
  function find() {
    for (const i of hits) {
      buttons[i].querySelector("span").textContent = rowText(rows[i]);
      buttons[i].classList.remove("searchFocus");
    }
    hits = [];
    hit = -1;
    const q = search.value.trim();
    if (!q) {
      updateSearch();
      follow(true);
      return;
    }
    const lower = q.toLowerCase();
    rows.forEach((row, i) => {
      const text = rowText(row),
        hay = text.toLowerCase();
      let at = hay.indexOf(lower);
      if (at < 0) return;
      hits.push(i);
      const span = buttons[i].querySelector("span");
      span.replaceChildren();
      let pos = 0;
      while (at >= 0) {
        const mark = document.createElement("mark");
        mark.textContent = text.slice(at, at + q.length);
        span.append(text.slice(pos, at), mark);
        pos = at + q.length;
        at = hay.indexOf(lower, pos);
      }
      span.append(text.slice(pos));
    });
    if (hits.length) moveMatch(1);
    else updateSearch();
  }

  box.onclick = (e) => {
    const button = e.target.closest("[data-phrase]");
    if (button) jump(+button.dataset.phrase, !full && video.paused);
  };
  const hold = () => {
    if (following) follow(false);
  };
  for (const event of ["wheel", "touchmove"]) box.addEventListener(event, hold, { passive: true });
  box.addEventListener("pointerdown", (e) => {
    if (e.target === box) hold();
  });
  box.addEventListener("keydown", (e) => {
    if (["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", "Tab"].includes(e.key)) hold();
  });
  new ResizeObserver(() => {
    if (following) center(anchor);
  }).observe(box);
  $("followSpeech").onclick = () => follow(!following);
  $("fromStart").onclick = () => {
    follow(true);
    playAt(0);
  };
  $("prevPhrase").onclick = () => step(-1);
  $("nextPhrase").onclick = () => step(1);
  $("relisten").onclick = () => jump(active, true);
  $("prevMatch").onclick = () => moveMatch(-1);
  $("nextMatch").onclick = () => moveMatch(1);
  search.oninput = find;
  search.onkeydown = (e) => {
    if (!e.isComposing && e.key === "Enter") {
      e.preventDefault();
      moveMatch(e.shiftKey ? -1 : 1);
    }
  };
  return { load, sync, follow, step, layout };
})();
