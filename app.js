const metricLabels = {
  global_ratio: "多空账户数比",
  top_account_ratio: "大户账户数多空比",
  top_position_ratio: "大户持仓量多空比",
};

const state = {
  rows: [],
  sortMetric: "global_ratio",
  sortDirection: "desc",
  search: "",
  updating: false,
  lastUpdated: null,
  nextUpdate: null,
  error: "",
};

const els = {
  statusText: document.querySelector("#statusText"),
  refreshButton: document.querySelector("#refreshButton"),
  sortMetric: document.querySelector("#sortMetric"),
  sortDirection: document.querySelector("#sortDirection"),
  searchInput: document.querySelector("#searchInput"),
  validCount: document.querySelector("#validCount"),
  topSymbol: document.querySelector("#topSymbol"),
  bottomSymbol: document.querySelector("#bottomSymbol"),
  lastUpdated: document.querySelector("#lastUpdated"),
  nextUpdate: document.querySelector("#nextUpdate"),
  tableTitle: document.querySelector("#tableTitle"),
  tableSubTitle: document.querySelector("#tableSubTitle"),
  tableBody: document.querySelector("#tableBody"),
  metricHeads: Array.from(document.querySelectorAll(".metric-head")),
};

function toNumber(value) {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function formatRatio(value) {
  const parsed = toNumber(value);
  return parsed === null ? "-" : parsed.toFixed(4);
}

function formatVolume(value) {
  const parsed = toNumber(value);
  if (parsed === null) return "-";
  if (parsed >= 1_000_000_000) return `${(parsed / 1_000_000_000).toFixed(2)}B`;
  if (parsed >= 1_000_000) return `${(parsed / 1_000_000).toFixed(2)}M`;
  if (parsed >= 1_000) return `${(parsed / 1_000).toFixed(2)}K`;
  return parsed.toFixed(0);
}

function formatPercent(value) {
  const parsed = toNumber(value);
  if (parsed === null) return "-";
  const prefix = parsed > 0 ? "+" : "";
  return `${prefix}${parsed.toFixed(2)}%`;
}

function formatTime(value) {
  if (!value) return "-";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value.replace("T", " ").slice(0, 19);
  return date.toLocaleString("zh-CN", { hour12: false });
}

function selectedRows() {
  const needle = state.search.trim().toUpperCase();
  const rows = needle
    ? state.rows.filter((row) => row.base_symbol.includes(needle) || row.symbol.includes(needle))
    : [...state.rows];

  rows.sort((a, b) => {
    const left = toNumber(a[state.sortMetric]);
    const right = toNumber(b[state.sortMetric]);
    if (left === null && right === null) return a.volume_rank - b.volume_rank;
    if (left === null) return 1;
    if (right === null) return -1;
    const diff = state.sortDirection === "desc" ? right - left : left - right;
    return diff || a.volume_rank - b.volume_rank;
  });
  return rows;
}

function ratioClass(value) {
  const parsed = toNumber(value);
  if (parsed === null) return "";
  if (parsed >= 2) return "ratio-hot";
  if (parsed <= 0.7) return "ratio-cold";
  return "ratio-neutral";
}

function metricCell(row, key, maxValue) {
  const value = toNumber(row[key]);
  const width = value === null || !maxValue ? 0 : Math.min(100, (value / maxValue) * 100);
  const active = key === state.sortMetric ? " active" : "";
  return `
    <td class="metric-cell${active}">
      <div class="metric-line">
        <span class="metric-value ${ratioClass(value)}">${formatRatio(value)}</span>
        <span class="metric-bar"><i style="width:${width}%"></i></span>
      </div>
    </td>
  `;
}

function renderTable(rows) {
  const maxValues = {};
  Object.keys(metricLabels).forEach((key) => {
    maxValues[key] = Math.max(...rows.map((row) => toNumber(row[key]) || 0), 0);
  });

  if (!rows.length) {
    els.tableBody.innerHTML = `<tr><td colspan="9" class="empty">没有匹配到币种</td></tr>`;
    return;
  }

  els.tableBody.innerHTML = rows
    .map((row, index) => {
      const change = toNumber(row.price_change_percent);
      const changeClass = change > 0 ? "up" : change < 0 ? "down" : "";
      const rowError = row.error ? `<small title="${row.error}">部分缺失</small>` : "";
      return `
        <tr>
          <td><span class="rank">${index + 1}</span></td>
          <td>#${row.volume_rank}</td>
          <td>
            <strong class="symbol">${row.base_symbol}</strong>
            <em>${row.symbol}</em>
            ${rowError}
          </td>
          ${metricCell(row, "global_ratio", maxValues.global_ratio)}
          ${metricCell(row, "top_account_ratio", maxValues.top_account_ratio)}
          ${metricCell(row, "top_position_ratio", maxValues.top_position_ratio)}
          <td>${formatVolume(row.quote_volume)}</td>
          <td class="${changeClass}">${formatPercent(change)}</td>
          <td>${formatTime(row.data_time)}</td>
        </tr>
      `;
    })
    .join("");
}

function renderSummary(rows, payload = state) {
  const values = rows
    .map((row) => ({ row, value: toNumber(row[state.sortMetric]) }))
    .filter((item) => item.value !== null);

  const highest = values[0];
  const lowest = values.length ? values[values.length - 1] : null;
  els.validCount.textContent = `${values.length}/${state.rows.length}`;
  els.topSymbol.textContent = highest
    ? `${highest.row.base_symbol} ${formatRatio(highest.value)}`
    : "-";
  els.bottomSymbol.textContent = lowest
    ? `${lowest.row.base_symbol} ${formatRatio(lowest.value)}`
    : "-";
  els.lastUpdated.textContent = formatTime(payload.lastUpdated || state.lastUpdated);
  els.nextUpdate.textContent = `下次刷新：${formatTime(payload.nextUpdate || state.nextUpdate)}`;
  els.tableTitle.textContent = `${metricLabels[state.sortMetric]}排行`;
  els.tableSubTitle.textContent =
    state.sortDirection === "desc"
      ? "当前按数值从高到低排列，高值通常代表多头账户/仓位更拥挤。"
      : "当前按数值从低到高排列，低值通常代表空头账户/仓位更拥挤。";
}

function render(payload = state) {
  const rows = selectedRows();
  els.metricHeads.forEach((head) => {
    head.classList.toggle("active", head.dataset.key === state.sortMetric);
  });
  renderSummary(rows, payload);
  renderTable(rows);
}

function setStatus(payload, message) {
  if (message) {
    els.statusText.textContent = message;
    return;
  }
  if (payload?.updating) {
    els.statusText.textContent = "后台刷新中";
  } else if (payload?.error) {
    els.statusText.textContent = `抓取异常：${payload.error}`;
  } else if (payload?.rows?.length) {
    els.statusText.textContent = `已加载 ${payload.rows.length} 个币`;
  } else {
    els.statusText.textContent = "暂无数据";
  }
}

async function fetchData() {
  setStatus(null, "正在读取数据");
  try {
    const response = await fetch("/api/sentiment", { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const payload = await response.json();
    state.rows = Array.isArray(payload.rows) ? payload.rows : [];
    state.updating = Boolean(payload.updating);
    state.lastUpdated = payload.lastUpdated || state.lastUpdated;
    state.nextUpdate = payload.nextUpdate || state.nextUpdate;
    state.error = payload.error || "";
    setStatus(payload);
    render(payload);
  } catch (error) {
    setStatus(null, `页面读取失败：${error.message}`);
  }
}

async function refreshNow() {
  els.refreshButton.disabled = true;
  setStatus(null, "正在刷新");
  try {
    await fetch("/api/refresh?wait=1", { cache: "no-store" });
    await fetchData();
  } catch (error) {
    setStatus(null, `刷新失败：${error.message}`);
  } finally {
    els.refreshButton.disabled = false;
  }
}

els.sortMetric.addEventListener("change", (event) => {
  state.sortMetric = event.target.value;
  render();
});

els.sortDirection.addEventListener("change", (event) => {
  state.sortDirection = event.target.value;
  render();
});

els.searchInput.addEventListener("input", (event) => {
  state.search = event.target.value;
  render();
});

els.metricHeads.forEach((head) => {
  head.addEventListener("click", () => {
    state.sortMetric = head.dataset.key;
    els.sortMetric.value = state.sortMetric;
    render();
  });
});

els.refreshButton.addEventListener("click", refreshNow);

fetchData();
setInterval(fetchData, 30 * 60 * 1000);
