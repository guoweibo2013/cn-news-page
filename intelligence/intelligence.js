"use strict";

const state = {
  data: null,
  view: "overview",
  category: "all",
  query: "",
  expanded: new Set(),
};

const SIGNAL_GROUPS = [
  {
    label: "国际局势",
    tone: "red",
    keywords: ["美国", "特朗普", "伊朗", "以色列", "俄罗斯", "乌克兰", "日本", "韩国", "欧盟", "北约", "制裁", "冲突", "军演", "外交"],
  },
  {
    label: "宏观与市场",
    tone: "amber",
    keywords: ["美联储", "央行", "利率", "降息", "加息", "通胀", "黄金", "白银", "原油", "汇率", "美元", "人民币", "债市", "股市"],
  },
  {
    label: "科技与算力",
    tone: "default",
    keywords: ["人工智能", "AI", "芯片", "半导体", "算力", "英伟达", "华为", "微软", "谷歌", "苹果", "量子", "机器人", "大模型"],
  },
  {
    label: "能源与产业",
    tone: "green",
    keywords: ["能源", "电力", "电网", "石油", "天然气", "煤炭", "光伏", "风电", "核电", "锂", "稀土", "汽车", "供应链"],
  },
  {
    label: "公共安全",
    tone: "red",
    keywords: ["地震", "台风", "暴雨", "洪水", "火灾", "爆炸", "事故", "救援", "预警", "疫情", "网络安全", "攻击"],
  },
  {
    label: "公司与资本",
    tone: "default",
    keywords: ["财报", "营收", "利润", "市值", "上市", "并购", "投资", "融资", "订单", "股价", "回购"],
  },
];

const CATEGORY_LABELS = {
  all: "全部来源",
  general: "综合热榜",
  finance: "财经市场",
  tech: "科技产业",
};

const elements = {
  status: document.querySelector("#status-message"),
  overview: document.querySelector("#view-overview"),
  sources: document.querySelector("#view-sources"),
  rss: document.querySelector("#view-rss"),
  search: document.querySelector("#search-input"),
};

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function safeUrl(value) {
  try {
    const url = new URL(value);
    return ["http:", "https:"].includes(url.protocol) ? url.href : "#";
  } catch {
    return "#";
  }
}

function formatTime(value, withDate = true) {
  if (!value) return "时间未知";
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return "时间未知";
  const options = withDate
    ? { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Shanghai" }
    : { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Shanghai" };
  return new Intl.DateTimeFormat("zh-CN", options).format(date);
}

function allSourceItems(data = state.data) {
  if (!data) return [];
  return data.sources.flatMap((source) =>
    source.items.map((item, index) => ({
      ...item,
      source_id: source.id,
      source_name: source.name,
      source_category: source.category,
      rank: index + 1,
    })),
  );
}

function itemMatches(item, query = state.query) {
  const needle = query.trim().toLowerCase();
  if (!needle) return true;
  return `${item.title} ${item.source_name || ""} ${item.summary || ""}`.toLowerCase().includes(needle);
}

function deriveSignals(data = state.data) {
  if (!data) return [];
  const items = allSourceItems(data).filter((item) => itemMatches(item));
  return SIGNAL_GROUPS.map((group) => {
    const matches = items.filter((item) => {
      const haystack = `${item.title}`.toLowerCase();
      return group.keywords.some((keyword) => haystack.includes(keyword.toLowerCase()));
    });
    const titles = [...new Set(matches.map((item) => item.title))];
    const sources = [...new Set(matches.map((item) => item.source_name))];
    return {
      ...group,
      count: titles.length,
      sources,
      examples: matches.slice(0, 3),
      score: titles.length + sources.length * 1.8,
    };
  })
    .filter((group) => group.count > 0)
    .sort((a, b) => b.score - a.score);
}

function rankStories(data = state.data) {
  const items = allSourceItems(data).filter((item) => itemMatches(item));
  const signals = deriveSignals(data);
  const scoreByTitle = new Map();
  for (const signal of signals) {
    for (const example of signal.examples) {
      const key = example.title.toLowerCase();
      const old = scoreByTitle.get(key) || { score: 0, sources: new Set(), item: example };
      old.score += 3;
      old.sources.add(example.source_name);
      scoreByTitle.set(key, old);
    }
  }
  const byTitle = new Map();
  for (const item of items) {
    const key = item.title.toLowerCase();
    const ranked = scoreByTitle.get(key);
    const score = (ranked?.score || 0) + (item.source_category === "finance" ? 2 : 1) + Math.max(0, 8 - item.rank) * 0.15;
    const existing = byTitle.get(key);
    if (!existing || score > existing.score) {
      byTitle.set(key, { item, score, sourceCount: ranked?.sources.size || 1 });
    }
  }
  return [...byTitle.values()]
    .sort((a, b) => b.score - a.score)
    .slice(0, 12)
    .map((entry, index) => ({ ...entry.item, rank: index + 1, signal_source_count: entry.sourceCount }));
}

function renderStats() {
  const data = state.data;
  if (!data) return;
  document.querySelector("#metric-sources").textContent = `${data.stats.sources_ok}/${data.stats.sources_total}`;
  document.querySelector("#metric-hot").textContent = data.stats.hot_items;
  document.querySelector("#metric-rss").textContent = data.stats.rss_items;
  document.querySelector("#metric-signals").textContent = deriveSignals().length;
  document.querySelector("#generated-at").textContent = `生成于 ${formatTime(data.generated_at)}`;
  document.querySelector("#sync-state").textContent = data.stats.sources_ok === data.stats.sources_total ? "来源正常" : "部分降级";
}

function renderOverview() {
  const signals = deriveSignals();
  const stories = rankStories();
  const signalCards = signals
    .slice(0, 6)
    .map((signal) => {
      const names = signal.sources.slice(0, 4).join("、");
      const lead = signal.examples[0]?.title || "";
      return `
        <article class="signal-card" data-tone="${signal.tone}">
          <div class="signal-top">
            <strong>${escapeHtml(signal.label)}</strong>
            <span class="signal-count">${signal.count}</span>
          </div>
          <p>${escapeHtml(lead)}${names ? ` · ${escapeHtml(names)}` : ""}</p>
        </article>`;
    })
    .join("");

  const storyRows = stories
    .map(
      (item) => `
        <div class="story-item">
          <span class="story-rank">${String(item.rank).padStart(2, "0")}</span>
          <div>
            <a href="${escapeHtml(safeUrl(item.url))}" target="_blank" rel="noopener">
              ${escapeHtml(item.title)}
            </a>
            <div><span class="source-chip">${escapeHtml(item.source_name)}</span></div>
          </div>
          <span class="story-meta">${item.signal_source_count > 1 ? `${item.signal_source_count} 源共振` : formatTime(item.published_at, false)}</span>
        </div>`,
    )
    .join("");

  const coveredSources = new Set(stories.map((item) => item.source_name));
  const sourceRows = state.data.sources
    .filter((source) => source.ok)
    .slice(0, 10)
    .map((source) => `
      <div class="story-item">
        <span class="story-rank">●</span>
        <div>
          <strong>${escapeHtml(source.name)}</strong>
          <div class="section-kicker">${escapeHtml(source.group)} · ${source.items.length} 条</div>
        </div>
        <span class="story-meta">${escapeHtml(source.group)}</span>
      </div>`)
    .join("");

  elements.overview.innerHTML = `
    <div class="section-heading">
      <h2>跨源信号</h2>
      <span>依据标题关键词自动归类，不替代事实核验</span>
    </div>
    <div class="signal-grid">
      ${signalCards || '<div class="empty">当前搜索条件下没有匹配信号。</div>'}
    </div>
    <div class="overview-columns">
      <div class="story-panel">
        <div class="section-heading">
          <h2>焦点线索</h2>
          <span>${state.query ? `“${escapeHtml(state.query)}”的匹配结果` : "聚合排序 · 点击查看原始来源"}</span>
        </div>
        <div class="story-list">
          ${storyRows || '<div class="empty">没有匹配的焦点线索。</div>'}
        </div>
      </div>
      <div class="story-panel">
        <div class="section-heading">
          <h2>来源覆盖</h2>
          <span>${coveredSources.size} 个来源进入焦点</span>
        </div>
        <div class="story-list">${sourceRows || '<div class="empty">来源暂不可用。</div>'}</div>
      </div>
    </div>`;
}

function renderCategoryFilters() {
  return Object.entries(CATEGORY_LABELS)
    .map(
      ([key, label]) =>
        `<button class="category-button${state.category === key ? " active" : ""}" type="button" data-category="${key}">${label}</button>`,
    )
    .join("");
}

function renderSourceCard(source) {
  if (!source.ok) {
    return `
      <article class="source-card failed">
        <div class="source-head">
          <div class="source-title">
            <span class="source-icon">${escapeHtml(source.name.slice(0, 1))}</span>
            <div><strong>${escapeHtml(source.name)}</strong><small>${escapeHtml(source.group)}</small></div>
          </div>
          <span class="source-count">暂不可用</span>
        </div>
        <div class="failed-copy">本次快照没有取得该来源的数据，页面不会用推测内容补位。</div>
      </article>`;
  }
  const items = source.items.filter((item) => itemMatches({ ...item, source_name: source.name }));
  const expanded = state.expanded.has(source.id);
  const visible = expanded ? items : items.slice(0, 8);
  const rows = visible
    .map(
      (item, index) => `
        <li>
          <span class="rank">${String(index + 1).padStart(2, "0")}</span>
          <a href="${escapeHtml(safeUrl(item.url))}" target="_blank" rel="noopener">${escapeHtml(item.title)}</a>
        </li>`,
    )
    .join("");
  return `
    <article class="source-card">
      <div class="source-head">
        <div class="source-title">
          <span class="source-icon">${escapeHtml(source.name.slice(0, 1))}</span>
          <div><strong>${escapeHtml(source.name)}</strong><small>${escapeHtml(source.group)}</small></div>
        </div>
        <span class="source-count">${items.length} 条</span>
      </div>
      ${rows ? `<ol class="source-list">${rows}</ol>` : '<div class="empty">当前条件下没有匹配标题。</div>'}
      ${items.length > 8 ? `<button class="more-button" type="button" data-expand="${escapeHtml(source.id)}">${expanded ? "收起" : `展开其余 ${items.length - 8} 条`}</button>` : ""}
    </article>`;
}

function renderSources() {
  const category = state.category;
  const sources = state.data.sources.filter(
    (source) =>
      (category === "all" || source.category === category) &&
      (!state.query || source.items.some((item) => itemMatches({ ...item, source_name: source.name })) || !source.ok),
  );
  elements.sources.innerHTML = `
    <div class="category-filters" role="group" aria-label="来源分类">${renderCategoryFilters()}</div>
    <div class="source-grid">
      ${sources.map(renderSourceCard).join("") || '<div class="empty">当前搜索条件下没有匹配来源。</div>'}
    </div>`;
}

function renderRss() {
  const cards = state.data.feeds
    .map((feed) => {
      const items = feed.items.filter((item) => itemMatches({ ...item, source_name: feed.name }));
      const visible = state.expanded.has(feed.id) ? items : items.slice(0, 10);
      const rows = visible
        .map(
          (item) => `
            <article class="rss-item">
              <a href="${escapeHtml(safeUrl(item.url))}" target="_blank" rel="noopener">${escapeHtml(item.title)}</a>
              ${item.summary ? `<p>${escapeHtml(item.summary)}</p>` : ""}
              <time>${escapeHtml(formatTime(item.published_at))}</time>
            </article>`,
        )
        .join("");
      return `
        <section class="rss-card">
          <div class="source-head">
            <div class="source-title">
              <span class="source-icon">${escapeHtml(feed.name.slice(0, 1))}</span>
              <div><strong>${escapeHtml(feed.name)}</strong><small>RSS / Atom 深度来源</small></div>
            </div>
            <span class="source-count">${items.length} 条</span>
          </div>
          <div class="rss-items">${rows || '<div class="empty">当前条件下没有匹配内容。</div>'}</div>
          ${items.length > 10 ? `<button class="more-button" type="button" data-expand="${escapeHtml(feed.id)}">${state.expanded.has(feed.id) ? "收起" : `展开其余 ${items.length - 10} 条`}</button>` : ""}
        </section>`;
    })
    .join("");
  elements.rss.innerHTML = `<div class="rss-grid">${cards || '<div class="empty">RSS 来源暂不可用。</div>'}</div>`;
}

function renderActiveView() {
  if (!state.data) return;
  elements.overview.hidden = state.view !== "overview";
  elements.sources.hidden = state.view !== "sources";
  elements.rss.hidden = state.view !== "rss";
  document.querySelectorAll(".view-tab").forEach((button) => {
    const active = button.dataset.view === state.view;
    button.classList.toggle("active", active);
    button.setAttribute("aria-selected", String(active));
  });
  if (state.view === "overview") renderOverview();
  if (state.view === "sources") renderSources();
  if (state.view === "rss") renderRss();
}

async function loadData(force = false) {
  elements.status.hidden = false;
  elements.status.classList.remove("error");
  elements.status.innerHTML = '<span class="spinner" aria-hidden="true"></span>正在加载公开情报快照…';
  try {
    const response = await fetch(`./data.json${force ? `?t=${Date.now()}` : ""}`, { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    state.data = await response.json();
    renderStats();
    elements.status.hidden = true;
    renderActiveView();
  } catch (error) {
    elements.status.hidden = false;
    elements.status.classList.add("error");
    elements.status.textContent = `快照读取失败：${error.message}`;
  }
}

document.querySelectorAll(".view-tab").forEach((button) => {
  button.addEventListener("click", () => {
    state.view = button.dataset.view;
    renderActiveView();
  });
});

elements.search.addEventListener("input", () => {
  state.query = elements.search.value.trim();
  renderActiveView();
});

document.querySelector("#refresh-data").addEventListener("click", () => loadData(true));

document.addEventListener("click", (event) => {
  const category = event.target.closest("[data-category]");
  if (category) {
    state.category = category.dataset.category;
    renderSources();
    return;
  }
  const expand = event.target.closest("[data-expand]");
  if (expand) {
    const id = expand.dataset.expand;
    if (state.expanded.has(id)) state.expanded.delete(id);
    else state.expanded.add(id);
    renderActiveView();
  }
});

loadData();
