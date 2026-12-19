// 二次元老婆 · WebUI 面板
// 页面运行在 AstrBot 的受限 iframe 里：只能通过 bridge 调后端接口；
// 没有 allow-modals，所以不用 alert / confirm / prompt，弹窗都是页面自己画的。
// 昵称、角色名这些来自群聊和文件名的文字一律当作文本节点插入，不拼 HTML。

const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
const app = document.getElementById("app");
const modalEl = document.getElementById("modal");
const toastEl = document.getElementById("toast");

const TABS = [
  ["groups", "群数据"],
  ["pool", "图库浏览"],
  ["local", "角色库"],
  ["import", "作品导入"],
  ["settings", "设置"],
];
const SECTIONS = [
  ["wives", "今日老婆"],
  ["gallery", "图鉴"],
  ["rank", "排行"],
  ["usage", "次数与交换"],
  ["cleanup", "清理图鉴"],
];
// 每日次数的类别，与后端 records 的键一致
const USAGE = [
  ["ntr", "牛老婆"],
  ["change", "换老婆"],
  ["reset", "重置机会"],
  ["swap", "交换请求"],
];
const THUMB_BATCH = 24; // 一次请求取多少张缩略图
const THUMB_CACHE_MAX = 800; // 页面里最多留多少张缩略图
const THUMB_RETRY_MS = 60000; // 没取到的缩略图隔多久再试
const state = {
  tab: "groups",
  overview: null,
  failed: "", // 总览没取到时的原因
  gid: null,
  group: null,
  loading: false,
  section: "wives",
  member: null, // 正在看的群友图鉴
  cleanup: null, // 最近一次图鉴清理的预览或结果
  pool: null,
  poolQuery: "",
  local: null,
  localQuery: "",
  gender: "female",
  theme: "auto", // 面板外观：auto=跟随 WebUI，light / dark=固定为日间 / 夜间
  settings: null, // 设置页的内容：分组、配置定义、现在的值
  settingsFailed: "",
  draft: {}, // 设置页里还没保存的修改 {配置键: 值}；文案类是 {配置键: {文案键: 文字}}
  invalid: new Set(), // 填的不是数字的数值配置
  textsOpen: new Set(), // 展开着的文案分组
  busy: false,
};

// ==================== 小工具 ====================

/** 建一个元素。attrs 里 on 开头的是事件；children 里的字符串都是文本节点 */
function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === false || value == null) continue;
    if (key === "class") el.className = value;
    else if (key === "dataset") Object.assign(el.dataset, value);
    else if (key === "style") Object.assign(el.style, value);
    else if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else el.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat(Infinity)) {
    if (child == null || child === false || child === "") continue;
    el.append(child.nodeType ? child : document.createTextNode(String(child)));
  }
  return el;
}

function errorText(error) {
  return (error && error.message) || "请求失败";
}

function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

let toastTimer = 0;
function toast(text, isError = false) {
  toastEl.textContent = text;
  toastEl.className = isError ? "show error" : "show";
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (toastEl.className = ""), isError ? 6000 : 3000);
}

function button(label, onclick, cls = "", attrs = {}) {
  return h("button", { class: `btn ${cls}`.trim(), type: "button", onclick, ...attrs }, label);
}

function secTitle(title, note) {
  return h(
    "div",
    { class: "sec-title" },
    h("h2", null, title),
    note ? h("span", { class: "note" }, note) : null,
  );
}

function pager(page, pages, go) {
  if (pages <= 1) return null;
  return h(
    "div",
    { class: "pager" },
    button("上一页", () => go(page - 1), "small", { disabled: page <= 1 }),
    `第 ${page} / ${pages} 页`,
    button("下一页", () => go(page + 1), "small", { disabled: page >= pages }),
  );
}

/** 收集进度的文字：有图片列表时是「已有 / 总数」，没有时只有已有的数量 */
function progressParts(progress) {
  const percent = progress.total ? (progress.count / progress.total) * 100 : 0;
  const precision = (percent > 0 && percent < 0.1) || (percent > 99.9 && percent < 100) ? 4 : 1;
  return {
    value: progress.total ? `${progress.count} / ${progress.total}` : `${progress.count}`,
    percent,
    note: [
      progress.total ? `${percent.toFixed(precision)}%` : "",
      progress.gone ? `另有 ${progress.gone} 位已不在图库` : "",
    ]
      .filter(Boolean)
      .join("，"),
  };
}

function statCard(label, value, unit, extra) {
  return h(
    "div",
    { class: "stat" },
    h("div", { class: "label" }, label),
    h("div", { class: "value" }, value, unit && h("small", null, unit)),
    extra,
  );
}

/** 一格老婆。badge 是左上角的小标签，mark 是右上角歪着的圆章，extra 放在名字下面 */
function wifeCard(item, { foot = "", badge = "", corner = "", mark = "", cls = "", extra = null } = {}) {
  return h(
    "div",
    { class: `card ${item.gone ? "gone" : ""} ${cls}`.trim() },
    h("div", { class: "thumb", dataset: item.img ? { img: item.img } : null }, item.initial),
    badge && h("span", { class: "badge" }, badge),
    corner && h("span", { class: "badge right" }, corner),
    mark && h("span", { class: "mark" }, mark),
    h(
      "div",
      { class: "body" },
      h("div", { class: "name", title: item.name }, item.name),
      h("div", { class: "source", title: item.source }, item.source || "\u00a0"),
      foot && h("div", { class: "foot", title: foot }, foot),
      extra,
    ),
  );
}

// ==================== 弹窗 ====================

let closeCurrentDialog = null;

/**
 * 打开一个弹窗。build(close) 返回弹窗里的内容；调用 close(结果) 关掉它。
 * 返回的 Promise 在弹窗关掉时给出结果；按 Esc、点弹窗外面相当于 close(undefined)。
 */
function showDialog(build, { wide = false, locked = () => false } = {}) {
  if (closeCurrentDialog) closeCurrentDialog();
  return new Promise((resolve) => {
    const close = (value) => {
      if (closeCurrentDialog !== close) return;
      closeCurrentDialog = null;
      modalEl.replaceChildren();
      app.inert = false;
      resolve(value);
    };
    closeCurrentDialog = close;
    // 弹窗开着的时候，后面的页面不能点、也不能用 Tab 键走到
    app.inert = true;
    const card = h(
      "div",
      { class: wide ? "dialog wide" : "dialog", role: "dialog", "aria-modal": "true" },
      build(close),
    );
    // 正在上传之类的时候不让点外面关掉
    modalEl.onclick = (event) => {
      if (event.target === modalEl && !locked()) close();
    };
    modalEl.onkeydown = (event) => {
      if (event.key === "Escape" && !locked()) close();
    };
    modalEl.replaceChildren(card);
    const first = card.querySelector("input, button");
    if (first && first.focus) first.focus();
  });
}

/** 确认弹窗，返回用户是否点了确认 */
function confirmDialog({ title, lines, confirm = "确认", danger = false }) {
  return showDialog((close) => [
    h("h2", null, title),
    [lines].flat().map((line) => h("p", null, line)),
    h(
      "div",
      { class: "actions" },
      button("取消", () => close(false)),
      button(confirm, () => close(true), danger ? "danger solid" : "primary"),
    ),
  ]).then(Boolean);
}

// ==================== 缩略图 ====================
// 缩略图由后端内嵌在 JSON 里返回（data URI）：iframe 里的 <img> 带不了登录信息。

const thumbCache = new Map(); // 图片标识 -> data URI
const thumbTried = new Map(); // 图片标识 -> 上次没取到的时间
const thumbPending = new Set(); // 正在取的图片标识，页面重画时不重复请求
let thumbRun = 0;

function paintThumbs() {
  for (const el of document.querySelectorAll(".thumb[data-img]")) {
    const uri = thumbCache.get(el.dataset.img);
    if (uri && !el.querySelector("img")) {
      el.replaceChildren(h("img", { src: uri, alt: "" }));
    }
  }
}

async function loadThumbs() {
  const run = ++thumbRun;
  paintThumbs();
  const now = Date.now();
  const wanted = new Set();
  for (const el of document.querySelectorAll(".thumb[data-img]")) {
    const img = el.dataset.img;
    if (thumbCache.has(img) || thumbPending.has(img)) continue;
    if (now - (thumbTried.get(img) || 0) < THUMB_RETRY_MS) continue;
    wanted.add(img);
  }
  const need = [...wanted];
  for (let i = 0; i < need.length; i += THUMB_BATCH) {
    // 页面已经重新画过时，剩下的交给新的一轮
    if (run !== thumbRun) return;
    const batch = need.slice(i, i + THUMB_BATCH).filter((img) => !thumbPending.has(img));
    if (!batch.length) continue;
    for (const img of batch) thumbPending.add(img);
    let found = null;
    try {
      found = (await bridge.apiPost("thumbs", { imgs: batch })).thumbs || {};
    } catch {
      // 这一批没取到：不记成失败，下次重画时再试
    }
    for (const img of batch) {
      thumbPending.delete(img);
      if (!found) continue;
      const uri = found[img];
      if (typeof uri === "string" && uri.startsWith("data:image/")) {
        thumbCache.set(img, uri);
      } else {
        thumbTried.set(img, Date.now());
      }
    }
    if (!found) return;
    while (thumbCache.size > THUMB_CACHE_MAX) {
      thumbCache.delete(thumbCache.keys().next().value);
    }
    paintThumbs();
  }
}

/** 本地图片换过内容或改过名之后，原来的缩略图不能再用 */
function forgetThumbs(names) {
  for (const name of names) {
    thumbCache.delete(name);
    thumbTried.delete(name);
  }
}

// ==================== 取数据 ====================

let groupSeq = 0;
let memberSeq = 0;
let poolSeq = 0;
let localSeq = 0;

async function loadOverview() {
  try {
    state.overview = await bridge.apiGet("overview");
    state.failed = "";
    state.theme = state.overview.theme || "auto";
    applyTheme();
  } catch (error) {
    state.failed = errorText(error);
    render();
    return;
  }
  const groups = state.overview.groups;
  if (!groups.some((group) => group.gid === state.gid)) {
    state.gid = groups.length ? groups[0].gid : null;
    state.group = null;
    state.member = null;
    state.cleanup = null;
  }
  if (state.gid) await loadGroup();
  else render();
}

async function loadGroup() {
  const gid = state.gid;
  const seq = ++groupSeq;
  let data = null;
  try {
    data = await bridge.apiGet("group", { gid });
  } catch (error) {
    toast(errorText(error), true);
  }
  // 等结果的时候又换了群：这份结果不要了
  if (seq !== groupSeq) return;
  state.group = data;
  state.loading = false;
  render();
}

function selectGroup(gid) {
  if (gid === state.gid && state.group) return;
  state.gid = gid;
  state.group = null;
  state.member = null;
  state.cleanup = null;
  state.loading = true;
  render();
  loadGroup();
}

async function loadMember(uid, page = 1) {
  const gid = state.gid;
  const seq = ++memberSeq;
  try {
    const data = await bridge.apiGet("gallery", { gid, uid, page, size: 24 });
    if (seq !== memberSeq || gid !== state.gid) return;
    state.member = data;
  } catch (error) {
    toast(errorText(error), true);
    return;
  }
  render();
}

async function loadPool(page = 1) {
  const seq = ++poolSeq;
  try {
    const data = await bridge.apiGet("pool", { q: state.poolQuery, page, size: 30 });
    if (seq !== poolSeq) return;
    state.pool = data;
  } catch (error) {
    toast(errorText(error), true);
    return;
  }
  render();
}

async function loadLocal(page = 1) {
  const seq = ++localSeq;
  try {
    const data = await bridge.apiGet("local", {
      q: state.localQuery,
      gender: state.gender,
      page,
      size: 30,
    });
    if (seq !== localSeq) return;
    state.local = data;
  } catch (error) {
    toast(errorText(error), true);
    return;
  }
  render();
}

async function refresh() {
  await loadOverview();
  if (state.member) loadMember(state.member.uid, state.member.page);
  // 正在看的那一页就算上次没取到，也重新取
  if (state.pool || state.tab === "pool") loadPool(state.pool ? state.pool.page : 1);
  if (state.local || state.tab === "local") loadLocal(state.local ? state.local.page : 1);
  if (state.settings || state.tab === "settings") loadSettings();
  if (state.tab === "import") pollImport();
}

/** 本地图片变了之后：图片池跟着变，总览、图库浏览和本地图片都重新取 */
async function afterLocalChange() {
  state.pool = null;
  await Promise.all([loadOverview(), loadLocal(state.local ? state.local.page : 1),
                     state.tab === "pool" && loadPool(1)]);
}

/** 执行一个会改数据的操作，然后重新取这个群的数据（失败时也取，页面上可能已经过时） */
async function mutate(endpoint, body, done) {
  if (state.busy) return;
  state.busy = true;
  try {
    toast(done(await bridge.apiPost(endpoint, body)));
  } catch (error) {
    toast(errorText(error), true);
  } finally {
    state.busy = false;
  }
  await loadGroup();
}

async function runCleanup(token) {
  if (state.busy) return;
  const gid = state.gid;
  state.busy = true;
  render();
  let done = false;
  try {
    const result = await bridge.apiPost("cleanup", token ? { gid, token } : { gid });
    if (gid === state.gid) state.cleanup = result;
    done = result.state === "done";
  } catch (error) {
    toast(errorText(error), true);
  } finally {
    state.busy = false;
  }
  if (done) {
    // 图鉴变了：各处的收集数和正在看的群友图鉴都要重新取
    toast("图鉴清理完成");
    state.member = null;
    await loadOverview();
  } else {
    render();
  }
}

// ==================== 画页面 ====================

function render() {
  const views = { groups: groupsView, pool: poolView, local: localView, import: importView, settings: settingsView };
  // 底部的操作条不需要显示时是 null，不能交给 replaceChildren
  app.replaceChildren(
    ...[header(), views[state.tab](), settingsDock()].filter(Boolean),
  );
  loadThumbs();
}

function tabButton(id, label, current, select) {
  return h(
    "button",
    { class: id === current ? "tab active" : "tab", type: "button", onclick: () => select(id) },
    label,
  );
}

function header() {
  const overview = state.overview;
  let meta = "";
  if (overview) {
    const pool = overview.pool;
    meta =
      `今天是 ${overview.today} · ` +
      (pool.characters
        ? `可抽 ${pool.characters} 位角色 · 已有 ${pool.images} 张本地图`
        : "还没有可抽取的角色");
  }
  const selectTab = (id) => {
    state.tab = id;
    render();
    if (id === "pool" && !state.pool) loadPool(1);
    if (id === "local" && !state.local) loadLocal(1);
    if (id === "import") pollImport();
    if (id === "settings" && !state.settings) loadSettings();
  };
  return h(
    "div",
    null,
    h(
      "header",
      { class: "hero" },
      h("span", { class: "kicker" }, "ANIME WIFE"),
      h("h1", { class: "title", "data-text": "二次元老婆" }, "二次元老婆"),
      h("div", { class: "hearts", "aria-hidden": "true" }, h("i"), h("i"), h("i")),
      h("div", { class: "meta" }, meta),
      h(
        "div",
        { class: "tools" },
        themeButton(),
        button("刷新", refresh),
      ),
    ),
    h(
      "nav",
      { class: "tabs" },
      TABS.map(([id, label]) => tabButton(id, label, state.tab, selectTab)),
    ),
  );
}

function groupsView() {
  const overview = state.overview;
  if (!overview) {
    return h(
      "div",
      { class: "empty" },
      state.failed ? `数据获取失败：${state.failed}。请点击右上角的「刷新」重试。` : "加载中…",
    );
  }
  if (!overview.groups.length) {
    return h(
      "div",
      { class: "empty" },
      "暂无任何群的数据。在群内发送「抽老婆」后，该群会显示在此处。",
    );
  }
  const chips = overview.groups.map((group) =>
    h(
      "button",
      {
        class: group.gid === state.gid ? "group active" : "group",
        type: "button",
        onclick: () => selectGroup(group.gid),
      },
      h("b", null, `群 ${group.gid}`),
      h("span", null, `今日 ${group.wives_today} 人 · 图鉴 ${group.collected} 位`),
    ),
  );
  const group = state.group;
  if (!group) {
    return h(
      "div",
      null,
      h("div", { class: "groups" }, chips),
      h(
        "div",
        { class: "empty" },
        state.loading ? "加载中…" : "该群的数据获取失败，请点击右上角的「刷新」重试。",
      ),
    );
  }
  const selectSection = (id) => {
    state.section = id;
    render();
  };
  return h(
    "div",
    null,
    h("div", { class: "groups" }, chips),
    groupStats(group),
    h(
      "div",
      { class: "subbar" },
      h(
        "nav",
        { class: "tabs sub" },
        SECTIONS.map(([id, label]) => tabButton(id, label, state.section, selectSection)),
      ),
      button("删除群数据", () => deleteGroupDialog(group), "small danger", {
        title: `删除群 ${group.gid} 在本插件中的全部数据`,
      }),
    ),
    {
      wives: wivesSection,
      gallery: gallerySection,
      rank: rankSection,
      usage: usageSection,
      cleanup: cleanupSection,
    }[state.section](group),
  );
}

function groupStats(group) {
  const progress = progressParts(group.progress);
  const clashes = new Set(group.wives.filter((w) => w.clash).map((w) => w.key)).size;
  const collectors = group.members.filter((member) => member.collected > 0).length;
  return h(
    "div",
    { class: "stats" },
    statCard(
      "今日抽老婆",
      group.wives.length,
      "人",
      clashes ? h("div", { class: "label" }, `撞老婆 ${clashes} 组`) : null,
    ),
    statCard("全群图鉴", progress.value, "位", [
      group.progress.total
        ? h("div", { class: "bar" }, h("i", { style: { width: `${progress.percent}%` } }))
        : null,
      progress.note ? h("div", { class: "label" }, progress.note) : null,
    ]),
    statCard("有图鉴的成员", collectors, "人"),
    statCard(
      "牛老婆功能",
      h("span", { class: group.ntr_on ? "chip on" : "chip off" }, group.ntr_on ? "已开启" : "已关闭"),
      "",
      h(
        "div",
        { class: "row mt" },
        button(
          group.ntr_on ? "关闭" : "开启",
          () =>
            mutate("ntr", { gid: group.gid, enabled: !group.ntr_on }, (res) =>
              res.ntr_on ? "已开启该群的牛老婆功能" : "已关闭该群的牛老婆功能",
            ),
          "small",
        ),
      ),
    ),
  );
}

// ---------- 今日老婆 ----------

function wivesSection(group) {
  if (!group.wives.length) {
    return h("div", { class: "empty" }, "该群今天尚无人抽老婆。");
  }
  return h(
    "div",
    { class: "grid" },
    group.wives.map((wife) => wifeCard(wife, { foot: wife.owner, mark: wife.clash ? "撞" : "" })),
  );
}

// ---------- 图鉴 ----------

function gallerySection(group) {
  const members = group.members.filter((member) => member.collected > 0);
  if (!members.length) {
    return h("div", { class: "empty" }, "该群暂无图鉴记录。");
  }
  const selected = state.member ? state.member.uid : null;
  const rows = members.map((member) =>
    h(
      "tr",
      {
        class: member.uid === selected ? "clickable selected" : "clickable",
        onclick: () => loadMember(member.uid, 1),
      },
      h("td", null, member.name, h("span", { class: "uid" }, member.uid)),
      h("td", { class: "num" }, member.collected),
      h("td", { class: "num" }, member.ntr_ok),
      h("td", { class: "num" }, member.ntr_lost),
      h("td", { class: "num" }, member.revenge_ok),
    ),
  );
  return h(
    "div",
    null,
    h(
      "div",
      { class: "panel" },
      secTitle("成员", "点击一行查看其图鉴"),
      h(
        "div",
        { class: "scroll" },
        h(
          "table",
          null,
          h(
            "thead",
            null,
            h(
              "tr",
              null,
              h("th", null, "成员"),
              h("th", { class: "num" }, "已收集"),
              h("th", { class: "num" }, "牛到"),
              h("th", { class: "num" }, "被牛"),
              h("th", { class: "num" }, "复仇成功"),
            ),
          ),
          h("tbody", null, rows),
        ),
      ),
    ),
    state.member ? memberPanel(state.member) : null,
  );
}

function memberPanel(member) {
  const progress = progressParts(member.progress);
  return h(
    "div",
    { class: "panel" },
    secTitle(`${member.name} 的图鉴`, "最近解锁的排在前面"),
    h(
      "p",
      { class: "hint" },
      `已收集 ${progress.value} 位`,
      progress.note ? `（${progress.note}）` : "",
    ),
    h(
      "div",
      { class: "grid mt" },
      member.items.map((item) =>
        wifeCard(item, { badge: item.date, foot: item.gone ? "已不在图库" : "" }),
      ),
    ),
    pager(member.page, member.pages, (page) => loadMember(member.uid, page)),
  );
}

// ---------- 排行 ----------

function rankSection(group) {
  return h(
    "div",
    { class: "boards" },
    group.boards.map((board) => {
      const best = board.items.length ? board.items[0].value : 1;
      return h(
        "div",
        { class: "panel board" },
        secTitle(board.title),
        board.items.length
          ? h(
              "ol",
              null,
              board.items.map((entry) =>
                h(
                  "li",
                  { class: entry.rank <= 3 ? `top${entry.rank}` : null },
                  h("span", { class: "no" }, entry.rank),
                  h("span", { class: "who", title: `${entry.name}（${entry.uid}）` }, entry.name),
                  h(
                    "span",
                    { class: "meter" },
                    h("i", { style: { width: `${Math.max(6, (entry.value / best) * 100)}%` } }),
                  ),
                  h("span", { class: "val" }, h("b", null, entry.value), ` ${board.unit}`),
                ),
              ),
            )
          : h("p", { class: "hint" }, "暂无数据"),
        board.total > board.items.length
          ? h("p", { class: "hint mt" }, `共 ${board.total} 人上榜，此处列出前 ${board.items.length} 名`)
          : null,
      );
    }),
  );
}

// ---------- 次数与交换 ----------

function usageSection(group) {
  const gid = group.gid;
  const resetButton = (row, category, label, what) =>
    row[category] > 0 && (category !== "change" || group.limits.change > 0)
      ? button(
          label,
          async () => {
            const ok = await confirmDialog({
              title: label,
              lines: `确认将 ${row.name} 当天的${what}次数清零？清零后其当天可重新使用全部次数。`,
              confirm: "重置",
            });
            if (ok) {
              mutate("reset", { gid, uid: row.uid, category }, () => `已重置 ${row.name} 的${what}次数`);
            }
          },
          "small",
        )
      : null;
  const usageRows = group.usage.map((row) =>
    h(
      "tr",
      null,
      h("td", null, row.name, h("span", { class: "uid" }, row.uid)),
      USAGE.map(([kind]) => {
        const limit = group.limits[kind];
        const label = kind === "change" && limit === -1 ? "不限" : limit;
        return h("td", { class: "num" }, `${row[kind]} / ${label}`);
      }),
      h(
        "td",
        null,
        h(
          "div",
          { class: "row" },
          resetButton(row, "ntr", "重置牛", "牛老婆"),
          resetButton(row, "change", "重置换", "换老婆"),
        ),
      ),
    ),
  );
  const swapRows = group.swaps.map((swap) =>
    h(
      "tr",
      null,
      h("td", null, swap.name, h("span", { class: "uid" }, swap.uid)),
      h("td", null, swap.target_name, h("span", { class: "uid" }, swap.target)),
      h(
        "td",
        null,
        button(
          "取消请求",
          async () => {
            const ok = await confirmDialog({
              title: "取消交换请求",
              lines: `确认取消 ${swap.name} 向 ${swap.target_name} 发起的交换请求？当天发起的请求会返还次数。`,
              confirm: "取消该请求",
              danger: true,
            });
            if (ok) {
              mutate("swap/cancel", { gid, uid: swap.uid }, (res) =>
                res.refunded ? "已取消该交换请求，次数已返还" : "已取消该交换请求",
              );
            }
          },
          "small danger",
        ),
      ),
    ),
  );
  return h(
    "div",
    null,
    h(
      "div",
      { class: "panel" },
      secTitle("当天已用次数", "已用 / 上限"),
      usageRows.length
        ? h(
            "div",
            { class: "scroll" },
            h(
              "table",
              null,
              h(
                "thead",
                null,
                h(
                  "tr",
                  null,
                  h("th", null, "成员"),
                  USAGE.map(([, label]) => h("th", { class: "num" }, label)),
                  h("th", null, "操作"),
                ),
              ),
              h("tbody", null, usageRows),
            ),
          )
        : h("p", { class: "hint" }, "当天尚无人使用牛老婆、换老婆、重置或交换的次数。"),
    ),
    h(
      "div",
      { class: "panel" },
      secTitle("待处理的交换请求"),
      swapRows.length
        ? h(
            "div",
            { class: "scroll" },
            h(
              "table",
              null,
              h(
                "thead",
                null,
                h("tr", null, h("th", null, "发起者"), h("th", null, "交换对象"), h("th", null, "操作")),
              ),
              h("tbody", null, swapRows),
            ),
          )
        : h("p", { class: "hint" }, "当前没有待处理的交换请求。"),
    ),
  );
}

// ---------- 清理图鉴 ----------

function cleanupSection() {
  const result = state.cleanup;
  return h(
    "div",
    { class: "panel" },
    secTitle("清理图鉴"),
    h(
      "p",
      { class: "hint" },
      "角色库发生变化后，图鉴中原有的收藏记录会保留。",
      "先预览待处理的记录，确认后才会执行；执行前自动备份该群的图鉴文件。",
      "规则与群内的管理员指令「清理图鉴」相同。",
    ),
    h(
      "div",
      { class: "row mt" },
      button(
        state.busy ? "正在核对…" : result ? "重新预览" : "预览",
        () => runCleanup(null),
        "primary",
        { disabled: state.busy },
      ),
    ),
    result ? cleanupResult(result) : null,
  );
}

function cleanupResult(result) {
  if (result.state === "empty") {
    return h("p", { class: "notice" }, "该群暂无图鉴记录，无需清理。");
  }
  if (result.state === "clean") {
    return h(
      "p",
      { class: "notice" },
      `该群图鉴的 ${result.total} 条记录均可在图片列表中找到，没有需要清理的旧记录。`,
    );
  }
  const done = result.state === "done";
  const guessed = result.rename.filter((item) => item.guessed);
  const exact = result.rename.filter((item) => !item.guessed);
  const renameList = (items) =>
    h(
      "ul",
      { class: "changes" },
      items.map((item) => h("li", null, `${item.from} → ${item.to}`)),
    );
  const hidden =
    result.rename_total - result.rename.length + (result.remove_total - result.remove.length);
  return h(
    "div",
    null,
    result.state === "changed"
      ? h(
          "p",
          { class: "notice warn" },
          "图鉴或图片列表在预览后发生了变化，本次未执行。请按下方新的预览重新核对。",
        )
      : null,
    h(
      "p",
      { class: "notice" },
      done
        ? `清理完成：已处理 ${result.stale} 条旧记录，涉及 ${result.users} 人。` +
            `清理前的图鉴已备份为数据目录下的 ${result.backup}`
        : `图片列表共 ${result.pool_size} 位角色，该群图鉴的 ${result.total} 条记录中` +
            `有 ${result.stale} 条无法匹配，涉及 ${result.users} 人。`,
    ),
    !done && result.majority
      ? h(
          "p",
          { class: "notice warn" },
          "超过一半的记录无法匹配，请先确认图片列表地址和本地图片配置无误。",
        )
      : null,
    exact.length
      ? [
          h("h3", null, `仅写法不同 ${result.renamed - result.renamed_guess} 条，改为新名称`),
          renameList(exact),
        ]
      : null,
    guessed.length
      ? [
          h(
            "h3",
            null,
            `作品改名 ${result.renamed_guess} 条，按角色名识别，改为新名称（请核对是否为同一角色）`,
          ),
          renameList(guessed),
        ]
      : null,
    result.remove.length
      ? [
          h("h3", null, `删除 ${result.removed} 条，图片列表中已不存在`),
          h(
            "ul",
            { class: "changes" },
            result.remove.map((name) => h("li", null, name)),
          ),
        ]
      : null,
    hidden > 0 ? h("p", { class: "hint" }, `另有 ${hidden} 个角色未在此处列出。`) : null,
    done
      ? null
      : button(
          "确认执行",
          async () => {
            const ok = await confirmDialog({
              title: "清理图鉴",
              lines: [
                `将按上方的预览处理 ${result.stale} 条旧记录。`,
                "执行前会自动备份该群的图鉴文件。",
              ],
              confirm: "执行",
              danger: true,
            });
            if (ok) runCleanup(result.token);
          },
          "danger",
        ),
  );
}

// ---------- 图库浏览 ----------

function searchForm(value, placeholder, search, extra) {
  const input = h("input", {
    type: "search",
    class: "search",
    value,
    placeholder,
    maxlength: 50,
    "aria-label": placeholder,
  });
  return h(
    "form",
    {
      class: "row",
      onsubmit: (event) => {
        event.preventDefault();
        search(input.value.trim());
      },
    },
    input,
    h("button", { class: "btn primary", type: "submit" }, "搜索"),
    value ? button("清除", () => search("")) : null,
    extra,
  );
}

function poolView() {
  const pool = state.pool;
  const form = searchForm(state.poolQuery, "搜索角色名或作品名", (query) => {
    state.poolQuery = query;
    loadPool(1);
  });
  if (!pool) {
    return h("div", null, h("div", { class: "panel" }, form), h("div", { class: "empty" }, "加载中…"));
  }
  let body;
  if (!pool.characters) {
    body = h(
      "div",
      { class: "empty" },
      "请在「作品导入」中添加角色，或在「角色库」核实本地图片。",
    );
  } else if (!pool.items.length) {
    body = h("div", { class: "empty" }, `未找到与「${state.poolQuery}」相关的角色。`);
  } else {
    body = h(
      "div",
      { class: "grid" },
      pool.items.map((item) => wifeCard(item, { corner: !item.count ? "抽中配图" : item.count > 1 ? `${item.count} 张` : "" })),
    );
  }
  return h(
    "div",
    null,
    h(
      "div",
      { class: "panel" },
      secTitle("图库浏览", "当前抽老婆会抽到的角色"),
      form,
      h(
        "p",
        { class: "hint mt" },
        `共 ${pool.characters} 位角色、${pool.images} 张图片，来自 ${pool.sources} 部作品`,
        state.poolQuery ? `；找到 ${pool.matched} 位` : "",
        "。同一角色的多张图片计为一位。",
      ),
    ),
    body,
    pager(pool.page, pool.pages, loadPool),
  );
}

function localView() {
  const page = state.local;
  const counts = page?.counts || {};
  const tabs = [["female","可抽取"], ["unknown","待核实"], ["male","已排除"]];
  const search = searchForm(state.localQuery, "角色、作品、别名或编号", q => {
    state.localQuery = q;
    loadLocal(1);
  });
  return h("div", null,
    h("div", {class:"panel"},
      secTitle("角色库", page ? page.images + " 张本地图片 · " + page.missing + " 位未缓存" : ""),
      page?.archive?.archive_female && h("p", {class:"hint"}, "Bangumi 归档 " +
        (page.archive.archive.match(/\d{4}-\d{2}-\d{2}/)?.[0] || page.archive.archive) +
        " · " + page.archive.archive_female + " 位女角色，另保留已核实的本地角色。"),
      page?.weekly && h("p", {class:"hint"}, page.weekly.enabled
        ? ["每周三 08:00 自动同步（北京时间）", page.weekly.result,
            page.weekly.checked && "上次检查 " + page.weekly.checked,
            page.weekly.next_check && "下次检查 " + page.weekly.next_check].filter(Boolean).join(" · ")
        : "每周自动同步未开启，可在「设置 → Bangumi」中启用。"),
      h("div", {class:"row"}, tabs.map(([id, label]) => button(
        label + " " + (counts[id] || 0), () => {
          state.gender = id;
          state.localQuery = "";
          loadLocal(1);
        }, state.gender === id ? "primary" : ""))),
      h("div", {class:"mt"}, search),
      h("p", {class:"hint mt"}, "每位女角色占一个抽取名额。先等概率抽角色，再从该角色的本地图片中随机选一张。没有本地图时首次抽中才下载缓存。未核实和已排除的条目不参与抽取或图鉴。")),
    !page ? h("div", {class:"empty"}, "加载中…") :
    !page.items.length ? h("div", {class:"empty"}, "没有匹配的角色") :
      h("div", {class:"grid"}, page.items.map(role => {
        const refs = [...role.photos, ...role.covers];
        return wifeCard({name:role.name, source:role.work, initial:role.name[0], img:refs[0]}, {
          corner: refs.length ? refs.length + " 张" : "未缓存",
          foot: role.bgm ? "Bangumi #" + role.bgm : "本地条目",
          extra: button(role.gender === "unknown" ? "核实角色" : "查看资料",
            () => roleDialog(role), "small mt")
        });
      })), page && pager(page.page, page.pages, loadLocal));
}

function roleDialog(role) {
  let saving = false;
  const info = role.info;
  const ids = info.suggestions || [];
  const refs = [...role.photos, ...role.covers];
  showDialog(close => {
    const input = h("input", {class:"search", placeholder:"Bangumi 角色 ID 或链接", maxlength:100});
    const verify = h("input", {type:"checkbox"});
    const file = h("input", {type:"file", accept:"image/*"});
    const note = h("p", {class:"hint", role:"status"});
    const save = async action => {
      if (saving) return;
      saving = true;
      note.textContent = "正在保存…";
      try {
        await action();
        close();
        toast("角色库已更新");
        await afterLocalChange();
      } catch (e) { note.textContent = errorText(e); }
      finally { saving = false; }
    };
    const upload = () => save(async () => {
      const image = file.files[0];
      if (!image || image.size > 20 * 1024 * 1024) throw new Error("请选择不超过 20 MiB 的图片");
      const raw = await new Promise((resolve,reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result.split(",")[1]);
        reader.onerror = reject;
        reader.readAsDataURL(image);
      });
      await bridge.apiPost("art", {key:role.key, image:raw});
    });
    const review = () => save(async () => {
      if (!verify.checked) throw new Error("请先确认角色身份与性别");
      await bridge.apiPost("review", {key:role.key, bgm:input.value.trim(), verified:true});
    });
    return [
      h("h2", null, role.name),
      h("p", {class:"hint"}, [...new Set([role.work, ...role.subjects])].join(" · ")),
      h("div", {class:"role-art"}, refs.map(img =>
        h("div", {class:"thumb", dataset:{img}}, role.name[0]))),
      h("p", null, [info.cn,info.original,info.birthday,role.bgm ? "Bangumi #" + role.bgm : ""].filter(Boolean).join(" · ")),
      info.aliases?.length ? h("p",{class:"hint"},info.aliases.join(" / ")) : null,
      info.summary && h("p",{class:"role-summary"},info.summary),
      role.gender === "unknown" && h("div", null,
        h("p",null,"可填入已核实的角色编号，系统会检查 Bangumi 性别并合并重复条目。留空则仅在本地确认。"),
        ids.length ? h("p", {class:"hint"}, "同名候选编号 " + ids.join("、")) : null,
        input,
        h("p",null,h("label",null,verify," 我已核实以上图片均属于这位女角色"))),
      role.gender === "female" && h("div", null,h("p",null,"追加本地图片，最多 20 MiB"),file),
      note,
      h("div",{class:"actions"},
        button("关闭", () => { if (!saving) close(); }),
        role.gender === "unknown" && button("确认加入", review,"primary"),
        role.gender === "female" && button("上传图片",upload,"primary"))
    ];
  }, {wide:true,locked:()=>saving});
  loadThumbs();
}

let pollTimer;
async function pollImport() {
  clearTimeout(pollTimer);
  try {
    const wasRunning = state.job?.running;
    state.job = await bridge.apiGet("import/progress");
    if (wasRunning && !state.job.running) await afterLocalChange();
    if (state.tab === "import") render();
    if (state.job.running) pollTimer = setTimeout(pollImport, 1800);
  } catch (e) { toast(errorText(e), true); }
}

function importView() {
  const job = state.job || {};
  const input = h("input", {class:"search", value:state.subjectId || "", required:true,
    placeholder:"作品 ID 或 https://bgm.tv/subject/…", maxlength:100,
    oninput: e => { state.subjectId = e.target.value; }});
  const preview = async event => {
    event.preventDefault();
    if (job.running || state.previewing) return;
    state.previewing = true;
    state.preview = null;
    render();
    try {
      state.preview = await bridge.apiGet("subject",{id:input.value.trim()});
    } catch (e) { toast(errorText(e), true); }
    finally { state.previewing = false; render(); }
  };
  const p = state.preview;
  const startJob = async () => {
    if (!await confirmDialog({title:"导入《" + p.title + "》", lines:[
      "将逐一核实 " + p.total + " 个角色。所有已确认的女角色会进入抽取池和图鉴。",
      "已有角色按 Bangumi ID 合并，保留本地多图。导入只更新资料，首次抽中时才下载缺少的角色图。"
    ],confirm:"确认导入"})) return;
    try {
      state.job = await bridge.apiPost("import/start", {id:p.id});
      state.preview = null;
      render();
      await pollImport();
    } catch (e) { toast(errorText(e), true); }
  };
  return h("div",null,
    h("div",{class:"panel"},
      secTitle("从 Bangumi 导入","按作品批量添加"),
      h("form",{class:"row",onsubmit:preview},input,
        h("button",{class:"btn primary",type:"submit",disabled:job.running || state.previewing},
          state.previewing ? "查询中…" : "预览作品")),
      h("p",{class:"hint mt"},"包括主角、配角和闲角。性别未明确的角色暂不加入。优先使用本地图，首次抽到缺图角色时下载并缓存。无图或网络超时时保留抽取结果，先发送文字。")),
    p && h("div",{class:"panel"},
      secTitle(p.title,"#" + p.id),h("p",null,p.original + " · 共 " + p.total + " 个角色待核实"),
      button("导入全部女角色",startJob,"primary",{disabled:job.running || !p.total})),
    job.title && h("div",{class:"panel"},
      secTitle(job.title, job.running ? "正在导入" : job.error ? "已中断" : "处理结束"),
      h("progress",{value:job.done,max:job.total || 1,style:{width:"100%"}}),
      h("p",null,job.done + " / " + job.total + " · 收录或更新 " + job.female + " 位 · 跳过男性 " +
        job.male + " 位 · 性别不明 " + job.unknown + " 位"),
      job.missing?.length ? h("p",{class:"hint"},"未缓存编号 " + job.missing.join("、")) : null,
      job.failed?.length ? h("p",null,"导入失败编号 " + job.failed.join("、") + "。可重复导入重试。") : null,
      job.error && h("p",null,job.error),
      button("刷新进度",pollImport)),
    h("p",{class:"hint mt"},"AGPL-3.0 · ",
      h("a",{href:"https://github.com/niconieryr/astrbot_plugin_bgmwife",target:"_blank",rel:"noopener noreferrer"},"插件源码"),
      " · 角色资料来自 Bangumi"));
}
const RISK_COUNTDOWN = 5;

/**
 * 不能撤销、一次影响一大片数据的操作用的确认弹窗，比普通的确认多两道：
 * 先勾选「我已理解该操作不可恢复」，勾选后倒计时 RISK_COUNTDOWN 秒，确认按钮才能点。
 * 取消勾选会停掉倒计时，再勾选时重新开始。
 *
 * lines 是弹窗里的说明（字符串或元素，空的略过）；label 是确认按钮上的字；
 * run() 在点了确认之后执行，执行期间弹窗关不掉，出错时提示错误。
 * 返回的 Promise 在弹窗关掉时给出「有没有执行过 run」。
 */
function riskDialog({ title, lines, label, run }) {
  let timer = 0;
  let busy = false;
  return showDialog(
    (close) => {
      const check = h("input", { type: "checkbox" });
      const status = h("p", { class: "hint" });
      const confirm = button(label, submit, "danger solid", { disabled: true });
      const cancel = button("取消", () => close());

      function show(left) {
        confirm.disabled = busy || !check.checked || left > 0;
        confirm.textContent = check.checked && left > 0 ? `${label}（${left}）` : label;
        if (!check.checked) status.textContent = `勾选后开始 ${RISK_COUNTDOWN} 秒倒计时。`;
        else if (left > 0) status.textContent = `${left} 秒后可以点击「${label}」。`;
        else status.textContent = `倒计时结束，可以点击「${label}」。`;
      }

      check.addEventListener("change", () => {
        clearInterval(timer);
        if (!check.checked) {
          show(RISK_COUNTDOWN);
          return;
        }
        let left = RISK_COUNTDOWN;
        show(left);
        timer = setInterval(() => {
          left -= 1;
          show(left);
          if (left <= 0) clearInterval(timer);
        }, 1000);
      });

      async function submit() {
        if (busy || confirm.disabled) return;
        busy = true;
        check.disabled = true;
        cancel.disabled = true;
        confirm.disabled = true;
        confirm.textContent = "正在删除…";
        try {
          await run();
        } catch (error) {
          toast(errorText(error), true);
        }
        busy = false;
        close(true);
      }

      show(RISK_COUNTDOWN);
      return [
        h("h2", null, title),
        lines.filter(Boolean).map((line) => (line.nodeType ? line : h("p", null, line))),
        h(
          "div",
          { class: "notice warn risk" },
          h("b", null, "风险提示"),
          h("p", null, "此操作无法撤销。"),
          h("label", null, check, "我已理解该操作不可恢复"),
          status,
        ),
        h("div", { class: "actions" }, cancel, confirm),
      ];
    },
    { locked: () => busy },
  ).then((requested) => {
    clearInterval(timer);
    return Boolean(requested);
  });
}

/** 删除一个群的全部数据 */
async function deleteGroupDialog(group) {
  const gid = group.gid;
  const collectors = group.members.filter((member) => member.collected > 0).length;
  const requested = await riskDialog({
    title: "删除群数据",
    label: "删除群数据",
    lines: [
      `将删除群 ${gid} 在本插件中的全部数据：`,
      h(
        "ul",
        { class: "changes" },
        h("li", null, `今日老婆：${group.wives.length} 人`),
        h("li", null, `图鉴与排行统计：${group.members.length} 位成员，其中 ${collectors} 位有图鉴`),
        h("li", null, "当天的牛老婆、换老婆、重置、交换次数，可复仇的对象，待处理的交换请求"),
        h("li", null, "牛老婆功能的开关状态"),
        h("li", null, "清理图鉴时留下的图鉴备份"),
      ),
      "本地图片、角色库和插件设置不受影响。该群之后再次使用时从空数据开始，" +
        "牛老婆功能恢复为默认的开启状态。",
    ],
    run: async () => {
      const result = await bridge.apiPost("group/delete", { gid, confirm: true });
      if (result.failed.length) {
        toast(
          `群 ${gid} 的数据未能全部删除：${result.failed.length} 个文件删除失败，原因见 AstrBot 日志`,
          true,
        );
      } else {
        toast(`已删除群 ${gid} 的全部数据`);
      }
    },
  });
  if (!requested) return;
  // 这个群多半已经不在列表里了：重新获取总览，由它决定接下来看哪个群
  state.group = null;
  state.member = null;
  state.cleanup = null;
  await loadOverview();
}

// ---------- 外观 ----------
// 日间 / 夜间由右上角的按钮切换，不是插件配置项。没有手动切换过时跟随 WebUI 的亮暗主题。
// 记在服务器上的值：auto=跟随 WebUI，light / dark=固定为日间 / 夜间。

/** WebUI 现在是亮色还是暗色；AstrBot 没有告知时看它写在 <html> 上的 data-theme */
function webuiSkin() {
  const context = bridge && bridge.getContext ? bridge.getContext() : null;
  if (context && typeof context.isDark === "boolean") return context.isDark ? "dark" : "light";
  return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
}

/** 面板现在显示的是日间还是夜间 */
function currentSkin() {
  return state.theme === "light" || state.theme === "dark" ? state.theme : webuiSkin();
}

/** 给 <html> 写上 data-skin，样式表据此选用日间或夜间的配色 */
function applyTheme() {
  document.documentElement.dataset.skin = currentSkin();
}

/** 右上角的日间 / 夜间切换按钮：显示的是点了之后会换成的那一种 */
function themeButton() {
  const target = currentSkin() === "dark" ? "light" : "dark";
  const label = target === "dark" ? "夜间" : "日间";
  return h(
    "button",
    {
      class: "btn theme",
      type: "button",
      title: `切换到${label}外观`,
      "aria-label": `切换到${label}外观`,
      onclick: () => setSkin(target),
    },
    h("i", { class: target === "dark" ? "ico moon" : "ico sun", "aria-hidden": "true" }),
    label,
  );
}

/** 切换日间 / 夜间：立即生效，并记到服务器上，下次打开仍然是它 */
async function setSkin(skin) {
  // 换成的正好是 WebUI 现在的主题时，恢复为跟随 WebUI
  state.theme = skin === webuiSkin() ? "auto" : skin;
  applyTheme();
  render();
  try {
    await bridge.apiPost("theme", { theme: state.theme });
  } catch (error) {
    toast(`外观已切换，但未能保存，刷新页面后会恢复：${errorText(error)}`, true);
  }
}

// ---------- 设置 ----------
// 设置页按后端给的配置定义生成，修改的是插件配置本身。输入时只更新草稿，不重画页面
// （重画会让输入框失去焦点）；未保存的修改数显示在页面底部的操作条中。

let settingsSeq = 0;
let settingsDockEl = null;
let settingsCountEl = null;

async function loadSettings() {
  const seq = ++settingsSeq;
  try {
    const data = await bridge.apiGet("settings");
    if (seq !== settingsSeq) return;
    state.settings = data;
    state.settingsFailed = "";
  } catch (error) {
    if (seq !== settingsSeq) return;
    state.settingsFailed = errorText(error);
  }
  render();
}

function settingValue(key) {
  return key in state.draft ? state.draft[key] : state.settings.values[key];
}

/** 记下一项修改；改回了原来的值就不算修改 */
function setDraft(key, value) {
  if (JSON.stringify(value) === JSON.stringify(state.settings.values[key])) {
    delete state.draft[key];
  } else {
    state.draft[key] = value;
  }
  syncSettingsDock();
}

/** 记下一条文案的修改（文案按组保存，只提交改过的几条） */
function setDraftText(key, sub, value) {
  const group = { ...(state.draft[key] || {}) };
  if (value === state.settings.values[key][sub]) delete group[sub];
  else group[sub] = value;
  if (Object.keys(group).length) state.draft[key] = group;
  else delete state.draft[key];
  syncSettingsDock();
}

function draftCount() {
  const schema = state.settings ? state.settings.schema : {};
  let count = state.invalid.size;
  for (const [key, value] of Object.entries(state.draft)) {
    const isTexts = schema[key] && schema[key].type === "object";
    count += isTexts ? Object.keys(value).length : 1;
  }
  return count;
}

/** 有未保存的修改时，页面底部的操作条 */
function settingsDock() {
  if (state.tab !== "settings" || !state.settings) {
    settingsDockEl = null;
    return null;
  }
  settingsCountEl = h("b", null, "0");
  settingsDockEl = h(
    "div",
    { class: "dock", role: "region", "aria-label": "未保存的修改" },
    h("span", null, "有 ", settingsCountEl, " 项修改尚未保存"),
    button("放弃修改", discardSettings, "small"),
    button("保存", saveSettings, "small primary"),
  );
  syncSettingsDock();
  return settingsDockEl;
}

function syncSettingsDock() {
  if (!settingsDockEl) return;
  const count = draftCount();
  settingsDockEl.hidden = !count;
  settingsCountEl.textContent = String(count);
}

function discardSettings() {
  state.draft = {};
  state.invalid.clear();
  render();
}

async function saveSettings() {
  if (state.busy) return;
  if (state.invalid.size) {
    const [key] = state.invalid;
    toast(`「${state.settings.schema[key].description || key}」需要填写数字`, true);
    return;
  }
  if (!Object.keys(state.draft).length) return;
  state.busy = true;
  try {
    state.settings = await bridge.apiPost("settings/save", { values: state.draft });
    if ("archive_auto_sync" in state.draft) {
      ++localSeq;
      state.local = null;
    }
    state.draft = {};
    toast("设置已保存并生效");
  } catch (error) {
    toast(errorText(error), true);
    return;
  } finally {
    state.busy = false;
  }
  // 每日次数上限等会显示在其他页面，一并重新获取
  await loadOverview();
}

/** 一个配置项的输入控件，按配置定义里的类型选择 */
function settingControl(key, spec) {
  const value = settingValue(key);
  const name = spec.description || key;
  const options = spec.options;
  const labelOf = (option, index) => (spec.labels || [])[index] || option;

  if (spec.type === "bool") {
    const input = h("input", { type: "checkbox", checked: value === true, "aria-label": name });
    input.addEventListener("change", () => setDraft(key, Boolean(input.checked)));
    return h("label", { class: "switch" }, input, h("span"));
  }
  if (spec.type === "string" && options) {
    const select = h(
      "select",
      { "aria-label": name },
      options.map((option, index) =>
        h("option", { value: option, selected: option === value }, labelOf(option, index)),
      ),
    );
    select.addEventListener("change", () => setDraft(key, select.value));
    return select;
  }
  if (spec.type === "list" && options) {
    const picked = new Set(value);
    return options.map((option, index) => {
      const input = h("input", { type: "checkbox", checked: picked.has(option) });
      const chip = h(
        "label",
        { class: picked.has(option) ? "pick-chip on" : "pick-chip" },
        input,
        labelOf(option, index),
      );
      input.addEventListener("change", () => {
        if (input.checked) {
          picked.add(option);
          chip.classList.add("on");
        } else {
          picked.delete(option);
          chip.classList.remove("on");
        }
        setDraft(
          key,
          options.filter((item) => picked.has(item)),
        );
      });
      return chip;
    });
  }
  if (spec.type === "list") {
    const area = h(
      "textarea",
      { rows: 4, placeholder: "每行填写一个", "aria-label": name },
      value.join("\n"),
    );
    area.addEventListener("input", () =>
      setDraft(
        key,
        area.value
          .split(/\r?\n/)
          .map((line) => line.trim())
          .filter(Boolean),
      ),
    );
    return area;
  }
  if (spec.type === "int" || spec.type === "float") {
    const [min, max] = state.settings.ranges[key] || [];
    const input = h("input", {
      type: "number",
      value: String(value),
      min,
      max,
      step: spec.type === "int" ? 1 : 0.01,
      "aria-label": name,
    });
    input.addEventListener("input", () => {
      const raw = input.value.trim();
      const number = Number(raw);
      if (raw === "" || !Number.isFinite(number)) {
        state.invalid.add(key);
        input.classList.add("invalid");
        delete state.draft[key];
        syncSettingsDock();
        return;
      }
      state.invalid.delete(key);
      input.classList.remove("invalid");
      setDraft(key, number);
    });
    return input;
  }
  const input = h("input", {
    type: "text",
    value,
    placeholder: spec.default || "",
    maxlength: 1000,
    "aria-label": name,
  });
  input.addEventListener("input", () => setDraft(key, input.value.trim()));
  return input;
}

function settingRow(spec, fallbackName, control, wide) {
  return h(
    "div",
    { class: wide ? "setting wide" : "setting" },
    h(
      "div",
      null,
      h("div", { class: "label" }, spec.description || fallbackName),
      spec.hint ? h("div", { class: "help" }, spec.hint) : null,
    ),
    h("div", { class: "control" }, control),
  );
}

/** 一组文案（回复文案、提示文案）：条目较多，默认收起 */
function textsBlock(key, spec) {
  const items = Object.entries(spec.items || {});
  const details = h(
    "details",
    { class: "texts", open: state.textsOpen.has(key) },
    h("summary", null, `共 ${items.length} 条文案，点击展开或收起`),
    items.map(([sub, child]) => {
      const drafted = state.draft[key] && sub in state.draft[key];
      const input = h("input", {
        type: "text",
        class: "grow",
        value: drafted ? state.draft[key][sub] : state.settings.values[key][sub],
        placeholder: child.default || "",
        maxlength: 1000,
        "aria-label": child.description || sub,
      });
      input.addEventListener("input", () => setDraftText(key, sub, input.value));
      return settingRow(child, sub, input, true);
    }),
  );
  details.addEventListener("toggle", () => {
    if (details.open) state.textsOpen.add(key);
    else state.textsOpen.delete(key);
  });
  return [spec.hint ? h("p", { class: "hint" }, spec.hint) : null, details];
}

function settingsView() {
  const settings = state.settings;
  if (!settings) {
    return h(
      "div",
      { class: "empty" },
      state.settingsFailed
        ? `设置获取失败：${state.settingsFailed}。请点击右上角的「刷新」重试。`
        : "加载中…",
    );
  }
  return h(
    "div",
    null,
    h(
      "p",
      { class: "notice" },
      "此处修改的是插件配置本身，与 AstrBot 插件配置页中的内容相同。保存后立即生效，无需重载插件。",
    ),
    settings.groups.map((group) =>
      h(
        "div",
        { class: "panel" },
        secTitle(group.title),
        group.keys.map((key) => {
          const spec = settings.schema[key];
          if (!spec) return null;
          if (spec.type === "object") return textsBlock(key, spec);
          // 多选、多行和较长的文字：输入控件单独占一行
          const wide = spec.type === "list" || (spec.type === "string" && !spec.options);
          return settingRow(spec, key, settingControl(key, spec), wide);
        }),
      ),
    ),
  );
}

// ==================== 启动 ====================

async function start() {
  if (!bridge) {
    app.replaceChildren(
      h("p", { class: "hint" }, "该页面需从 AstrBot WebUI 的插件详情页打开。"),
    );
    return;
  }
  await bridge.ready();
  applyTheme();
  // WebUI 切换亮暗主题时，跟随 WebUI 的面板跟着切换，右上角的按钮也要跟着变
  if (bridge.onContext) {
    bridge.onContext(() => {
      applyTheme();
      render();
    });
  }
  await loadOverview();
}

start().catch((error) => {
  app.replaceChildren(h("p", { class: "hint" }, `页面加载失败：${errorText(error)}`));
});
