/* 舆情面：本地日 K、V2 行情阶段与 Parquet 事件证据。 */

(function () {
    "use strict";

    const API_BASE_URL = typeof resolveApiBaseUrl === "function"
        ? resolveApiBaseUrl()
        : "http://127.0.0.1:8000";
    const DAY_SECONDS = 24 * 60 * 60;
    const INITIAL_LOOKBACK_DAYS = 180;
    const HISTORY_WINDOW_DAYS = 365;
    const MINUTE_INITIAL_LOOKBACK_DAYS = 3;
    const MINUTE_HISTORY_WINDOW_DAYS = 14;
    const PEAK_VALLEY_FACTOR_NAME = "V2信号波峰波谷";
    const PEAK_VALLEY_UNCONFIRMED_BARS = 40;
    const state = {
        chart: null,
        candleSeries: null,
        volumeSeries: null,
        markerApi: null,
        provisionalMarkerApi: null,
        resizeObserver: null,
        resizeFrame: 0,
        chartWidth: 0,
        chartHeight: 0,
        bars: [],
        peakValleySignals: [],
        peakValleyEvents: [],
        records: [],
        requestSequence: 0,
        tabsBound: false,
        interval: "1day",
        adjust: "forward_ratio",
        historyExhausted: false,
        loadingHistory: false,
        controlsBound: false,
        keyboardBound: false,
        keyboardCrosshairIndex: -1,
        rangeClampInProgress: false,
        statusBase: "正在读取本地日线",
    };

    function el(id) {
        return document.getElementById(id);
    }

    function escapeHtml(value) {
        return String(value ?? "")
            .replaceAll("&", "&amp;")
            .replaceAll("<", "&lt;")
            .replaceAll(">", "&gt;")
            .replaceAll('"', "&quot;")
            .replaceAll("'", "&#39;");
    }

    function day(value) {
        return String(value || "").slice(0, 10);
    }

    function timestampToDay(timestamp) {
        if (!Number.isFinite(Number(timestamp))) {
            return "";
        }
        return new Date(Number(timestamp) * 1000).toISOString().slice(0, 10);
    }

    function alignTimestamp(timestamp, interval = state.interval) {
        const value = Number(timestamp);
        if (!Number.isFinite(value)) return NaN;
        if (interval === "1min") return Math.floor(value / 60) * 60;
        const date = new Date(value * 1000);
        return Math.floor(Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), date.getUTCDate()) / 1000);
    }

    function formatNumber(value, digits = 2) {
        const number = Number(value);
        return Number.isFinite(number) ? number.toFixed(digits) : "--";
    }

    function formatPercent(value) {
        const number = Number(value);
        return Number.isFinite(number) ? `${number >= 0 ? "+" : ""}${(number * 100).toFixed(2)}%` : "--";
    }

    function updateHoverChange(value) {
        const target = el("sentiment-hover-change");
        if (!target) return;
        const number = Number(value);
        target.textContent = `涨跌幅 ${formatPercent(value)}`;
        target.classList.toggle("positive", Number.isFinite(number) && number >= 0);
        target.classList.toggle("negative", Number.isFinite(number) && number < 0);
    }

    function barChangeRate(bar, index) {
        if (!bar) return null;
        const explicitPrevious = Number(bar.prev_close ?? bar.pre_close ?? bar.previous_close);
        const previousClose = Number.isFinite(explicitPrevious) && explicitPrevious > 0
            ? explicitPrevious
            : Number(state.bars[index - 1]?.close);
        const close = Number(bar.close);
        return Number.isFinite(previousClose) && previousClose > 0 && Number.isFinite(close)
            ? close / previousClose - 1
            : null;
    }

    async function apiJson(path, optional = false) {
        const response = await fetch(`${API_BASE_URL}${path}`, { cache: "no-store" });
        let payload = null;
        try {
            payload = await response.json();
        } catch {
            payload = null;
        }
        if (!response.ok) {
            if (optional) {
                return null;
            }
            const message = payload?.error?.message || payload?.message || `接口请求失败 (${response.status})`;
            throw new Error(message);
        }
        return payload;
    }

    function normalizeCode(value) {
        return String(value || "").trim().toUpperCase();
    }

    async function resolveSecurityName(code) {
        try {
            const params = new URLSearchParams({ q: code, interval: "1day", limit: "5" });
            const payload = await apiJson(`/api/market/codes/search?${params}`);
            const items = Array.isArray(payload?.items) ? payload.items : [];
            const exact = items.find((item) => normalizeCode(item.code) === code) || items[0];
            return String(exact?.name || code);
        } catch {
            return code;
        }
    }

    function deriveLocalStages(code) {
        if (state.bars.length < 2) {
            return [];
        }
        const closes = state.bars.map((bar) => Number(bar.close));
        const changes = closes.slice(1)
            .map((close, index) => closes[index] ? close / closes[index] - 1 : 0)
            .filter(Number.isFinite);
        const mean = changes.reduce((sum, value) => sum + value, 0) / Math.max(changes.length, 1);
        const variance = changes.reduce((sum, value) => sum + (value - mean) ** 2, 0) / Math.max(changes.length, 1);
        const threshold = Math.min(0.15, Math.max(0.06, Math.sqrt(variance) * Math.sqrt(10) * 1.5));
        const boundaries = [0];
        let direction = 0;
        let extremeIndex = 0;
        let anchor = closes[0];

        for (let index = 1; index < closes.length; index += 1) {
            const close = closes[index];
            if (!Number.isFinite(close) || !close) {
                continue;
            }
            if (direction === 0) {
                const change = anchor ? close / anchor - 1 : 0;
                if (change >= threshold) {
                    direction = 1;
                    extremeIndex = index;
                } else if (change <= -threshold) {
                    direction = -1;
                    extremeIndex = index;
                }
                continue;
            }
            if (direction > 0) {
                if (close >= closes[extremeIndex]) {
                    extremeIndex = index;
                } else if (close / closes[extremeIndex] - 1 <= -threshold) {
                    if (extremeIndex > boundaries.at(-1)) {
                        boundaries.push(extremeIndex);
                    }
                    direction = -1;
                    extremeIndex = index;
                }
            } else if (close <= closes[extremeIndex]) {
                extremeIndex = index;
            } else if (close / closes[extremeIndex] - 1 >= threshold) {
                if (extremeIndex > boundaries.at(-1)) {
                    boundaries.push(extremeIndex);
                }
                direction = 1;
                extremeIndex = index;
            }
        }
        if (boundaries.at(-1) !== closes.length - 1) {
            boundaries.push(closes.length - 1);
        }

        return boundaries.slice(0, -1).map((left, index) => {
            const right = boundaries[index + 1];
            const first = closes[left];
            const last = closes[right];
            const returnRate = first ? last / first - 1 : null;
            const stageDirection = returnRate >= 0.02 ? "up" : returnRate <= -0.02 ? "down" : "range";
            return {
                key: `local-stage:${code}:${index + 1}`,
                kind: "stage",
                direction: stageDirection,
                date: timestampToDay(state.bars[right].time),
                start: timestampToDay(state.bars[left].time),
                end: timestampToDay(state.bars[right].time),
                title: stageDirection === "up" ? "上涨阶段" : stageDirection === "down" ? "下跌阶段" : "震荡阶段",
                description: `区间收益 ${formatPercent(returnRate)}，共 ${right - left + 1} 个交易日`,
                markerTime: Number(state.bars[right].time),
            };
        });
    }

    function buildPeakValleyRecords(code) {
        if (!state.bars.length || !state.peakValleySignals.length) {
            return [];
        }
        const barIndexByTime = new Map(state.bars.map((bar, index) => [Number(bar.time), index]));
        const points = state.peakValleySignals
            .map((point) => ({ time: Number(point.time), value: Number(point.value) }))
            .filter((point) => barIndexByTime.has(point.time) && Math.abs(point.value) >= 0.5)
            .sort((left, right) => left.time - right.time);
        const unconfirmedStartIndex = Math.max(0, state.bars.length - PEAK_VALLEY_UNCONFIRMED_BARS);
        let previousIndex = 0;
        // 构建事件日期到事件数据的映射（signal_date 可能带 " 00:00:00"）
        const eventByDate = new Map();
        (state.peakValleyEvents || []).forEach((event) => {
            if (event.signal_date) {
                eventByDate.set(event.signal_date.slice(0, 10), event);
            }
        });
        return points.map((point, index) => {
            const right = barIndexByTime.get(point.time);
            const left = Math.min(previousIndex, right);
            const first = Number(state.bars[left]?.close);
            const last = Number(state.bars[right]?.close);
            const returnRate = first ? last / first - 1 : null;
            const peak = point.value > 0;
            previousIndex = right;
            const signalDate = timestampToDay(point.time);
            const event = eventByDate.get(signalDate) || null;
            return {
                key: `v2-peak-valley:${code}:${point.time}:${index}`,
                kind: "stage",
                direction: peak ? "up" : "down",
                date: signalDate,
                start: timestampToDay(state.bars[left]?.time),
                end: timestampToDay(point.time),
                title: peak ? "V2 波峰" : "V2 波谷",
                description: `区间收益 ${formatPercent(returnRate)}，共 ${right - left + 1} 个交易日`,
                markerTime: point.time,
                provisional: right >= unconfirmedStartIndex,
                // 事件关联数据
                hasEvent: !!event,
                eventKeyDriver: event ? event.key_driver : "",
                eventDescription: event ? event.description : "",
                eventCategory: event ? event.event_category : "",
                eventDirection: event ? event.direction : "",
                eventEvidence: event ? event.evidence_level : "",
                eventSourceUrl1: event ? event.source_url_1 : "",
                eventSourceTitle1: event ? event.source_title_1 : "",
                eventSourceUrl2: event ? event.source_url_2 : "",
                eventSourceTitle2: event ? event.source_title_2 : "",
            };
        });
    }

    function resizeChart() {
        cancelAnimationFrame(state.resizeFrame);
        state.resizeFrame = requestAnimationFrame(() => {
            const container = el("chart-container");
            if (!state.chart || !container) {
                return;
            }
            const width = Math.floor(container.clientWidth);
            const height = Math.floor(container.clientHeight);
            if (width > 0 && height > 0 && (width !== state.chartWidth || height !== state.chartHeight)) {
                state.chartWidth = width;
                state.chartHeight = height;
                state.chart.applyOptions({ width, height });
            }
        });
    }

    function applyKeyboardCrosshair(index) {
        if (!state.chart || !state.candleSeries || !state.bars.length) return;
        const bounded = Math.max(0, Math.min(state.bars.length - 1, index));
        state.keyboardCrosshairIndex = bounded;
        const bar = state.bars[bounded];
        if (typeof state.chart.setCrosshairPosition === "function") {
            state.chart.setCrosshairPosition(Number(bar.close), Number(bar.time), state.candleSeries);
        }
        const range = state.chart.timeScale().getVisibleLogicalRange();
        if (range && (bounded + 0.5 < range.from || bounded + 0.5 > range.to)) {
            const width = Math.max(1, range.to - range.from);
            let from = bounded + 0.5 - width / 2;
            let to = bounded + 0.5 + width / 2;
            if (from < 0) { from = 0; to = Math.min(state.bars.length - 1, width); }
            if (to > state.bars.length - 1) { to = state.bars.length - 1; from = Math.max(0, to - width); }
            state.chart.timeScale().setVisibleLogicalRange({ from, to });
        }
    }

    function zoomChart(zoomIn) {
        if (!state.chart || !state.bars.length) return;
        const timeScale = state.chart.timeScale();
        const range = timeScale.getVisibleLogicalRange();
        if (!range) return;
        const stretch = zoomIn ? 0.82 : 1.22;
        const center = state.keyboardCrosshairIndex >= 0
            ? state.keyboardCrosshairIndex + 0.5
            : (range.from + range.to) / 2;
        const halfWidth = Math.min(
            Math.max(((range.to - range.from) / 2) * stretch, 2),
            Math.max(2, state.bars.length / 2),
        );
        let from = center - halfWidth;
        let to = center + halfWidth;
        if (from < -0.5) {
            to += -0.5 - from;
            from = -0.5;
        }
        if (to > state.bars.length - 0.5) {
            from -= to - (state.bars.length - 0.5);
            to = state.bars.length - 0.5;
        }
        timeScale.setVisibleLogicalRange({ from: Math.max(-0.5, from), to: Math.min(state.bars.length - 0.5, to) });
    }

    function panChart(direction) {
        if (!state.chart || !state.bars.length) return;
        const current = state.keyboardCrosshairIndex >= 0
            ? state.keyboardCrosshairIndex
            : state.bars.length - 1;
        applyKeyboardCrosshair(current + (direction < 0 ? -1 : 1));
    }

    function updateChartBoundaries(range) {
        const left = el("sentiment-chart-boundary-left");
        const right = el("sentiment-chart-boundary-right");
        if (!left || !right || !range || !state.bars.length) return;
        const atLeft = range.from <= 0.5;
        const atRight = range.to >= state.bars.length - 1.5;
        left.hidden = !(atLeft && state.historyExhausted);
        // 当前接口以最新交易日为查询上限，右侧没有可补充的未来数据。
        right.hidden = !atRight;
    }

    function clampChartRange(range) {
        if (!range || !state.bars.length || state.rangeClampInProgress) return range;
        const lastIndex = state.bars.length - 1;
        const width = Math.max(1, range.to - range.from);
        let from = range.from;
        let to = range.to;
        if (from < 0) {
            from = 0;
            to = Math.min(lastIndex, from + width);
        }
        if (to > lastIndex) {
            to = lastIndex;
            from = Math.max(0, to - width);
        }
        if (Math.abs(from - range.from) < 0.001 && Math.abs(to - range.to) < 0.001) return range;
        state.rangeClampInProgress = true;
        try {
            state.chart.timeScale().setVisibleLogicalRange({ from, to });
        } finally {
            state.rangeClampInProgress = false;
        }
        return { from, to };
    }

    function bindKeyboardZoom() {
        if (state.keyboardBound) return;
        state.keyboardBound = true;
        document.addEventListener("keydown", (event) => {
            if (event.isComposing || event.ctrlKey || event.metaKey || event.altKey) return;
            const target = event.target;
            if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key)) return;
            if (target && ["TEXTAREA", "SELECT"].includes(target.tagName)) return;
            if (target?.tagName === "INPUT" && el("code-suggestions")?.classList.contains("show")) return;
            if (!state.chart || !state.bars.length) return;
            event.preventDefault();
            if (event.key === "ArrowUp" || event.key === "ArrowDown") {
                zoomChart(event.key === "ArrowUp");
            } else {
                panChart(event.key === "ArrowLeft" ? -1 : 1);
            }
        });
    }

    function initChart() {
        if (state.chart) {
            return;
        }
        const container = el("chart-container");
        if (!container || !window.LightweightCharts) {
            throw new Error("K 线组件加载失败");
        }
        state.chart = LightweightCharts.createChart(container, {
            width: Math.max(container.clientWidth, 1),
            height: Math.max(container.clientHeight, 1),
            layout: {
                background: { color: "#131722" },
                textColor: "#d1d4dc",
                fontFamily: "Microsoft YaHei UI, Microsoft YaHei, sans-serif",
                attributionLogo: false,
            },
            grid: {
                vertLines: { color: "#2b2b2b" },
                horzLines: { color: "#2b2b2b" },
            },
            leftPriceScale: { visible: false, borderColor: "#2b2b2b" },
            rightPriceScale: { autoScale: true, borderColor: "#2b2b2b", scaleMargins: { top: 0.04, bottom: 0.12 } },
            timeScale: {
                borderColor: "#2b2b2b",
                timeVisible: true,
                rightOffset: 0,
                barSpacing: 7,
                fixLeftEdge: true,
                fixRightEdge: true,
            },
            crosshair: {
                horzLine: { labelBackgroundColor: "#3b82f6" },
                vertLine: { labelBackgroundColor: "#3b82f6" },
            },
            localization: { locale: "zh-CN" },
        });
        state.candleSeries = state.chart.addSeries(LightweightCharts.CandlestickSeries, {
            upColor: "#ef5350",
            downColor: "#26a69a",
            borderVisible: false,
            wickUpColor: "#ef5350",
            wickDownColor: "#26a69a",
        });
        state.volumeSeries = state.chart.addSeries(LightweightCharts.HistogramSeries, {
            priceFormat: { type: "volume" },
            priceScaleId: "volume-scale",
            lastValueVisible: false,
            priceLineVisible: false,
        });
        state.chart.priceScale("volume-scale").applyOptions({
            scaleMargins: { top: 0.86, bottom: 0 },
            visible: false,
        });
        state.chart.subscribeCrosshairMove((param) => {
            if (!param?.time) {
                el("sentiment-data-status").textContent = state.statusBase;
                updateHoverChange(null);
                hidePeakValleyTooltip();
                return;
            }
            const candle = param.seriesData?.get(state.candleSeries);
            if (candle) {
                const barIndex = state.bars.findIndex((bar) => Number(bar.time) === Number(param.time));
                if (barIndex >= 0) state.keyboardCrosshairIndex = barIndex;
                const changeRate = barChangeRate(state.bars[barIndex], barIndex);
                updateHoverChange(changeRate);
                el("sentiment-data-status").textContent = `${timestampToDay(param.time)}  O ${formatNumber(candle.open)}  H ${formatNumber(candle.high)}  L ${formatNumber(candle.low)}  C ${formatNumber(candle.close)}  涨跌幅 ${formatPercent(changeRate)}`;
            }
            const record = state.records.find((item) => item.markerTime === Number(param.time));
            if (record) {
                highlightRecord(record.key);
                if (record.hasEvent) {
                    showPeakValleyTooltip(record, param);
                } else {
                    hidePeakValleyTooltip();
                }
            } else {
                hidePeakValleyTooltip();
            }
        });
        state.resizeObserver = new ResizeObserver(resizeChart);
        state.resizeObserver.observe(container);
        state.chart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
            const boundedRange = clampChartRange(range);
            updateChartBoundaries(boundedRange);
            if (boundedRange && boundedRange.from <= 8) void loadOlderBars(normalizeCode(el("code-input")?.value));
        });
        resizeChart();
    }

    function showPeakValleyTooltip(record, crosshairParam) {
        const tooltip = el("peak-valley-tooltip");
        if (!tooltip) return;
        const container = el("chart-container");
        if (!container) return;

        const rect = container.getBoundingClientRect();
        const point = crosshairParam.point;
        if (!point || typeof point.x !== "number" || typeof point.y !== "number") return;

        const isPeak = record.direction === "up";
        const badgeClass = isPeak ? "peak" : "valley";
        const badgeText = isPeak ? "波峰" : "波谷";

        tooltip.innerHTML = `
            <div class="pv-tooltip-header">
                <span class="pv-tooltip-badge ${badgeClass}">${badgeText}</span>
                <span>${escapeHtml(record.date)}</span>
            </div>
            <div class="pv-tooltip-driver">${escapeHtml(record.eventKeyDriver)}</div>
            <div class="pv-tooltip-desc">${escapeHtml(record.eventDescription)}</div>
            <div class="pv-tooltip-meta">
                <span>${escapeHtml(record.eventCategory)}</span>
                <span>${escapeHtml(record.eventDirection)}</span>
                <span>${escapeHtml(record.eventEvidence)}</span>
            </div>`;

        // 使用 fixed 定位，基于 chart-container 的视口坐标 + point 偏移
        const tooltipWidth = 360;
        const tooltipHeight = isPeak ? 160 : 120;
        const left = Math.min(rect.left + rect.width - tooltipWidth - 10, Math.max(10, rect.left + point.x - tooltipWidth / 2));
        const top = isPeak
            ? Math.max(10, rect.top + point.y - tooltipHeight - 20)
            : Math.min(window.innerHeight - tooltipHeight - 10, rect.top + point.y + 20);

        tooltip.style.position = "fixed";
        tooltip.style.left = left + "px";
        tooltip.style.top = top + "px";
        tooltip.classList.add("visible");
    }

    function hidePeakValleyTooltip() {
        const tooltip = el("peak-valley-tooltip");
        if (tooltip) {
            tooltip.classList.remove("visible");
        }
    }

    function updateMarkers() {
        const records = state.records
            .filter((record) => Number.isFinite(record.markerTime))
            .sort((left, right) => left.markerTime - right.markerTime);
        const markerFromRecord = (record, inner = false) => ({
                time: record.markerTime,
                position: record.direction === "down" ? "belowBar" : "aboveBar",
                color: inner ? "#131722" : record.kind === "claim" ? "#dca83d" : record.direction === "down" ? "#26a269" : "#e05252",
                shape: record.kind === "claim" ? "square" : record.direction === "up" ? "arrowUp" : record.direction === "down" ? "arrowDown" : "circle",
                text: record.kind === "claim" ? "事件" : record.direction === "range" ? "震" : "",
                size: inner ? 0.8 : record.kind === "claim" ? 1 : 1.5,
            });
        const markers = records.map((record) => markerFromRecord(record));
        const provisionalMarkers = records
            .filter((record) => record.kind === "stage" && record.provisional)
            .map((record) => markerFromRecord(record, true));
        if (!state.markerApi) {
            state.markerApi = LightweightCharts.createSeriesMarkers(state.candleSeries, markers);
        } else {
            state.markerApi.setMarkers(markers);
        }
        if (!state.provisionalMarkerApi) {
            state.provisionalMarkerApi = LightweightCharts.createSeriesMarkers(state.candleSeries, provisionalMarkers);
        } else {
            state.provisionalMarkerApi.setMarkers(provisionalMarkers);
        }
    }

    function highlightRecord(key, scroll = false) {
        document.querySelectorAll(".sentiment-timeline-item").forEach((item) => {
            item.classList.toggle("selected", item.dataset.key === key);
        });
        if (scroll) {
            const target = document.querySelector(`.sentiment-timeline-item[data-key="${CSS.escape(key)}"]`);
            target?.scrollIntoView({ behavior: "smooth", block: "center" });
        }
    }

    function renderTimeline() {
        const container = el("sentiment-timeline-list");
        const records = [...state.records].sort((left, right) => String(right.date).localeCompare(String(left.date)));
        if (!records.length) {
            container.innerHTML = '<div class="sentiment-empty-note">当前股票暂无可展示的行情阶段或事件</div>';
            return;
        }
        container.innerHTML = records.map((record) => `
            <article class="sentiment-timeline-item ${escapeHtml(record.kind === "claim" ? "claim" : record.direction)}" data-key="${escapeHtml(record.key)}">
                <div class="sentiment-timeline-meta">
                    <span>${escapeHtml(record.start ? `${record.start} 至 ${record.end}` : record.date)}</span>
                    <span>${record.kind === "claim" ? "事件/主张" : "行情阶段"}</span>
                </div>
                <h3>${escapeHtml(record.title)}</h3>
                <p>${escapeHtml(record.description)}</p>
            </article>
        `).join("");
        container.querySelectorAll(".sentiment-timeline-item").forEach((item) => {
            item.addEventListener("click", () => {
                const record = state.records.find((candidate) => candidate.key === item.dataset.key);
                highlightRecord(item.dataset.key, true);
                if (record) {
                    state.chart.timeScale().scrollToPosition(0, false);
                    state.chart.timeScale().setVisibleRange({
                        from: Math.max(state.bars[0].time, record.markerTime - 45 * DAY_SECONDS),
                        to: Math.min(state.bars.at(-1).time, record.markerTime + 45 * DAY_SECONDS),
                    });
                }
            });
        });
    }

    function renderEvidence() {
        const container = el("sentiment-evidence-list");
        const cards = state.peakValleyEvents.map((event) => ({
            title: `${day(event.signal_date)} ${event.signal_type === "peak" ? "波峰" : "波谷"} - ${event.key_driver || "事件证据"}`,
            body: event.description || "暂无事件说明",
            url: event.source_url_1 || "",
            urlTitle: event.source_title_1 || "查看来源 1",
            url2: event.source_url_2 || "",
            urlTitle2: event.source_title_2 || "查看来源 2",
            meta: [event.event_category, event.direction, event.magnitude, event.evidence_level]
                .filter(Boolean)
                .join(" | "),
        }));
        if (!cards.length) {
            container.innerHTML = '<div class="sentiment-empty-note">当前股票暂无已入库的事件证据</div>';
            return;
        }
        container.innerHTML = cards.map((card) => {
            const link = /^https?:\/\//i.test(String(card.url || ""))
                ? `<p><a href="${escapeHtml(card.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(card.urlTitle)}</a></p>`
                : "";
            const link2 = card.url2 && /^https?:\/\//i.test(String(card.url2 || ""))
                ? `<p><a href="${escapeHtml(card.url2)}" target="_blank" rel="noopener noreferrer">${escapeHtml(card.urlTitle2)}</a></p>`
                : "";
            const meta = card.meta ? `<p class="sentiment-evidence-meta">${escapeHtml(card.meta)}</p>` : "";
            return `<article class="sentiment-evidence-card"><h3>${escapeHtml(card.title)}</h3><p>${escapeHtml(card.body)}</p>${meta}${link}${link2}</article>`;
        }).join("");
    }

    function bindTabs() {
        if (state.tabsBound) {
            return;
        }
        state.tabsBound = true;
        document.querySelectorAll(".sentiment-insight-tab").forEach((button) => {
            button.addEventListener("click", () => {
                document.querySelectorAll(".sentiment-insight-tab").forEach((item) => {
                    item.classList.toggle("active", item === button);
                });
                el("sentiment-timeline-list").hidden = button.dataset.tab !== "timeline";
                el("sentiment-evidence-list").hidden = button.dataset.tab !== "evidence";
            });
        });
    }

    async function fetchMarketBars(code, from, to) {
        const params = new URLSearchParams({ code, interval: state.interval, adjust: state.adjust, from: String(from), to: String(to), limit: "5000" });
        const response = await fetch(`${API_BASE_URL}/api/market/bars?${params}`, { cache: "no-store" });
        const payload = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(payload?.error?.message || `接口请求失败 (${response.status})`);
        return payload;
    }

    async function fetchPeakValleySignals(code, from, to) {
        if (state.interval !== "1day") return null;
        const params = new URLSearchParams({
            code,
            interval: "1day",
            factor: PEAK_VALLEY_FACTOR_NAME,
            from: String(from),
            to: String(to),
            limit: "5000",
        });
        return apiJson(`/api/market/signal?${params}`, true);
    }

    async function fetchPeakValleyEvents(code, from, to) {
        if (state.interval !== "1day") return null;
        const params = new URLSearchParams({ code, from: String(from), to: String(to) });
        return apiJson(`/api/market/peak-valley-events?${params}`, true);
    }

    function mergeBars(incoming) {
        const byTime = new Map(state.bars.map((bar) => [Number(bar.time), bar]));
        (Array.isArray(incoming) ? incoming : []).forEach((bar) => byTime.set(Number(bar.time), bar));
        state.bars = [...byTime.values()].sort((a, b) => Number(a.time) - Number(b.time));
    }

    function mergePeakValleySignals(incoming) {
        const byTime = new Map(state.peakValleySignals.map((point) => [Number(point.time), point]));
        (Array.isArray(incoming) ? incoming : []).forEach((point) => byTime.set(Number(point.time), point));
        state.peakValleySignals = [...byTime.values()].sort((a, b) => Number(a.time) - Number(b.time));
    }

    function mergePeakValleyEvents(incoming) {
        const eventKey = (event) => [
            day(event.signal_date),
            event.signal_type || "",
            event.key_driver || "",
            event.source_url_1 || "",
            event.source_url_2 || "",
        ].join("|");
        const byKey = new Map(state.peakValleyEvents.map((event) => [eventKey(event), event]));
        (Array.isArray(incoming) ? incoming : []).forEach((event) => byKey.set(eventKey(event), event));
        state.peakValleyEvents = [...byKey.values()].sort((left, right) =>
            day(left.signal_date).localeCompare(day(right.signal_date))
        );
    }

    function rebuildTimelineRecords(code) {
        const factorStages = buildPeakValleyRecords(code);
        state.records = factorStages.length ? factorStages : deriveLocalStages(code);
    }

    async function loadOlderBars(code) {
        if (state.loadingHistory || state.historyExhausted || !state.bars.length) return;
        state.loadingHistory = true;
        try {
            const windowDays = state.interval === "1min" ? MINUTE_HISTORY_WINDOW_DAYS : HISTORY_WINDOW_DAYS;
            for (let round = 0; round < 5; round += 1) {
                const first = Number(state.bars[0].time);
                const beforeLength = state.bars.length;
                const range = state.chart?.timeScale().getVisibleLogicalRange();
                const payload = await fetchMarketBars(code, first - windowDays * DAY_SECONDS, first - (state.interval === "1min" ? 60 : DAY_SECONDS));
                const incoming = Array.isArray(payload?.bars) ? payload.bars : [];
                if (!incoming.length) { state.historyExhausted = true; break; }
                const [factorPayload, eventsPayload] = await Promise.all([
                    fetchPeakValleySignals(code, first - windowDays * DAY_SECONDS, first - DAY_SECONDS),
                    fetchPeakValleyEvents(code, first - windowDays * DAY_SECONDS, first - DAY_SECONDS),
                ]);
                mergeBars(incoming);
                mergePeakValleySignals(factorPayload?.signals);
                mergePeakValleyEvents(eventsPayload?.events);
                const addedCount = state.bars.length - beforeLength;
                renderBars();
                if (range && addedCount > 0) state.chart.timeScale().setVisibleLogicalRange({ from: range.from + addedCount, to: range.to + addedCount });
                if (addedCount <= 0) { state.historyExhausted = true; break; }
                if (!range || range.from + addedCount > 8) break;
            }
            updateChartBoundaries(state.chart?.timeScale().getVisibleLogicalRange());
            rebuildTimelineRecords(code);
            updateMarkers();
            renderTimeline();
            renderEvidence();
        } finally { state.loadingHistory = false; }
    }

    function bindControls() {
        if (state.controlsBound) return;
        state.controlsBound = true;
        bindKeyboardZoom();
        state.interval = el("interval-select")?.value || state.interval;
        state.adjust = el("adjust-mode-select")?.value || state.adjust;
        const input = el("code-input");
        const list = el("code-suggestions");
        let timer;
        const search = async () => {
            const q = normalizeCode(input.value);
            if (!q) { list.classList.remove("show"); return; }
            try {
                const payload = await apiJson(`/api/market/codes/search?${new URLSearchParams({ q, interval: state.interval, limit: "5" })}`);
                const items = Array.isArray(payload?.items) ? payload.items : [];
                list.innerHTML = items.map((item) => `<li data-code="${escapeHtml(item.code)}">${escapeHtml(item.name || item.code)} (${escapeHtml(item.code)})</li>`).join("");
                list.classList.toggle("show", items.length > 0);
                list.querySelectorAll("li").forEach((li) => li.addEventListener("mousedown", (event) => { event.preventDefault(); input.value = li.dataset.code; list.classList.remove("show"); loadCode(input.value); }));
            } catch { list.classList.remove("show"); }
        };
        input.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(search, 250); });
        input.addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); list.classList.remove("show"); loadCode(input.value); } });
        el("interval-select")?.addEventListener("change", () => { state.interval = el("interval-select").value; loadCode(input.value); });
        el("adjust-mode-select")?.addEventListener("change", () => { state.adjust = el("adjust-mode-select").value; loadCode(input.value); });
    }

    function renderBars() {
        if (!state.candleSeries) return;
        state.candleSeries.setData(state.bars.map((bar, index) => {
            const previousClose = Number(state.bars[index - 1]?.close);
            const comparisonPrice = Number.isFinite(previousClose) ? previousClose : Number(bar.open);
            const color = Number(bar.close) >= comparisonPrice ? "#ef5350" : "#26a69a";
            return { time: Number(bar.time), open: Number(bar.open), high: Number(bar.high), low: Number(bar.low), close: Number(bar.close), color, wickColor: color, borderColor: color };
        }));
        state.volumeSeries.setData(state.bars.map((bar, index) => {
            const previousClose = Number(state.bars[index - 1]?.close);
            const comparisonPrice = Number.isFinite(previousClose) ? previousClose : Number(bar.open);
            const close = Number(bar.close);
            return { time: Number(bar.time), value: Number(bar.volume), color: close === comparisonPrice ? "#ffffff" : close > comparisonPrice ? "#ef5350" : "#26a69a" };
        }));
    }

    async function loadCode(rawCode) {
        const code = normalizeCode(rawCode);
        if (!code) {
            return;
        }
        const requestSequence = ++state.requestSequence;
        const status = el("sentiment-data-status");
        const empty = el("sentiment-chart-empty");
        state.statusBase = `正在读取本地${state.interval === "1min" ? "分钟线" : "日线"}`;
        status.textContent = state.statusBase;
        empty.hidden = true;

        const now = alignTimestamp(Math.floor(Date.now() / 1000));
        const lookbacks = state.interval === "1min"
            ? [MINUTE_INITIAL_LOOKBACK_DAYS, 30, 180, 730]
            : [INITIAL_LOOKBACK_DAYS, 730, 1825];

        try {
            const namePromise = resolveSecurityName(code);
            let market = null;
            let lastError = null;
            for (const lookbackDays of lookbacks) {
                try {
                    market = await fetchMarketBars(code, now - lookbackDays * DAY_SECONDS, now);
                    if (Array.isArray(market?.bars) && market.bars.length) break;
                } catch (error) { lastError = error; }
            }
            if (!market && lastError) throw lastError;
            const name = await namePromise;
            if (requestSequence !== state.requestSequence) {
                return;
            }
            state.bars = Array.isArray(market?.bars) ? market.bars : [];
            state.peakValleySignals = [];
            state.peakValleyEvents = [];
            state.historyExhausted = false;
            initChart();
            bindControls();
            state.candleSeries.setData(state.bars.map((bar, index) => {
                const previousClose = Number(state.bars[index - 1]?.close);
                const comparisonPrice = Number.isFinite(previousClose) ? previousClose : Number(bar.open);
                const color = Number(bar.close) >= comparisonPrice ? "#ef5350" : "#26a69a";
                return {
                    time: Number(bar.time),
                    open: Number(bar.open),
                    high: Number(bar.high),
                    low: Number(bar.low),
                    close: Number(bar.close),
                    color,
                    wickColor: color,
                    borderColor: color,
                };
            }));
            state.volumeSeries.setData(state.bars.map((bar, index) => {
                const previousClose = Number(state.bars[index - 1]?.close);
                const comparisonPrice = Number.isFinite(previousClose) ? previousClose : Number(bar.open);
                const close = Number(bar.close);
                return {
                    time: Number(bar.time),
                    value: Number(bar.volume),
                    color: close === comparisonPrice ? "#ffffff" : close > comparisonPrice ? "#ef5350" : "#26a69a",
                };
            }));
            el("sentiment-chart-title").textContent = `${name} (${code}) ${state.interval === "1min" ? "分时" : "日 K"}`;
            empty.hidden = state.bars.length > 0;

            let peakValleyPayload = null;
            let peakValleyEventsPayload = null;
            try {
                [peakValleyPayload, peakValleyEventsPayload] = await Promise.all([
                    fetchPeakValleySignals(code, Number(state.bars[0]?.time || now), now),
                    fetchPeakValleyEvents(code, Number(state.bars[0]?.time || now), now),
                ]);
            } catch {
                peakValleyPayload = null;
                peakValleyEventsPayload = null;
            }
            if (requestSequence !== state.requestSequence) {
                return;
            }
            state.peakValleySignals = Array.isArray(peakValleyPayload?.signals) ? peakValleyPayload.signals : [];
            state.peakValleyEvents = Array.isArray(peakValleyEventsPayload?.events) ? peakValleyEventsPayload.events : [];
            rebuildTimelineRecords(code);
            updateMarkers();
            renderTimeline();
            renderEvidence();
            // 量化因子页默认展示最近约 100 根 K 线，保留全量数据供时间线定位。
            if (state.bars.length) {
                const maxIndex = state.bars.length - 1;
                const visibleBars = Math.min(100, state.bars.length);
                state.chart.timeScale().setVisibleLogicalRange({
                    from: Math.max(0, maxIndex - visibleBars * 0.8),
                    to: maxIndex + visibleBars * 0.2,
                });
                state.keyboardCrosshairIndex = maxIndex;
                applyKeyboardCrosshair(maxIndex);
            }
            const barUnit = state.interval === "1min" ? "根分钟线" : "个交易日";
            state.statusBase = `已加载 ${state.bars.length} ${barUnit}，${state.peakValleyEvents.length} 条峰谷事件证据`;
            status.textContent = state.statusBase;
        } catch (error) {
            if (requestSequence !== state.requestSequence) {
                return;
            }
            state.bars = [];
            state.peakValleySignals = [];
            state.peakValleyEvents = [];
            state.records = [];
            if (state.candleSeries) {
                state.candleSeries.setData([]);
                state.volumeSeries.setData([]);
                updateMarkers();
            }
            renderTimeline();
            renderEvidence();
            empty.hidden = false;
            state.statusBase = `日线读取失败：${error.message}`;
            status.textContent = state.statusBase;
        }
    }

    window.ChartBoardView = {
        id: "sentiment",
        label: "舆情面",
        init() {
            bindTabs();
            bindControls();
        },
        onCodeChange(code) {
            bindTabs();
            bindControls();
            return loadCode(code);
        },
    };
})();
