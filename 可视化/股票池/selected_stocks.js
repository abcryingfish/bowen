(() => {
  const datePicker = document.getElementById("trade-date");
  const calendar = document.getElementById("day-calendar");
  const monthTitle = document.getElementById("calendar-month");
  const grid = document.getElementById("calendar-grid");
  const prevMonth = document.getElementById("calendar-prev");
  const nextMonth = document.getElementById("calendar-next");
  const count = document.getElementById("count");
  const body = document.getElementById("constituents");
  const pagination = document.getElementById("pagination");
  const pageNumber = document.getElementById("page-number");
  const previous = document.getElementById("previous-page");
  const next = document.getElementById("next-page");
  const pageSize = 50;
  let snapshots = {};
  let currentPage = 1;
  let dates = [];
  let visibleMonth;

  function showMonth(year, monthIndex) {
    visibleMonth = new Date(year, monthIndex, 1);
    const y = visibleMonth.getFullYear();
    const m = visibleMonth.getMonth() + 1;
    const prefix = y + "-" + String(m).padStart(2, "0");
    monthTitle.textContent = y + " 年 " + m + " 月";
    prevMonth.disabled = prefix <= dates[0].slice(0, 7);
    nextMonth.disabled = prefix >= dates[dates.length - 1].slice(0, 7);
    const cells = document.createDocumentFragment();
    for (let i = 0; i < visibleMonth.getDay(); i++) cells.append(document.createElement("span"));
    const lastDay = new Date(y, m, 0).getDate();
    for (let day = 1; day <= lastDay; day++) {
      const key = prefix + "-" + String(day).padStart(2, "0");
      const button = document.createElement("button");
      button.type = "button";
      button.className = "calendar-day";
      button.textContent = String(day);
      button.value = key;
      button.disabled = !Object.hasOwn(snapshots, key);
      button.setAttribute("aria-label", key);
      button.setAttribute("aria-pressed", String(key === datePicker.value));
      cells.append(button);
    }
    grid.replaceChildren(cells);
  }

  function closeCalendar() {
    calendar.hidden = true;
    datePicker.setAttribute("aria-expanded", "false");
  }

  datePicker.addEventListener("click", () => {
    if (!calendar.hidden) {
      closeCalendar();
      return;
    }
    const [year, month] = datePicker.value.split("-").map(Number);
    showMonth(year, month - 1);
    calendar.hidden = false;
    datePicker.setAttribute("aria-expanded", "true");
    grid.querySelector('[aria-pressed="true"]').focus();
  });
  prevMonth.addEventListener("click", () => showMonth(visibleMonth.getFullYear(), visibleMonth.getMonth() - 1));
  nextMonth.addEventListener("click", () => showMonth(visibleMonth.getFullYear(), visibleMonth.getMonth() + 1));
  grid.addEventListener("click", event => {
    const day = event.target.closest("button:enabled");
    if (!day) return;
    datePicker.value = day.value;
    datePicker.textContent = day.value;
    currentPage = 1;
    renderPage();
    closeCalendar();
    datePicker.focus();
  });
  document.addEventListener("pointerdown", event => {
    if (!calendar.hidden && !datePicker.parentElement.contains(event.target)) closeCalendar();
  });
  datePicker.parentElement.addEventListener("focusout", event => {
    if (event.relatedTarget && !datePicker.parentElement.contains(event.relatedTarget)) closeCalendar();
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && !calendar.hidden) {
      closeCalendar();
      datePicker.focus();
    }
  });

  function renderPage() {
    const snapshot = snapshots[datePicker.value];
    if (!snapshot) {
      count.textContent = datePicker.value ? "该日暂无已发布的入选名单" : "请选择估值日期";
      document.getElementById("membership-date").textContent = "";
      body.replaceChildren();
      pagination.hidden = true;
      return;
    }
    const stocks = snapshot.stocks;
    const missing = Object.keys(snapshot.missing).length;
    count.textContent = `入选 ${stocks.length.toLocaleString("zh-CN")} 只 · 可判定 ${(snapshot.universe - missing).toLocaleString("zh-CN")} 只 · 缺数据 ${missing} 只`;
    document.getElementById("membership-date").textContent = `行业成分日期 ${snapshot.membershipDate}`;
    const start = (currentPage - 1) * pageSize;
    const rows = document.createDocumentFragment();
    for (const [code, name, pe, pb, industry] of stocks.slice(start, start + pageSize)) {
      const row = document.createElement("tr");
      row.insertCell().textContent = code;
      row.insertCell().textContent = name;
      for (const value of [pe, pb]) {
        const cell = row.insertCell();
        cell.textContent = value.toFixed(4);
        cell.title = String(value);
      }
      row.insertCell().textContent = industry;
      rows.append(row);
    }
    body.replaceChildren(rows);
    const pages = Math.ceil(stocks.length / pageSize);
    pagination.hidden = pages <= 1;
    pageNumber.textContent = pages ? `第 ${currentPage} / ${pages} 页` : "";
    previous.disabled = currentPage === 1;
    next.disabled = currentPage >= pages;
  }

  previous.addEventListener("click", () => { currentPage--; renderPage(); });
  next.addEventListener("click", () => { currentPage++; renderPage(); });

  async function loadResults() {
    try {
      const response = await fetch("./selected_stocks.json", { cache: "no-cache" });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      snapshots = await response.json();
      dates = Object.keys(snapshots).sort();
      if (!dates.length) {
        count.textContent = "暂无已发布的筛选结果";
        return;
      }
      datePicker.value = dates[dates.length - 1];
      datePicker.textContent = datePicker.value;
      datePicker.disabled = false;
      renderPage();
    } catch (error) {
      console.error("加载入选股票失败", error);
      count.textContent = "入选股票加载失败，请刷新重试";
    }
  }
  loadResults();
})();
