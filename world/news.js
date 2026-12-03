const state = {
  region: "all",
  hours: 24,
  query: "",
  data: null,
  social: null,
  socialPlatform: "all",
  orderedClusters: [],
  visible: 6,
  requestId: 0,
  loading: false,
};

const STATIC_DATA_MODE = document.body.dataset.dataMode === "static";
let staticNewsSnapshot = null;

const sourceNamesZh = {
  "NPR World": "美国国家公共电台",
  "UN News": "联合国新闻",
  "CBS World": "CBS 国际新闻",
  "France 24 Europe": "法国24台·欧洲",
  "France 24 Middle East": "法国24台·中东",
  "France 24 Africa": "法国24台·非洲",
  "France 24 Asia-Pacific": "法国24台·亚太",
  "France 24 Americas": "法国24台·美洲",
  AllAfrica: "全非网",
  "The Korea Herald": "韩国先驱报",
  "Hacker News": "Hacker News",
  Lemmy: "Lemmy",
};

const translationMemory = new Map();
let translationFailures = 0;

try {
  const savedTranslations = JSON.parse(
    window.localStorage.getItem("cn-news-world-translations-v1") || "{}",
  );
  Object.entries(savedTranslations).forEach(([source, translated]) => {
    translationMemory.set(source, translated);
  });
} catch {
  // Local translation cache is optional.
}

const regionLabels = {
  Global: "全球",
  Europe: "欧洲",
  "Middle East": "中东",
  Americas: "美洲",
  Africa: "非洲",
  "Asia-Pacific": "亚太",
};

const searchInput = document.querySelector("#news-search");
const refreshButton = document.querySelector("#refresh-button");
const newsList = document.querySelector("#news-list");
const leadStory = document.querySelector("#lead-story");
const emptyState = document.querySelector("#empty-state");
const loadMoreButton = document.querySelector("#load-more");
const resultsCount = document.querySelector("#results-count");
const syncIndicator = document.querySelector("#sync-indicator");
const globalStatus = document.querySelector("#global-status");
const globalStatusText = document.querySelector("#global-status-text");
const connectionBanner = document.querySelector("#connection-banner");
const connectionMessage = document.querySelector("#connection-message");
const toast = document.querySelector("#toast");

let searchTimer;
let toastTimer;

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

function safeColor(value) {
  return /^#[0-9a-f]{6}$/i.test(value || "") ? value : "#6d6e65";
}

function sourceNameZh(name) {
  return sourceNamesZh[name] || name;
}

function translatedTitle(item) {
  return item.title_zh || item.title;
}

function translatedSummary(item) {
  return item.summary_zh || item.summary || "暂无摘要，请打开原始来源查看完整报道。";
}

async function translateTexts(texts) {
  const unique = [...new Set(texts.filter(Boolean).map((text) => String(text).trim()))];
  const missing = unique.filter((text) => !translationMemory.has(text));
  if (!unique.length) return {};

  if (missing.length) {
    if (STATIC_DATA_MODE) {
      let cursor = 0;
      const worker = async () => {
        while (cursor < missing.length) {
          const text = missing[cursor];
          cursor += 1;
          try {
            const query = new URLSearchParams({ q: text, langpair: "en|zh-CN" });
            const response = await fetch(
              `https://api.mymemory.translated.net/get?${query.toString()}`,
              { cache: "no-store" },
            );
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            const payload = await response.json();
            const translated = payload?.responseData?.translatedText;
            if (payload?.responseStatus === 200 && translated) {
              translationMemory.set(text, translated);
            }
          } catch {
            // Counted after all workers finish.
          }
        }
      };
      await Promise.all(Array.from({ length: Math.min(4, missing.length) }, worker));
      missing.forEach((text) => {
        if (!translationMemory.has(text)) translationFailures += 1;
      });
      try {
        window.localStorage.setItem(
          "cn-news-world-translations-v1",
          JSON.stringify(Object.fromEntries(translationMemory)),
        );
      } catch {
        // Storage can be unavailable in private browsing.
      }
    } else {
      try {
        const response = await fetch("/api/translate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ texts: missing.slice(0, 32) }),
          cache: "no-store",
        });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const payload = await response.json();
        Object.entries(payload.translations || {}).forEach(([source, translated]) => {
          translationMemory.set(source, translated);
        });
        if (payload.failed) translationFailures += Number(payload.failed);
      } catch {
        translationFailures += missing.length;
      }
    }
  }

  return Object.fromEntries(
    unique
      .filter((text) => translationMemory.has(text))
      .map((text) => [text, translationMemory.get(text)]),
  );
}

function filterStaticSnapshot(snapshot) {
  const cutoff = Date.now() - state.hours * 3600 * 1000;
  const needle = state.query.trim().toLowerCase();
  const filtered = [];
  const regionCounts = {
    Global: 0,
    Europe: 0,
    "Middle East": 0,
    Americas: 0,
    Africa: 0,
    "Asia-Pacific": 0,
  };

  for (const cluster of snapshot.clusters || []) {
    const timeQueryArticles = [];
    const matchingArticles = [];
    for (const article of cluster.articles || []) {
      const published = new Date(article.published).getTime();
      if (!Number.isFinite(published) || published < cutoff) continue;
      const haystack = `${article.title} ${article.summary}`.toLowerCase();
      if (needle && !haystack.includes(needle)) continue;
      timeQueryArticles.push(article);
      if (state.region === "all" || article.region === state.region) {
        matchingArticles.push(article);
      }
    }
    if (timeQueryArticles.length) {
      const counts = {};
      timeQueryArticles.forEach((article) => {
        counts[article.region] = (counts[article.region] || 0) + 1;
      });
      const leadRegion = Object.entries(counts).sort((a, b) => b[1] - a[1])[0]?.[0];
      if (leadRegion && regionCounts[leadRegion] !== undefined) {
        regionCounts[leadRegion] += 1;
      }
    }
    if (!matchingArticles.length) continue;
    const item = { ...cluster, articles: matchingArticles };
    item.sources = [...new Set(matchingArticles.map((article) => article.source_name))];
    item.source_count = item.sources.length;
    filtered.push(item);
  }

  filtered.sort(
    (a, b) =>
      b.source_count - a.source_count ||
      b.score - a.score ||
      new Date(b.published) - new Date(a.published),
  );
  return {
    ...snapshot,
    clusters: filtered,
    clusters_total: filtered.length,
    region_counts: regionCounts,
  };
}

async function loadStaticNews() {
  if (!staticNewsSnapshot) {
    const response = await fetch("./world-data.json", { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    staticNewsSnapshot = await response.json();
  }
  return filterStaticSnapshot(staticNewsSnapshot);
}

async function enrichNewsTranslations(data) {
  const sourceClusters = Array.isArray(data.clusters) ? data.clusters : [];
  const ordered = data.orderedClusters || diversifyClusters(sourceClusters);
  const visible = ordered.slice(0, state.visible + 1);
  const ribbon = ordered.slice(0, 9);
  const texts = [
    ...visible.map((cluster) => cluster.title),
    ...visible.map((cluster) => cluster.summary),
    ...ribbon.map((cluster) => cluster.title),
  ];
  const translations = await translateTexts(texts);
  ordered.forEach((cluster) => {
    if (translations[cluster.title]) cluster.title_zh = translations[cluster.title];
    if (translations[cluster.summary]) cluster.summary_zh = translations[cluster.summary];
  });
  data.orderedClusters = ordered;
  updateTranslationStatus();
}

function updateTranslationStatus() {
  const chip = document.querySelector("#translation-status");
  if (!chip) return;
  chip.textContent = translationFailures ? "部分内容为原文" : "已翻译为中文";
  chip.classList.toggle("failed", translationFailures > 0);
}

function formatClock(date = new Date()) {
  return new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(date);
}

function formatShortTime(dateString) {
  const date = new Date(dateString);
  if (Number.isNaN(date.getTime())) return "--:--";
  return new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(date);
}

function relativeTime(dateString) {
  const time = new Date(dateString).getTime();
  if (Number.isNaN(time)) return "时间未知";
  const minutes = Math.max(0, Math.round((Date.now() - time) / 60000));
  if (minutes < 2) return "刚刚";
  if (minutes < 60) return `${minutes} 分钟前`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} 小时前`;
  const days = Math.round(hours / 24);
  return `${days} 天前`;
}

function showToast(message) {
  window.clearTimeout(toastTimer);
  toast.textContent = message;
  toast.classList.add("visible");
  toastTimer = window.setTimeout(() => toast.classList.remove("visible"), 1800);
}

function setLoading(isLoading) {
  state.loading = isLoading;
  refreshButton.classList.toggle("loading", isLoading);
  refreshButton.disabled = isLoading;
  syncIndicator.classList.toggle("loading", isLoading);
  syncIndicator.innerHTML = `<i></i>${isLoading ? "同步中" : "已同步"}`;
}

function updateConnection(message = "", visible = false) {
  connectionBanner.hidden = !visible;
  connectionMessage.textContent = message;
}

async function fetchNews({ force = false, quiet = false } = {}) {
  if (state.loading) return;
  state.requestId += 1;
  const requestId = state.requestId;
  setLoading(true);
  if (!quiet) {
    updateConnection("", false);
  }

  const params = new URLSearchParams({
    region: state.region,
    hours: String(state.hours),
    q: state.query,
  });
  if (force) params.set("refresh", "1");

  try {
    let lastError;
    for (let attempt = 0; attempt < 3; attempt += 1) {
      try {
        let data;
        if (STATIC_DATA_MODE) {
          data = await loadStaticNews();
        } else {
          const response = await fetch(`/api/news?${params.toString()}`, {
            cache: "no-store",
          });
          if (!response.ok) {
            throw new Error(`HTTP ${response.status}`);
          }
          data = await response.json();
        }
        if (requestId !== state.requestId) return;
        if (data.mode === "error") {
          throw new Error(data.error || "新闻服务返回错误");
        }
        await enrichNewsTranslations(data);
        if (requestId !== state.requestId) return;
        state.data = data;
        render(data);

        if (data.mode === "cache") {
          updateConnection("实时来源暂时不可用，当前显示上一次成功缓存。", true);
        } else if (data.mode === "offline") {
          updateConnection("目前没有连接成功的新闻源，请稍后刷新。", true);
        }
        return;
      } catch (error) {
        lastError = error;
        if (attempt < 2) {
          await new Promise((resolve) => window.setTimeout(resolve, 900 * (attempt + 1)));
          if (requestId !== state.requestId) return;
        }
      }
    }
    throw lastError;
  } catch (error) {
    if (requestId !== state.requestId) return;
    if (await routeToWorkingServer()) return;
    updateConnection(`新闻服务没有连接：${error.message}`, true);
    globalStatus.classList.add("offline");
    globalStatusText.textContent = "服务离线";
    resultsCount.textContent = "连接失败";
    if (!state.data) {
      leadStory.innerHTML = errorLeadTemplate();
      newsList.innerHTML = "";
      emptyState.hidden = true;
      loadMoreButton.hidden = true;
    }
  } finally {
    if (requestId === state.requestId) setLoading(false);
  }
}

async function routeToWorkingServer() {
  if (STATIC_DATA_MODE) return false;
  if (!["file:", "http:", "https:"].includes(window.location.protocol)) return false;
  for (let port = 4181; port <= 4186; port += 1) {
    if (window.location.protocol !== "file:" && String(port) === window.location.port) {
      continue;
    }
    const base = `http://127.0.0.1:${port}`;
    try {
      const controller = new AbortController();
      const timer = window.setTimeout(() => controller.abort(), 700);
      const response = await fetch(`${base}/api/health`, {
        cache: "no-store",
        signal: controller.signal,
      });
      window.clearTimeout(timer);
      if (response.ok) {
        window.location.replace(`${base}/news.html`);
        return true;
      }
    } catch {
      // Try the next local port.
    }
  }
  return false;
}

function render(data) {
  const clusters = Array.isArray(data.clusters) ? data.clusters : [];
  const orderedClusters = data.orderedClusters || diversifyClusters(clusters);
  state.orderedClusters = orderedClusters;
  const generated = new Date(data.generated_at);

  document.querySelector("#hero-online").textContent =
    `${data.feeds_online ?? 0}/${data.feeds_total ?? 0}`;
  document.querySelector("#hero-stories").textContent = String(
    data.clusters_total ?? clusters.length,
  ).padStart(2, "0");
  document.querySelector("#hero-sync").textContent =
    Number.isNaN(generated.getTime())
      ? "--:--"
      : new Intl.DateTimeFormat("zh-CN", {
          timeZone: "Asia/Shanghai",
          hour: "2-digit",
          minute: "2-digit",
          hour12: false,
        }).format(generated);

  globalStatus.classList.toggle("offline", data.mode !== "live");
  globalStatusText.textContent =
    data.mode === "live"
      ? `${data.feeds_online} 源在线`
      : data.mode === "cache"
        ? "显示缓存"
        : "来源离线";

  resultsCount.textContent = `${clusters.length} 个事件 · ${state.hours < 24 ? `${state.hours} 小时` : `${Math.round(state.hours / 24)} 天`}`;
  document.querySelector("#source-online-label").textContent =
    `${data.feeds_online}/${data.feeds_total}`;

  renderHeadlineRibbon(orderedClusters);
  renderRegionPulse(data.region_counts || {});
  renderCoverage(data.region_counts || {});
  renderSources(data.sources || []);
  renderLead(orderedClusters[0]);
  renderList(orderedClusters.slice(1));
}

function diversifyClusters(clusters) {
  if (clusters.length < 3) return clusters;
  const lead = clusters[0];
  const queues = new Map(
    ["Global", "Europe", "Middle East", "Americas", "Africa", "Asia-Pacific"].map(
      (region) => [region, []],
    ),
  );
  clusters.slice(1).forEach((cluster) => {
    const region = queues.has(cluster.region) ? cluster.region : "Global";
    queues.get(region).push(cluster);
  });

  const result = [lead];
  let remaining = clusters.length - 1;
  while (remaining > 0) {
    for (const region of ["Global", "Europe", "Middle East", "Americas", "Africa", "Asia-Pacific"]) {
      const next = queues.get(region)?.shift();
      if (!next) continue;
      result.push(next);
      remaining -= 1;
    }
  }
  return result;
}

function renderHeadlineRibbon(clusters) {
  const ribbon = document.querySelector("#headline-ribbon");
  if (!clusters.length) {
    ribbon.innerHTML = "<span>当前时间窗口内没有可用报道</span>";
    return;
  }
  const line = clusters
    .slice(0, 9)
    .map((cluster) => `<span>${escapeHtml(translatedTitle(cluster))}</span>`)
    .join("");
  ribbon.innerHTML = line + line;
}

async function fetchSocial({ force = false, quiet = false } = {}) {
  try {
    const url = STATIC_DATA_MODE
      ? "./social-data.json"
      : `/api/social${force ? "?refresh=1" : ""}`;
    const response = await fetch(url, { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    if (data.mode === "error") throw new Error(data.error || "社交热榜返回错误");
    await enrichSocialTranslations(data);
    state.social = data;
    renderSocial();
  } catch (error) {
    document.querySelector("#social-grid").innerHTML = `
      <div class="social-section-error">
        社交热榜暂时无法读取：${escapeHtml(error.message)}
      </div>
    `;
    if (!quiet) showToast("社交热榜暂时无法连接");
  }
}

async function enrichSocialTranslations(data) {
  const items = Array.isArray(data.items) ? data.items.slice(0, 12) : [];
  const translations = await translateTexts([
    ...items.map((item) => item.title),
    ...items.map((item) => item.summary),
  ]);
  items.forEach((item) => {
    if (translations[item.title]) item.title_zh = translations[item.title];
    if (translations[item.summary]) item.summary_zh = translations[item.summary];
  });
  updateTranslationStatus();
}

function renderSocial() {
  const data = state.social;
  const grid = document.querySelector("#social-grid");
  if (!data) return;
  const items = (data.items || []).filter(
    (item) =>
      state.socialPlatform === "all" ||
      item.platform_key === state.socialPlatform,
  );
  const visible = items.slice(0, 9);
  const availableText = (data.sources || [])
    .filter((source) => source.status === "online")
    .map((source) => `${sourceNameZh(source.name)} ${source.count} 条`)
    .join(" · ");
  document.querySelector(".social-availability").textContent =
    `${availableText} · X、TikTok、Instagram 暂未授权`;
  if (!visible.length) {
    grid.innerHTML =
      '<div class="social-section-error">当前社交平台没有返回热门话题。</div>';
    return;
  }
  grid.innerHTML = visible
    .map(
      (item, index) => `
        <article class="social-card" data-platform="${escapeHtml(item.platform_key)}">
          <div class="social-card-top">
            <span class="social-platform">${escapeHtml(item.platform)}</span>
            <span class="social-rank">#${String(index + 1).padStart(2, "0")} · ${relativeTime(item.published)}</span>
          </div>
          <h3>
            <a href="${safeUrl(item.discussion_url)}" target="_blank" rel="noreferrer">
              ${escapeHtml(item.title_zh || item.title)}
            </a>
          </h3>
          <div class="social-card-meta">
            <span>${escapeHtml(item.author ? `作者 @${item.author}` : "作者未知")}</span>
            <span>${escapeHtml(item.community || item.platform)}</span>
          </div>
          <div class="social-card-foot">
            <span>热度 ${Number(item.score || 0)} · ${Number(item.comments || 0)} 条讨论</span>
            <details class="social-details">
              <summary>更多信息</summary>
              <div class="social-detail-body">
                <p>
                  ${escapeHtml(
                    item.summary_zh ||
                      item.summary ||
                      "该平台没有提供正文摘要，请打开原始讨论查看完整内容。",
                  )}
                </p>
                <dl>
                  <div><dt>平台</dt><dd>${escapeHtml(item.platform)}</dd></div>
                  <div><dt>发布时间</dt><dd>${relativeTime(item.published)}</dd></div>
                  <div><dt>热度</dt><dd>${Number(item.score || 0)}</dd></div>
                  <div><dt>评论</dt><dd>${Number(item.comments || 0)} 条</dd></div>
                </dl>
                <div class="social-detail-links">
                  <a href="${safeUrl(item.discussion_url)}" target="_blank" rel="noreferrer">打开讨论页 ↗</a>
                  ${
                    item.url && item.url !== item.discussion_url
                      ? `<a href="${safeUrl(item.url)}" target="_blank" rel="noreferrer">阅读原始文章 ↗</a>`
                      : ""
                  }
                </div>
              </div>
            </details>
          </div>
        </article>
      `,
    )
    .join("");
}

function renderRegionPulse(counts) {
  const target = document.querySelector("#region-pulse");
  target.innerHTML = ["Global", "Europe", "Middle East", "Americas", "Africa", "Asia-Pacific"]
    .map(
      (region) => `
        <button type="button" data-region-shortcut="${escapeHtml(region)}">
          <span>${escapeHtml(regionLabels[region])}</span>
          <strong>${Number(counts[region] || 0)}</strong>
        </button>
      `,
    )
    .join("");
}

function renderCoverage(counts) {
  const target = document.querySelector("#coverage-bars");
  const max = Math.max(1, ...Object.values(counts).map(Number));
  target.innerHTML = ["Global", "Europe", "Middle East", "Americas", "Africa", "Asia-Pacific"]
    .map((region) => {
      const value = Number(counts[region] || 0);
      const width = Math.max(value > 0 ? 5 : 0, Math.round((value / max) * 100));
      return `
        <div class="coverage-row">
          <span>${escapeHtml(regionLabels[region])}</span>
          <div class="coverage-track"><i style="width:${width}%"></i></div>
          <em>${value}</em>
        </div>
      `;
    })
    .join("");
}

function renderSources(sources) {
  const target = document.querySelector("#source-list");
  if (!sources.length) {
    target.innerHTML = '<div class="source-row offline"><i class="source-status-dot"></i><span class="source-name">暂无来源数据</span></div>';
    return;
  }
  target.innerHTML = sources
    .map(
      (source) => `
        <div class="source-row ${source.status === "online" ? "" : "offline"}">
          <i class="source-status-dot"></i>
          <span class="source-name">
            ${escapeHtml(sourceNameZh(source.name))}
            <small>${escapeHtml(source.status === "online" ? `${source.count} 条 · ${source.region_label}` : source.error || "连接失败")}</small>
          </span>
          <span class="source-latency">${source.status === "online" ? `${source.latency_ms}ms` : "OFF"}</span>
        </div>
      `,
    )
    .join("");
}

function renderLead(cluster) {
  if (!cluster) {
    leadStory.innerHTML = `
      <div class="empty-lead">
        <span>NO LEAD STORY</span>
        <h3>当前筛选下没有匹配的报道</h3>
        <p>尝试扩大时间范围或切换地区。</p>
      </div>
    `;
    return;
  }
  leadStory.innerHTML = `
    <div class="lead-tag-row">
      <span class="lead-region">${escapeHtml(cluster.region_label)}</span>
      <span class="lead-score">${cluster.source_count} 家来源共同报道</span>
    </div>
    <h3>
      <a href="${safeUrl(cluster.articles[0]?.link)}" target="_blank" rel="noreferrer">
        ${escapeHtml(translatedTitle(cluster))}
      </a>
    </h3>
    <p class="lead-summary">${escapeHtml(translatedSummary(cluster))}</p>
    <div class="lead-foot">
      <div class="source-pills">
        ${cluster.sources.map((source) => `<span class="source-pill">${escapeHtml(sourceNameZh(source))}</span>`).join("")}
      </div>
      <a class="lead-link" href="${safeUrl(cluster.articles[0]?.link)}" target="_blank" rel="noreferrer">
        阅读原始报道 <span>↗</span>
      </a>
    </div>
  `;
}

function renderList(clusters) {
  const visible = clusters.slice(0, state.visible);
  emptyState.hidden = visible.length > 0 || Boolean(state.data?.clusters?.length);
  loadMoreButton.hidden = visible.length >= clusters.length;
  loadMoreButton.innerHTML = `显示更多事件 <span aria-hidden="true">＋</span>`;

  newsList.innerHTML = visible
    .map((cluster, index) => {
      const canExpand = cluster.articles.length > 1;
      const sourceTags = cluster.sources
        .slice(0, 3)
        .map((source) => `<span class="source-pill">${escapeHtml(sourceNameZh(source))}</span>`)
        .join("");
      return `
        <article class="story-card" data-cluster="${escapeHtml(cluster.id)}">
          <div class="story-number">${String(index + 2).padStart(2, "0")}</div>
          <div class="story-main">
            <div class="story-tag-row">
              <span class="story-region">${escapeHtml(cluster.region_label)}</span>
              <span class="story-time">${relativeTime(cluster.published)}</span>
            </div>
            <h3>
              <a href="${safeUrl(cluster.articles[0]?.link)}" target="_blank" rel="noreferrer">
                ${escapeHtml(translatedTitle(cluster))}
              </a>
            </h3>
            <p class="story-summary">${escapeHtml(translatedSummary(cluster))}</p>
            <div class="story-foot">
              <div class="story-sources">${sourceTags}</div>
              <span class="coverage-count">${cluster.source_count} 家来源</span>
              ${
                canExpand
                  ? `<button class="expand-button" type="button" aria-expanded="false">查看 ${cluster.articles.length} 篇报道</button>`
                  : ""
              }
            </div>
            <div class="story-details">
              ${cluster.articles
                .map(
                  (article) => `
                    <a class="article-link" href="${safeUrl(article.link)}" target="_blank" rel="noreferrer">
                      <span data-article-id="${escapeHtml(article.id)}">${escapeHtml(article.title_zh || article.title)}</span>
                      <small>${escapeHtml(sourceNameZh(article.source_name))} · ${formatShortTime(article.published)}</small>
                    </a>
                  `,
                )
                .join("")}
            </div>
          </div>
          <div class="story-side">
            <span class="story-time">${formatShortTime(cluster.published)} 上海</span>
            <div class="story-score-line"><i style="width:${Math.min(100, Number(cluster.score || 0))}%"></i></div>
          </div>
        </article>
      `;
    })
    .join("");
}

function errorLeadTemplate() {
  return `
    <div class="empty-lead">
      <span>CONNECTION REQUIRED</span>
      <h3>请通过新闻服务器打开这个页面</h3>
      <p>双击 start.command，或在当前目录运行 python3 news_server.py。</p>
    </div>
  `;
}

function setRegion(region) {
  state.region = region;
  state.visible = 6;
  document.querySelectorAll("[data-region]").forEach((button) => {
    button.classList.toggle("active", button.dataset.region === region);
  });
  fetchNews();
}

document.querySelectorAll("[data-region]").forEach((button) => {
  button.addEventListener("click", () => setRegion(button.dataset.region));
});

document.addEventListener("click", (event) => {
  const shortcut = event.target.closest("[data-region-shortcut]");
  if (shortcut) setRegion(shortcut.dataset.regionShortcut);
});

document.querySelectorAll(".time-button").forEach((button) => {
  button.addEventListener("click", () => {
    state.hours = Number(button.dataset.hours);
    state.visible = 6;
    document.querySelectorAll(".time-button").forEach((item) => {
      item.classList.toggle("active", item === button);
    });
    fetchNews();
  });
});

document.querySelectorAll(".social-tab").forEach((button) => {
  button.addEventListener("click", () => {
    state.socialPlatform = button.dataset.social;
    document.querySelectorAll(".social-tab").forEach((item) => {
      item.classList.toggle("active", item === button);
    });
    renderSocial();
  });
});

searchInput.addEventListener("input", () => {
  window.clearTimeout(searchTimer);
  searchTimer = window.setTimeout(() => {
    state.query = searchInput.value.trim();
    state.visible = 6;
    fetchNews();
  }, 350);
});

refreshButton.addEventListener("click", () => {
  fetchNews({ force: true });
  fetchSocial({ force: true });
  showToast("正在刷新公开新闻源");
});

document.querySelector("#retry-button").addEventListener("click", () => fetchNews());

loadMoreButton.addEventListener("click", async () => {
  state.visible += 6;
  if (state.data) {
    loadMoreButton.disabled = true;
    await enrichNewsTranslations(state.data);
    state.orderedClusters = state.data.orderedClusters;
    renderList(state.orderedClusters.slice(1));
    loadMoreButton.disabled = false;
  }
});

async function translateArticleTitles(cluster, card) {
  const translations = await translateTexts(cluster.articles.map((article) => article.title));
  cluster.articles.forEach((article) => {
    if (translations[article.title]) article.title_zh = translations[article.title];
    const label = card.querySelector(`[data-article-id="${article.id}"]`);
    if (label) label.textContent = article.title_zh || article.title;
  });
  updateTranslationStatus();
}

newsList.addEventListener("click", async (event) => {
  const button = event.target.closest(".expand-button");
  if (!button) return;
  const card = button.closest(".story-card");
  const expanded = card.classList.toggle("expanded");
  button.setAttribute("aria-expanded", String(expanded));
  const cluster = state.data?.clusters.find((item) => item.id === card.dataset.cluster);
  button.textContent = expanded
    ? "收起报道"
    : `查看 ${cluster?.articles.length || 2} 篇报道`;
  if (expanded && cluster) {
    await translateArticleTitles(cluster, card);
  }
});

document.addEventListener("keydown", (event) => {
  if (
    event.key === "/" &&
    !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)
  ) {
    event.preventDefault();
    searchInput.focus();
  }
});

window.addEventListener(
  "scroll",
  () => {
    const scrollable = document.documentElement.scrollHeight - window.innerHeight;
    const progress = scrollable > 0 ? (window.scrollY / scrollable) * 100 : 0;
    document.querySelector("#progress-bar").style.width = `${progress}%`;
  },
  { passive: true },
);

function updateClocks() {
  const now = new Date();
  document.querySelector("#local-clock").textContent = formatClock(now);
  document.querySelector("#ribbon-time").textContent = new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(now);
  document.querySelector("#hero-date").textContent = new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  })
    .format(now)
    .replaceAll("/", " / ");
}

async function bootstrap() {
  updateClocks();
  window.setInterval(updateClocks, 1000);

  if (window.location.protocol === "file:" && (await routeToWorkingServer())) {
    return;
  }

  fetchNews();
  fetchSocial();
  window.setInterval(() => fetchNews({ quiet: true }), 300000);
  window.setInterval(() => fetchSocial({ quiet: true }), 300000);
}

bootstrap();
