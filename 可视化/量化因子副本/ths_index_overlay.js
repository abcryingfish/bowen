(() => {
    const control = document.getElementById("ths-overlay-control");
    const select = document.getElementById("ths-overlay-select");
    const readout = document.getElementById("ths-overlay-value");
    const line = chart.addSeries(LightweightCharts.LineSeries, {
        priceScaleId: "ths-index",
        color: "#ffc857",
        lineWidth: 2,
        priceLineVisible: false,
        lastValueVisible: false,
        priceFormat: { type: "price", precision: 3, minMove: 0.001 },
    });
    line.priceScale().applyOptions({ scaleMargins: { top: 0.08, bottom: 0.26 } });

    let stock = "";
    let membershipsLoaded = false;
    let controller;
    let requestKey = "";
    let loadedAt = 0;
    let latestLabel = "";

    function setLabel(text) {
        latestLabel = text;
        readout.textContent = text;
    }

    function isCurrent(signal, code) {
        return !signal.aborted && currentCode === code && currentInterval === "1day";
    }

    async function getJson(route, params, signal, allowEmpty = false) {
        const response = await fetch(`${API_BASE_URL}/api/market/${route}?${new URLSearchParams(params)}`, { signal });
        const body = await response.json();
        if (allowEmpty && response.status === 404 && body.error?.code === "DATA_NOT_FOUND") return { bars: [] };
        if (!response.ok) throw new Error(body.error?.message || `HTTP ${response.status}`);
        return body;
    }

    async function sync() {
        const code = currentCode;
        const range = getBarsCacheTimeRange();
        const active = currentInterval === "1day" && /^\d{6}(?:\.(?:SH|SZ|BJ))?$/i.test(code) && range;
        if (!active || code !== stock) {
            controller?.abort();
            stock = active ? code : "";
            membershipsLoaded = false;
            requestKey = "";
            select.replaceChildren();
            select.disabled = true;
            line.setData([]);
            setLabel("");
        }
        control.hidden = !active;
        if (!active) return;

        const key = JSON.stringify([code, select.value, range.fromTs, range.toTs]);
        if (key === requestKey && (!loadedAt || Date.now() - loadedAt < 120000)) return;
        controller?.abort();
        controller = new AbortController();
        const { signal } = controller;
        requestKey = key;
        loadedAt = 0;
        try {
            if (!membershipsLoaded) {
                setLabel("读取所属板块…");
                const data = await getJson("sector-memberships", { stock_code: code }, signal);
                if (!isCurrent(signal, code)) return;
                const items = data.items;
                select.replaceChildren(new Option("关闭叠加", ""));
                for (const item of items) {
                    select.add(new Option(`${item.name} · ${item.code}`, item.code));
                }
                select.value = (items.find(item => item.code.startsWith("881")) || items[0])?.code || "";
                select.disabled = !items.length;
                control.title = `所属板块按 ${data.meta.snapshot_date} 成分快照；黄线为指数收盘点位，独立刻度`;
                membershipsLoaded = true;
                requestKey = JSON.stringify([code, select.value, range.fromTs, range.toTs]);
            }
            if (!select.value) {
                setLabel(select.disabled ? "暂无所属板块" : "");
                return;
            }
            const sector = select.value;
            setLabel("读取指数…");
            const closes = new Map();
            const from = getUtcDayStartSeconds(range.fromTs);
            let to = getUtcDayStartSeconds(range.toTs) + 86399;
            // 接口每页最多返回最后 5000 条，左拖长历史时继续向前取。
            while (to >= from) {
                const { bars } = await getJson("index/bars", { code: sector, from, to, limit: 5000 }, signal, true);
                if (!isCurrent(signal, code)) return;
                for (const bar of bars) {
                    if (Number.isFinite(bar.close) && bar.close > 0) closes.set(getUtcDayStartSeconds(bar.time), bar.close);
                }
                if (bars.length < 5000) break;
                to = bars[0].time - 1;
            }
            let lastValue;
            let lastDate;
            const points = barsCache.map(bar => {
                const time = toChartTime(bar.time);
                const value = closes.get(getUtcDayStartSeconds(bar.time));
                if (value === undefined) return { time };
                lastValue = value;
                lastDate = new Date(bar.time * 1000).toISOString().slice(0, 10);
                return { time, value };
            });
            line.setData(lastValue === undefined ? [] : points);
            setLabel(lastValue === undefined ? "区间暂无指数行情" : `${lastDate} · ${lastValue.toFixed(2)} 点`);
            loadedAt = Date.now();
        } catch (error) {
            if (!isCurrent(signal, code)) return;
            line.setData([]);
            setLabel(`读取失败：${error.message}`);
            requestKey = "";
        }
    }

    select.addEventListener("change", () => {
        line.setData([]);
        setLabel("");
        void sync();
    });
    chart.subscribeCrosshairMove(param => {
        if (!membershipsLoaded || !select.value || !loadedAt) return;
        const value = param.seriesData.get(line)?.value;
        readout.textContent = !param.time ? latestLabel : Number.isFinite(value) ? `${value.toFixed(2)} 点` : "当日无指数行情";
    });
    // 股票切换、行情刷新及左拖补历史均会更新主蜡烛序列。
    candlestickSeries.subscribeDataChanged(() => { void sync(); });
})();
