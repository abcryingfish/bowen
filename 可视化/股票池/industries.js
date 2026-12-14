(() => {
  const status = document.getElementById("industry-status");
  const list = document.getElementById("industry-list");

  function industryRow(industry) {
    const row = document.createElement("details");
    row.className = "industry-row";
    row.setAttribute("name", "ths-industry");
    const summary = document.createElement("summary");
    const count = document.createElement("span");
    count.className = "industry-count";
    count.textContent = `${industry.stocks.length} 只`;
    summary.append(industry.name, count);
    row.append(summary);

    row.addEventListener("toggle", () => {
      if (!row.open || row.querySelector("ul")) return;
      const stocks = document.createElement("ul");
      stocks.className = "industry-stocks";
      stocks.setAttribute("aria-label", industry.name + "成分股");
      for (const [code, name] of industry.stocks) {
        const item = document.createElement("li");
        const codeLabel = document.createElement("span");
        codeLabel.className = "stock-code";
        codeLabel.textContent = code;
        item.append(name, codeLabel);
        stocks.append(item);
      }
      row.append(stocks);
    });
    return row;
  }

  async function loadIndustries() {
    try {
      const response = await fetch("./ths_industries.json", { cache: "no-cache" });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const { asOf, industries } = await response.json();
      industries.sort((a, b) => a.name.localeCompare(b.name, "zh-CN"));
      list.replaceChildren(...industries.map(industryRow));
      const total = industries.reduce((sum, industry) => sum + industry.stocks.length, 0);
      status.textContent = `${industries.length} 个行业 · ${total.toLocaleString("zh-CN")} 只股票 · ${asOf} 快照`;
    } catch (error) {
      console.error("加载同花顺行业快照失败", error);
      status.textContent = "行业快照加载失败，请刷新重试";
    }
  }

  loadIndustries();
})();
