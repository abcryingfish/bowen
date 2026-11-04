(function () {
    "use strict";

    const query = new URLSearchParams(window.location.search);
    const state = {
        chart: null,
        series: [],
        resizeHandler: null,
        payload: null,
        dataStatus: null,
        range: "all",
        lineValues: [null, null],
        quantileSettings: { upper: 90, lower: 10, years: 5 },
        priceLines: [],
        dragCleanup: null,
        generation: 0,
    };

    function resolveApiBase() {
        const candidates = [window.MARKET_EP_API_BASE, query.get("api_base"), query.get("api")];
        try {
            candidates.push(localStorage.getItem("RESULTS_API_BASE"));
            candidates.push(localStorage.getItem("API_BASE_URL"));
        } catch (_) {
            // 读取本地配置失败时使用页面地址推断。
        }
        for (const rawValue of candidates) {
            const raw = String(rawValue || "").trim();
            if (!raw) continue;
            try {
                return new URL(/^https?:\/\//i.test(raw) ? raw : `http://${raw}`).origin;
            } catch (_) {
                // 忽略非法覆盖值。
            }
        }
        if (window.location.protocol === "https:") return window.location.origin;
        if (window.location.protocol === "http:") return `http://${window.location.hostname}:8000`;
        return "http://127.0.0.1:8000";
    }

    const API_BASE = resolveApiBase();
    const LINE_STORAGE_KEY = "MARKET_EP_REFERENCE_LINES";
    const QUANTILE_STORAGE_KEY = "MARKET_EP_QUANTILE_SETTINGS";
    const LINE_NAMES = ["上尾区", "下尾区"];

    function percentNumber(value) {
        return String(Number((value * 100).toFixed(2)));
    }

    function saveReferenceLines() {
        try {
            // 保留旧版比值存储格式，已有横线无需迁移。
            localStorage.setItem(LINE_STORAGE_KEY, JSON.stringify(state.lineValues));
        } catch (_) {
            document.getElementById("ep-lines-hint").textContent = "单位：%（5 表示 5%）。可拖动横线，清空输入即移除；浏览器无法保存，设置仅在本次页面有效。";
        }
    }

    function setQuantileMessage(message, isError = false) {
        const result = document.getElementById("ep-quantile-result");
        if (!result) return;
        result.textContent = message;
        result.classList.toggle("is-error", isError);
    }

    function saveQuantileSettings() {
        try {
            localStorage.setItem(QUANTILE_STORAGE_KEY, JSON.stringify(state.quantileSettings));
        } catch (_) {
            setQuantileMessage("浏览器无法保存分位设置；关闭页面后这些选项不会保留。", true);
        }
    }

    function quantile(values, percentile) {
        const sorted = [...values].sort((left, right) => left - right);
        const position = (sorted.length - 1) * percentile / 100;
        const lowerIndex = Math.floor(position);
        const fraction = position - lowerIndex;
        const value = lowerIndex + 1 < sorted.length
            ? sorted[lowerIndex] + (sorted[lowerIndex + 1] - sorted[lowerIndex]) * fraction
            : sorted[lowerIndex];
        // 横线以百分数输入、精度为 0.01 个百分点。
        return Math.round(value * 10000) / 10000;
    }

    function subtractCalendarYears(date, years) {
        const result = new Date(date);
        const month = result.getUTCMonth();
        const day = result.getUTCDate();
        const year = result.getUTCFullYear() - years;
        result.setUTCDate(1);
        result.setUTCFullYear(year);
        result.setUTCMonth(month);
        const lastDay = new Date(Date.UTC(year, month + 1, 0)).getUTCDate();
        result.setUTCDate(Math.min(day, lastDay));
        return result;
    }

    function calculateHistoricalQuantiles() {
        const inputs = ["ep-upper-percentile", "ep-lower-percentile", "ep-quantile-years"]
            .map((id) => document.getElementById(id));
        if (inputs.some((input) => !input.value || !input.validity.valid)) {
            setQuantileMessage("请填写有效的上尾/下尾百分位和回溯年数。", true);
            return;
        }
        const upper = Number(inputs[0].value);
        const lower = Number(inputs[1].value);
        const years = Number(inputs[2].value);
        if (!Number.isFinite(upper) || !Number.isFinite(lower)
            || upper < 0 || upper > 100 || lower < 0 || lower > 100 || upper <= lower
            || !Number.isInteger(years) || years < 1 || years > 100) {
            setQuantileMessage("请检查设置：上尾百分位应大于下尾百分位，回溯年数须为 1–100 的整数。", true);
            return;
        }
        state.quantileSettings = { upper, lower, years };
        saveQuantileSettings();

        const points = state.payload?.points || [];
        const latestPoint = points[points.length - 1];
        if (!latestPoint?.date) {
            setQuantileMessage("E/P 历史数据尚未加载，暂时无法计算。", true);
            return;
        }
        const endDate = new Date(`${latestPoint.date}T00:00:00Z`);
        const startDate = subtractCalendarYears(endDate, years);
        const selected = points.filter((point) => {
            if (!point.date || !isFiniteNumber(point.ep_including_losses)) return false;
            const date = new Date(`${point.date}T00:00:00Z`);
            return date >= startDate && date <= endDate;
        });
        if (!selected.length) {
            setQuantileMessage("所选回溯区间内没有可用的全市场 E/P 数据。", true);
            return;
        }

        const values = selected.map((point) => Number(point.ep_including_losses));
        state.lineValues = [quantile(values, upper), quantile(values, lower)];
        document.getElementById("ep-line-1").value = percentNumber(state.lineValues[0]);
        document.getElementById("ep-line-2").value = percentNumber(state.lineValues[1]);
        updateReferenceLines();
        saveReferenceLines();
        setQuantileMessage(
            `${startDate.toISOString().slice(0, 10)} 至 ${latestPoint.date}，${selected.length} 个有效交易日：上尾 P${upper} = ${percentNumber(state.lineValues[0])}%，下尾 P${lower} = ${percentNumber(state.lineValues[1])}%。结果已填入共用横线，可继续拖动或手动修改。`
        );
    }

    function referenceAutoscale(original) {
        const info = original();
        if (!info) return info;
        for (const value of state.lineValues) {
            if (value === null) continue;
            info.priceRange.minValue = Math.min(info.priceRange.minValue, value);
            info.priceRange.maxValue = Math.max(info.priceRange.maxValue, value);
        }
        return info;
    }

    function updateReferenceLines() {
        updateModelStatus();
        const series = state.series[0];
        if (!series) return;
        state.lineValues.forEach((value, index) => {
            if (value === null) {
                if (state.priceLines[index]) series.removePriceLine(state.priceLines[index]);
                state.priceLines[index] = null;
                return;
            }
            if (state.priceLines[index]) {
                state.priceLines[index].applyOptions({ price: value });
                return;
            }
            state.priceLines[index] = series.createPriceLine({
                price: value, color: ["#e5ad51", "#b794f4"][index],
                lineWidth: 1, lineStyle: window.LightweightCharts.LineStyle.Dashed,
                axisLabelVisible: true, title: LINE_NAMES[index],
            });
        });
        // 横线也参与纵轴缩放，避免输入超出曲线范围的数值后看不到横线。
        series.applyOptions({ autoscaleInfoProvider: referenceAutoscale });
    }

    function bindLineDragging(mount) {
        let drag = null;
        const series = state.series[0];
        const chart = state.chart;
        const pointY = (event) => event.clientY - mount.getBoundingClientRect().top;
        function hitLine(event) {
            const y = pointY(event);
            if (y < 0 || y > chart.paneSize().height) return -1;
            let nearest = -1;
            let distance = event.pointerType === "touch" ? 18 : 9;
            state.lineValues.forEach((value, index) => {
                if (value === null) return;
                const coordinate = series.priceToCoordinate(value);
                if (coordinate !== null && Math.abs(coordinate - y) < distance) {
                    nearest = index;
                    distance = Math.abs(coordinate - y);
                }
            });
            return nearest;
        }
        function finish() {
            if (!drag) return;
            const previous = drag;
            drag = null;
            if (mount.hasPointerCapture(previous.pointerId)) mount.releasePointerCapture(previous.pointerId);
            chart.applyOptions({ handleScroll: previous.scroll, handleScale: previous.scale });
            series.priceScale().applyOptions({ autoScale: previous.autoScale });
            mount.style.cursor = "";
            saveReferenceLines();
            if (previous.moved) setQuantileMessage("横线已手动拖动；仍可按上方分位设置重新计算并应用。");
        }
        function down(event) {
            if (drag || event.button !== 0 || !event.isPrimary) return;
            const index = hitLine(event);
            if (index < 0) return;
            event.preventDefault();
            event.stopImmediatePropagation();
            drag = {
                index, pointerId: event.pointerId,
                moved: false,
                autoScale: series.priceScale().options().autoScale,
                scroll: structuredClone(chart.options().handleScroll),
                scale: structuredClone(chart.options().handleScale),
                offset: pointY(event) - series.priceToCoordinate(state.lineValues[index]),
            };
            // 拖动期间固定纵轴，避免自动缩放造成横线跳动。
            series.priceScale().applyOptions({ autoScale: false });
            chart.applyOptions({ handleScroll: false, handleScale: false });
            mount.setPointerCapture(event.pointerId);
            mount.style.cursor = "ns-resize";
        }
        function move(event) {
            if (!drag) {
                mount.style.cursor = hitLine(event) >= 0 ? "ns-resize" : "";
                return;
            }
            if (event.pointerId !== drag.pointerId) return;
            event.preventDefault();
            event.stopImmediatePropagation();
            const y = Math.max(0, Math.min(chart.paneSize().height, pointY(event) - drag.offset));
            const value = series.coordinateToPrice(y);
            if (value === null || !Number.isFinite(value)) return;
            state.lineValues[drag.index] = Math.round(value * 10000) / 10000;
            drag.moved = true;
            document.getElementById(`ep-line-${drag.index + 1}`).value = percentNumber(state.lineValues[drag.index]);
            updateReferenceLines();
        }
        function up(event) {
            if (!drag || event.pointerId !== drag.pointerId) return;
            event.preventDefault();
            event.stopImmediatePropagation();
            finish();
        }
        function leave() { if (!drag) mount.style.cursor = ""; }
        const listeners = { pointerdown: down, pointermove: move, pointerup: up, pointercancel: up, lostpointercapture: finish, pointerleave: leave };
        Object.entries(listeners).forEach(([name, handler]) => mount.addEventListener(name, handler, { capture: true, passive: false }));
        window.addEventListener("blur", finish);
        state.dragCleanup = () => {
            finish();
            Object.entries(listeners).forEach(([name, handler]) => mount.removeEventListener(name, handler, true));
            window.removeEventListener("blur", finish);
            mount.style.cursor = "";
        };
    }

    function bindReferenceLines() {
        try {
            const saved = JSON.parse(localStorage.getItem(QUANTILE_STORAGE_KEY));
            if (saved && typeof saved === "object") {
                const upper = Number(saved.upper);
                const lower = Number(saved.lower);
                const years = Number(saved.years);
                if (Number.isFinite(upper) && upper >= 0 && upper <= 100) state.quantileSettings.upper = upper;
                if (Number.isFinite(lower) && lower >= 0 && lower <= 100) state.quantileSettings.lower = lower;
                if (Number.isInteger(years) && years >= 1 && years <= 100) state.quantileSettings.years = years;
            }
        } catch (_) {
            // 设置损坏或不可访问时，使用页面默认值。
        }
        document.getElementById("ep-upper-percentile").value = state.quantileSettings.upper;
        document.getElementById("ep-lower-percentile").value = state.quantileSettings.lower;
        document.getElementById("ep-quantile-years").value = state.quantileSettings.years;
        ["ep-upper-percentile", "ep-lower-percentile", "ep-quantile-years"].forEach((id) => {
            document.getElementById(id).addEventListener("input", () => {
                const inputs = ["ep-upper-percentile", "ep-lower-percentile", "ep-quantile-years"]
                    .map((inputId) => document.getElementById(inputId));
                if (inputs.some((input) => !input.value || !input.validity.valid)) return;
                if (Number(inputs[0].value) <= Number(inputs[1].value)) {
                    setQuantileMessage("上尾百分位应大于下尾百分位；修正后设置会自动保存。", true);
                    return;
                }
                state.quantileSettings = {
                    upper: Number(inputs[0].value), lower: Number(inputs[1].value), years: Number(inputs[2].value),
                };
                saveQuantileSettings();
                setQuantileMessage("分位设置已保存；点击“计算并应用”后将更新共用横线。");
            });
        });
        document.getElementById("ep-quantile-apply")?.addEventListener("click", calculateHistoricalQuantiles);

        try {
            const saved = JSON.parse(localStorage.getItem(LINE_STORAGE_KEY));
            if (Array.isArray(saved)) {
                state.lineValues = [0, 1].map((index) =>
                    typeof saved[index] === "number" && Number.isFinite(saved[index]) ? saved[index] : null);
            }
        } catch (_) {
            // 损坏或不可访问的设置不影响图表。
        }
        state.lineValues.forEach((value, index) => {
            const input = document.getElementById(`ep-line-${index + 1}`);
            input.value = value === null ? "" : percentNumber(value);
            input.addEventListener("input", () => {
                if (!input.validity.valid) return;
                state.lineValues[index] = input.value === "" ? null : input.valueAsNumber / 100;
                updateReferenceLines();
                saveReferenceLines();
                setQuantileMessage("横线已手动修改；仍可按上方分位设置重新计算并应用。");
            });
        });
    }

    function formatPercent(value) {
        const number = value === null || value === undefined || value === "" ? NaN : Number(value);
        return Number.isFinite(number) ? `${(number * 100).toFixed(2)}%` : "--";
    }

    function isFiniteNumber(value) {
        return value !== null && value !== undefined && value !== "" && Number.isFinite(Number(value));
    }

    function rangeStartDate(range) {
        if (range === "all") return null;
        const years = Number(range);
        if (!Number.isFinite(years)) return null;
        const date = new Date();
        date.setFullYear(date.getFullYear() - years);
        return date;
    }

    function updatePeriod(points) {
        const subtitle = document.getElementById("ep-period");
        if (!subtitle) return;
        if (!points.length) {
            subtitle.textContent = "当前区间暂无 E/P 数据";
            return;
        }
        subtitle.textContent = `${points[0].date} — ${points[points.length - 1].date} · ${points.length} 个交易日`;
    }

    function setStatus(status) {
        state.dataStatus = status;
        const box = document.getElementById("data-status");
        const text = document.getElementById("data-status-text");
        if (!box || !text) return;
        const ok = Boolean(status?.ok);
        const statusText = ok ? "数据正常" : (status?.message || "数据异常");
        box.classList.toggle("is-ok", ok);
        box.classList.toggle("is-error", !ok);
        box.title = statusText;
        text.textContent = statusText;
        updateModelStatus();
    }

    function updateModelStatus() {
        if (!state.dataStatus) return;
        const led = document.getElementById("market-ep-led");
        const row = document.getElementById("market-ep-model");
        if (!led || !row) return;
        // 使用完整数据的最新值，不受图表周期、缩放或十字光标影响。
        const points = state.payload?.points || [];
        const latest = points[points.length - 1]?.ep_including_losses;
        const valid = isFiniteNumber(latest) && latest !== "";
        const configured = state.lineValues.every((value) => typeof value === "number" && Number.isFinite(value));
        const lower = Math.min(...state.lineValues);
        const upper = Math.max(...state.lineValues);
        const outside = valid && configured && (Number(latest) < lower || Number(latest) > upper);
        const dataOk = Boolean(state.dataStatus.ok) && valid;
        const alert = dataOk && outside;
        let message;
        if (!dataOk) message = state.dataStatus.ok ? "最新 E/P 数据无效" : (state.dataStatus.message || "数据异常");
        else if (alert) message = `最新 E/P ${formatPercent(latest)} 位于两条横线之外，区间提醒`;
        else if (!configured) message = "数据正常；请设置上尾区和下尾区以启用区间提醒";
        else message = `最新 E/P ${formatPercent(latest)} 位于两条横线之间或边界上`;
        led.classList.toggle("is-ok", dataOk && !alert);
        led.classList.toggle("is-error", !dataOk || alert);
        row.classList.toggle("is-alert", alert);
        row.title = `全市场 E/P：${message}`;
        row.setAttribute("aria-label", row.title);
        const modelBox = row.querySelector(".model-status-box");
        if (modelBox) modelBox.title = message;
    }

    function chartOptions() {
        return {
            autoSize: true,
            layout: { background: { color: "transparent" }, textColor: "#aebbd0", fontSize: 10, attributionLogo: false },
            grid: { vertLines: { color: "rgba(120, 145, 185, .09)" }, horzLines: { color: "rgba(120, 145, 185, .09)" } },
            rightPriceScale: { borderColor: "rgba(151, 174, 214, .18)", scaleMargins: { top: 0.1, bottom: 0.12 } },
            timeScale: { borderColor: "rgba(151, 174, 214, .18)", timeVisible: false, rightOffset: 3, fixLeftEdge: true, fixRightEdge: true },
            crosshair: {
                mode: window.LightweightCharts.CrosshairMode.Normal,
                vertLine: { color: "rgba(84, 232, 242, .44)", style: window.LightweightCharts.LineStyle.Dashed, labelBackgroundColor: "#236b83" },
                horzLine: { color: "rgba(84, 232, 242, .3)", style: window.LightweightCharts.LineStyle.Dashed, labelBackgroundColor: "#236b83" },
            },
            handleScroll: { mouseWheel: true, pressedMouseMove: true },
            handleScale: { axisPressedMouseMove: true, mouseWheel: true, pinch: true },
        };
    }

    function destroyChart() {
        if (state.dragCleanup) {
            state.dragCleanup();
            state.dragCleanup = null;
        }
        if (state.resizeHandler) {
            window.removeEventListener("resize", state.resizeHandler);
            state.resizeHandler = null;
        }
        if (state.chart) state.chart.remove();
        state.chart = null;
        state.series = [];
        state.priceLines = [];
    }

    function renderChart() {
        const mount = document.getElementById("ep-chart");
        if (!mount) return;
        destroyChart();
        mount.textContent = "";
        if (!state.payload || !window.LightweightCharts) {
            mount.innerHTML = '<div class="chart-placeholder">E/P 图表组件不可用</div>';
            return;
        }
        const start = rangeStartDate(state.range);
        const points = (state.payload.points || []).filter((point) => !start || new Date(`${point.date}T00:00:00`) >= start);
        updatePeriod(points);
        if (!points.length) {
            mount.innerHTML = '<div class="chart-placeholder">当前区间暂无 E/P 数据</div>';
            return;
        }
        state.chart = window.LightweightCharts.createChart(mount, chartOptions());
        const including = state.chart.addSeries(window.LightweightCharts.LineSeries, {
            color: "#2962ff", lineWidth: 2, priceLineVisible: false, lastValueVisible: false, title: "",
            priceFormat: { type: "custom", minMove: 0.01, formatter: percentNumber },
            autoscaleInfoProvider: referenceAutoscale,
        });
        const toData = (field) => points
            .filter((point) => isFiniteNumber(point[field]))
            .map((point) => ({ time: Number(point.time), value: Number(point[field]) }));
        including.setData(toData("ep_including_losses"));
        state.series = [including];
        updateReferenceLines();
        bindLineDragging(mount);
        state.chart.timeScale().fitContent();
        state.resizeHandler = () => state.chart?.applyOptions({ width: mount.clientWidth, height: mount.clientHeight });
        window.addEventListener("resize", state.resizeHandler, { passive: true });
    }

    function updateSummary(payload) {
        const points = payload?.points || [];
        const latest = points[points.length - 1];
        const status = payload?.status || {};
        document.getElementById("ep-latest").textContent = formatPercent(latest?.ep_including_losses);
        document.getElementById("ep-coverage").textContent = formatPercent(latest?.profit_cap_coverage);
        setStatus(status);
    }

    async function loadData(refresh = false) {
        const generation = ++state.generation;
        const button = document.getElementById("ep-refresh");
        button.disabled = true;
        try {
            const params = new URLSearchParams({ points: "5000" });
            if (refresh) params.set("refresh", "1");
            const response = await fetch(`${API_BASE}/api/market/research/ep?${params}`, { cache: "no-store" });
            const payload = await response.json();
            if (!response.ok) throw new Error(payload.error?.message || `HTTP ${response.status}`);
            if (generation !== state.generation) return;
            state.payload = payload;
            document.getElementById("ep-quantile-apply").disabled = false;
            updateSummary(payload);
            renderChart();
        } catch (error) {
            if (generation !== state.generation) return;
            state.payload = null;
            document.getElementById("ep-quantile-apply").disabled = true;
            setQuantileMessage("数据读取失败，暂时无法计算历史分位线。", true);
            destroyChart();
            document.getElementById("ep-period").textContent = `读取失败：${error.message}`;
            document.getElementById("ep-latest").textContent = "--";
            document.getElementById("ep-coverage").textContent = "--";
            setStatus({ ok: false, message: "数据读取失败" });
            document.getElementById("ep-chart").innerHTML = '<div class="chart-placeholder">全市场 E/P 数据读取失败</div>';
        } finally {
            if (generation === state.generation) button.disabled = false;
        }
    }

    function bindControls() {
        bindReferenceLines();
        document.querySelectorAll("[data-ep-range]").forEach((button) => {
            button.addEventListener("click", () => {
                state.range = button.dataset.epRange || "all";
                document.querySelectorAll("[data-ep-range]").forEach((item) => {
                    const active = item === button;
                    item.classList.toggle("is-active", active);
                    item.setAttribute("aria-pressed", String(active));
                });
                renderChart();
            });
        });
        document.getElementById("ep-refresh")?.addEventListener("click", () => loadData(true));
        document.getElementById("market-ep-model")?.addEventListener("click", () => {
            document.getElementById("ep-chart")?.scrollIntoView({ behavior: "smooth", block: "start" });
        });
    }

    function init() {
        bindControls();
        loadData();
    }

    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init, { once: true });
    else init();
})();
