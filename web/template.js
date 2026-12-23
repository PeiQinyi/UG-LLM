"use strict";

// The workbook is read by the local server. Cell values never become HTML or executable links.
const templateView = (() => {
  const grid = $("sheetGrid"),
    tabs = $("sheetTabs"),
    query = $("sheetSearch");
  let sheets = [],
    index = -1,
    raw = false,
    loading = false;
  const current = () => sheets[index]?.name.split("_")[0] || "01";
  const column = (n) =>
    n < 26 ? String.fromCharCode(65 + n) : column(Math.floor(n / 26) - 1) + column(n % 26);
  const label = (s) => s.name.replace(/^\d+_/, "");
  const isDict = (s) => label(s) === "枚举字典";
  const normalize = (s) =>
    String(s ?? "")
      .normalize("NFKC")
      .toLowerCase()
      .trim();
  const present = (v) => v != null && v !== "";
  const cell = (v) => (present(v) ? esc(v) : '<span class="missing" aria-label="空白">—</span>');
  function fieldTitle(v) {
    const text = String(v ?? "");
    const marker = text.slice(-1);
    if (marker !== "*" && marker !== "☆") return esc(text);
    return (
      esc(text.slice(0, -1)) +
      '<span class="' +
      (marker === "*" ? "required" : "starred") +
      '">' +
      marker +
      "</span>"
    );
  }
  function options(items) {
    return '<div class="enumItems">' + items.map((x) => "<span>" + esc(x) + "</span>").join("") + "</div>";
  }
  function fields(s) {
    const dict = isDict(s);
    return (s.rows[dict ? 1 : 0] || []).map((name, i) => {
      const link = s.lists[i],
        ref = link && sheets.find((x) => x.name === link.sheet);
      const choices = dict
        ? s.rows
            .slice(2)
            .map((row) => row[i])
            .filter(present)
        : ref
          ? ref.rows
              .slice(link.first, link.end)
              .map((row) => row[link.col])
              .filter(present)
          : [];
      return {
        i,
        letter: column(i),
        name,
        key: dict ? "" : s.rows[1]?.[i],
        examples: s.rows.slice(2).map((r) => r[i]),
        choices,
        prompt: link?.prompt,
      };
    });
  }
  function menu(item) {
    if (!item.choices.length) return cell(null);
    return (
      '<details><summary aria-label="' +
      esc(item.name) +
      "的 " +
      item.choices.length +
      ' 个可选值">' +
      item.choices.length +
      " 项</summary>" +
      (item.prompt ? "<p>" + esc(item.prompt) + "</p>" : "") +
      options(item.choices) +
      "</details>"
    );
  }
  function vertical(items, dict) {
    const head = dict ? ["列", "类别", "可选值"] : ["列", "字段名称", "英文键", "样例值", "枚举"];
    const rows = items.map((f) => {
      let html =
        '<tr><td class="letter">' + f.letter + '</td><th scope="row">' + fieldTitle(f.name) + "</th>";
      if (dict) return html + "<td>" + options(f.choices) + "</td></tr>";
      return (
        html +
        '<td class="english">' +
        cell(f.key) +
        '</td><td class="examples">' +
        f.examples.map((v) => "<div>" + cell(v) + "</div>").join("") +
        '</td><td class="enumCell">' +
        menu(f) +
        "</td></tr>"
      );
    });
    const cols = dict
      ? ["colIndex", "colCategory", "colChoices"]
      : ["colIndex", "colName", "colKey", "colSample", "colEnum"];
    return (
      '<table class="fieldsGrid' +
      (dict ? " dictGrid" : "") +
      '"><colgroup>' +
      cols.map((c) => '<col class="' + c + '">').join("") +
      "</colgroup><thead><tr>" +
      head.map((h) => '<th scope="col">' + h + "</th>").join("") +
      "</tr></thead><tbody>" +
      rows.join("") +
      "</tbody></table>"
    );
  }
  function horizontal(items, s) {
    const dict = isDict(s);
    const first = dict ? 1 : 0;
    const sizes = items.map((f) =>
      Math.min(
        326,
        Math.max(
          150,
          Math.ceil(
            Math.max(
              String(f.name || "").length * 11,
              String(f.key || "").length * 7,
              ...f.examples.map((v) => String(v || "").length * 8),
            ),
          ) + 30,
        ),
      ),
    );
    const cols = '<col style="width:46px">' + sizes.map((x) => '<col style="width:' + x + 'px">').join("");
    const header =
      '<tr><th aria-label="行号"></th>' +
      items.map((f) => '<th scope="col">' + f.letter + "</th>").join("") +
      "</tr>";
    const rows = s.rows.slice(first).map((r, i) => {
      const number = i + first + 1;
      const rowClass = i === 0 ? "rawHead" : !dict && i === 1 ? "rawKeys" : "";
      const tag = i === 0 ? "th" : "td";
      return (
        '<tr class="' +
        rowClass +
        '"><th scope="row">' +
        number +
        "</th>" +
        items
          .map((f) => "<" + tag + ">" + (i === 0 ? fieldTitle(r[f.i]) : esc(r[f.i])) + "</" + tag + ">")
          .join("") +
        "</tr>"
      );
    });
    return (
      '<table class="rawGrid" style="width:' +
      sizes.reduce((a, b) => a + b, 46) +
      'px"><colgroup>' +
      cols +
      "</colgroup><thead>" +
      header +
      rows[0] +
      (dict ? "" : rows[1] || "") +
      "</thead><tbody>" +
      rows.slice(dict ? 1 : 2).join("") +
      "</tbody></table>"
    );
  }
  function render() {
    const s = sheets[index];
    if (!s) return;
    const dict = isDict(s),
      q = normalize(query.value),
      all = fields(s);
    const matching = all.filter(
      (f) => !q || [f.name, f.key, ...f.examples, ...f.choices].some((v) => normalize(v).includes(q)),
    );
    $("sheetCount").textContent =
      (q ? matching.length + " / " : "") + all.length + (dict ? " 个类别" : " 个字段");
    $("sheetHint").textContent = raw ? "只读 · 横向滚动查看各列" : dict ? "只读" : "只读 · 原模板样例";
    query.placeholder = dict ? "搜索类别或可选值" : "搜索字段、英文键或样例";
    $("byField").textContent = dict ? "分类列表" : "字段列表";
    $("byField").setAttribute("aria-pressed", String(!raw));
    $("byRow").setAttribute("aria-pressed", String(raw));
    const note =
      dict && s.rows[0]?.[0]
        ? '<details class="dictInfo"><summary>字典说明</summary><p>' + esc(s.rows[0][0]) + "</p></details>"
        : "";
    grid.innerHTML = !matching.length
      ? '<div class="sheetEmpty">本页没有匹配内容。<button type="button" id="clearSheet">清空搜索</button></div>'
      : note + (raw ? horizontal(matching, s) : vertical(matching, dict));
    if ($("clearSheet"))
      $("clearSheet").onclick = () => {
        query.value = "";
        render();
        query.focus();
      };
    grid.scrollTop = 0;
    grid.scrollLeft = 0;
    grid.setAttribute("aria-label", label(s) + (raw ? "原表" : "字段表"));
  }
  function select(i, focus = false) {
    if (!sheets[i]) return;
    if (index !== i) {
      index = i;
      query.value = "";
      Array.from(tabs.children).forEach((b, j) => {
        b.setAttribute("aria-selected", String(i === j));
        b.tabIndex = i === j ? 0 : -1;
      });
      $("sheetPanel").setAttribute("aria-labelledby", "sheet-" + i);
      render();
    }
    if (focus) tabs.children[i].focus();
    tabs.children[i].scrollIntoView({ block: "nearest", inline: "nearest" });
  }
  function move(i) {
    select(i, true);
    history.replaceState(null, "", "#template/" + current());
  }
  async function open() {
    if (loading) return;
    if (!sheets.length) {
      loading = true;
      grid.innerHTML = '<p class="empty">读取模板中…</p>';
      try {
        const result = await api("/api/template");
        sheets = result.sheets;
        tabs.innerHTML = sheets
          .map(
            (s, i) =>
              '<button id="sheet-' +
              i +
              '" role="tab" aria-controls="sheetPanel" title="' +
              esc(s.name) +
              '">' +
              esc(label(s)) +
              "</button>",
          )
          .join("");
        Array.from(tabs.children).forEach((b, i) => (b.onclick = () => move(i)));
      } catch (error) {
        grid.innerHTML =
          '<div class="sheetEmpty">' +
          esc(error.message) +
          ' <button id="retryTemplate">重新读取</button></div>';
        $("retryTemplate").onclick = open;
        return;
      } finally {
        loading = false;
      }
    }
    const code = location.hash.split("/")[1] || "01";
    select(
      Math.max(
        0,
        sheets.findIndex((s) => s.name.split("_")[0] === code),
      ),
    );
  }
  tabs.onkeydown = (e) => {
    const count = sheets.length;
    const targets = {
      ArrowLeft: (index + count - 1) % count,
      ArrowRight: (index + 1) % count,
      Home: 0,
      End: count - 1,
    };
    if (Object.hasOwn(targets, e.key)) {
      e.preventDefault();
      move(targets[e.key]);
    }
  };
  $("byField").onclick = () => {
    raw = false;
    render();
  };
  $("byRow").onclick = () => {
    raw = true;
    render();
  };
  query.oninput = render;
  return { open, current };
})();
