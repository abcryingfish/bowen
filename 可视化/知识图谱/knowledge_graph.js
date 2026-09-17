(() => {
  "use strict";

  const TYPE_NAMES = {
    Analysis: "分析", DataSnapshot: "数据快照", Entity: "实体", Event: "事件",
    ImpactClaim: "影响主张", ImpactWindow: "影响窗口", Index: "指数",
    IndustryIndicator: "产业指标", MacroObservation: "宏观观测", Sector: "板块",
    Source: "资料", SourcePublisher: "发布方", Stage: "阶段", Stock: "股票",
  };
  const RELATION_NAMES = {
    AFFECTS: "影响", BENCHMARKED_AGAINST: "对标", CANDIDATE_EXPLAINS: "候选解释",
    CITES: "引用", CONTEXT_FOR: "提供背景", CONTRADICTS: "反驳", DERIVED_FROM: "派生自",
    FRAMES: "界定", GENERATED_FROM: "生成自", GENERATES: "生成", HAS_IMPACT_WINDOW: "影响窗口",
    HAS_STAGE: "包含阶段", MEMBER_OF: "属于", PROVIDES: "提供", PUBLISHES: "发布",
    RELATED_TO: "相关", REPRESENTED_BY_INDEX: "由指数代表", SUMMARIZES: "总结",
    SUPPORTS: "支持", TARGETS: "作用于",
  };
  const PROPERTY_NAMES = {
    analysis_date: "分析日期", start_date: "开始日期", end_date: "结束日期", canonical_name: "标准名称", code: "代码", confidence: "置信度",
    confidence_score: "置信度", data_cutoff: "数据截止", description: "说明", detail: "关系说明",
    direction: "影响方向", entity_id: "实体 ID", event_date: "事件日期", event_title: "事件标题",
    claim_label: "主张概括", driver_label: "驱动因素", graph_id: "图谱 ID", impact_direction: "影响方向", name: "名称", notes: "备注",
    relationship_id: "关系 ID", relationship_type: "关系类型", sector_name: "板块名称",
    source: "来源", source_url: "来源链接", stock_code: "股票代码", stock_name: "股票名称",
    summary: "摘要", title: "标题", valid_from: "有效起点", valid_to: "有效终点", stage_type: "阶段类型",
    period_start: "阶段起点", period_end: "阶段终点", return_rate: "阶段收益率", sector_return_rate: "板块收益率",
    market_return_rate: "市场收益率", excess_vs_market: "相对市场超额", max_drawdown: "最大回撤", volatility: "波动率",
    trading_days: "交易日数", stage_method: "阶段识别方法", event_id: "事件 ID", event_name: "事件名称",
  };
  const PALETTE = [
    ["#e4f1e9", "#2e7952"], ["#e5eef7", "#356d9a"], ["#f7ebdf", "#a76329"],
    ["#f5e4e3", "#a14b44"], ["#ece8f2", "#655382"], ["#e8eeee", "#4e7071"],
    ["#f3efd9", "#857323"], ["#e9e6df", "#716552"],
  ];

  const elements = {
    canvas: document.getElementById("graph-canvas"), loading: document.getElementById("loading-state"),
    columnHeaders: document.getElementById("column-headers"),
    empty: document.getElementById("empty-state"), search: document.getElementById("search-input"),
    center: document.getElementById("center-input"), centerOptions: document.getElementById("center-options"),
    type: document.getElementById("type-filter"), relation: document.getElementById("relation-filter"),
    layoutMode: document.getElementById("layout-mode"), zoomSlider: document.getElementById("zoom-slider"),
    previewButton: document.getElementById("preview-button"), previewExit: document.getElementById("preview-exit"),
    zoomValue: document.getElementById("zoom-value"),
    nodeCount: document.getElementById("node-count"), edgeCount: document.getElementById("edge-count"),
    connection: document.getElementById("connection-state"), legend: document.getElementById("legend"),
    visibilityButton: document.getElementById("visibility-button"), visibilityPanel: document.getElementById("visibility-panel"),
    detailContent: document.getElementById("detail-content"),
    detailPanel: document.getElementById("detail-panel"),
    detailBack: document.getElementById("detail-back"),
    detailType: document.getElementById("detail-type"), detailTitle: document.getElementById("detail-title"),
    detailId: document.getElementById("detail-id"), propertyList: document.getElementById("property-list"),
    detailActions: document.getElementById("detail-actions"), expand: document.getElementById("expand-button"),
    marketSnapshot: document.getElementById("market-snapshot"),
    marketSnapshotDate: document.getElementById("market-snapshot-date"),
    marketSnapshotClose: document.getElementById("market-snapshot-close"),
    marketSnapshotChange: document.getElementById("market-snapshot-change"),
    marketSnapshotStatus: document.getElementById("market-snapshot-status"),
    annotationEditor: document.getElementById("annotation-editor"),
    annotationNote: document.getElementById("annotation-note"),
    annotationStatus: document.getElementById("annotation-status"),
    annotationSave: document.getElementById("annotation-save"),
    annotationDelete: document.getElementById("annotation-delete"),
    passwordGate: document.getElementById("password-gate"), passwordForm: document.getElementById("password-form"),
    passwordInput: document.getElementById("neo4j-password"), passwordError: document.getElementById("password-error"),
  };
  const state = { cy: null, selected: null, detailHistory: [], detailMode: "", activeColumnType: "", detailRevision: 0, annotationId: "", annotationRequestId: 0, marketRequest: null, typeColors: new Map(), currentData: null, visibleData: null, expandedData: null, currentQuery: "", focusId: "", centerChoices: new Map(), centerItems: [], centerActiveIndex: -1, centerTimer: null, centerRequestId: 0, resizeTimer: null, password: "", graphRequest: null, viewZoomMin: 0.12, viewZoomMax: 2.4, preview: null, hiddenTypes: new Set(JSON.parse(localStorage.getItem("kg-hidden-types") || "[]")), hiddenRelations: new Set(JSON.parse(localStorage.getItem("kg-hidden-relations") || "[]")) };

  function apiBase() {
    const requestedPort = new URLSearchParams(location.search).get("api_port");
    const protocol = location.protocol === "https:" ? "https:" : "http:";
    if (requestedPort && /^\d{2,5}$/.test(requestedPort)) return `${protocol}//${location.hostname || "127.0.0.1"}:${requestedPort}`;
    if (location.port === "8000") return location.origin;
    return `${protocol}//${location.hostname || "127.0.0.1"}:8000`;
  }

  function stableColor(type) {
    if (!state.typeColors.has(type)) {
      let hash = 0;
      for (const char of type) hash = ((hash << 5) - hash + char.charCodeAt(0)) | 0;
      state.typeColors.set(type, PALETTE[Math.abs(hash) % PALETTE.length]);
    }
    return state.typeColors.get(type);
  }

  const friendlyType = (type) => TYPE_NAMES[type] || type || "实体";
  const friendlyRelation = (type) => RELATION_NAMES[type] || type || "关系";
  const truncate = (value, length = 32) => {
    const text = String(value ?? "").replace(/\s+/g, " ").trim();
    return text.length > length ? `${text.slice(0, length)}…` : text;
  };

  function displayName(node) {
    const value = node?.display_name ?? node?.properties?.display_name;
    return String(value ?? "").replace(/\s+/g, " ").trim();
  }

  function graphNodeKey(node) {
    const type = String(node?.type || "");
    const properties = node?.properties || {};
    if (type === "Stock") {
      const code = String(properties.code || properties.stock_code || node?.code || node?.identifier || "")
        .trim().toUpperCase();
      if (code) return `Stock:${code}`;
      const match = String(node?.id || "").match(/stock:([^:]+)$/i);
      if (match) return `Stock:${match[1].toUpperCase()}`;
    }
    return String(node?.id || node?.graph_id || node?.identifier || `${type}:${displayName(node)}`);
  }

  function uniqueGraphNodes(nodes) {
    return [...new Map((nodes || []).filter((node) => String(node?.type || "").replace(/[\s_-]/g, "").toLowerCase() !== "movewindow")
      .map((node) => [graphNodeKey(node), node])).values()];
  }

  const nodeText = (node) => displayName(node) || String(node?.title ?? "").trim();

  function summaryLines(properties) {
    const priority = [
      "summary", "description", "event_date", "analysis_date", "direction", "impact_direction",
      "stage_type", "latest_close", "return_20d_pct", "confidence_score", "source",
    ];
    const ignored = new Set(["canonical_name", "name", "title", "event_title", "stock_name", "sector_name", "graph_id", "entity_id", "code", "stock_code"]);
    const keys = [...priority.filter((key) => properties[key] !== undefined), ...Object.keys(properties).filter((key) => !priority.includes(key) && !ignored.has(key))];
    return [...new Set(keys)].slice(0, 2).map((key) => `${PROPERTY_NAMES[key] || key}: ${truncate(properties[key], 30)}`);
  }

  function cardLabel(node) {
    if (node.type === "Stage") {
      return "";
    }
    const name = displayName(node) || String(node?.title ?? "").trim();
    if (node.type === "Stock" || node.type === "Sector") {
      const code = node.identifier || "";
      const parts = [friendlyType(node.type)];
      if (code) parts.push(`· ${truncate(code, 18)}`);
      if (name) parts.push(truncate(name, 30));
      return parts.join(" ");
    }
    if (name) return truncate(name, 42);
    const header = node.identifier ? `${friendlyType(node.type)} · ${truncate(node.identifier, 18)}` : friendlyType(node.type);
    return [header, truncate(node.title, 30)].join("\n");
  }

  function nodeCardMetrics(label) {
    const measureLine = (line) => [...line].reduce((width, char) => {
      if (/\s/.test(char)) return width + 4;
      return width + (/^[\x00-\x7F]$/.test(char) ? 7 : 12);
    }, 0);
    const measuredLines = String(label || "").split("\n").map(measureLine);
    const contentWidth = Math.max(24, ...measuredLines);
    const width = Math.round(Math.min(204, Math.max(72, contentWidth + 24)));
    const textWidth = width - 20;
    const visualLines = measuredLines.reduce((count, lineWidth) => count + Math.max(1, Math.ceil(lineWidth / textWidth)), 0);
    const height = Math.round(Math.min(88, Math.max(38, 18 + visualLines * 18)));
    return { width, height, textWidth };
  }

  function toCytoscapeElements(data) {
    // 阶段节点的时间区间保留在 API/数据层，用于筛选和分析；画布默认不创建这些节点，避免大量时间框挤占布局。
    // API 已按 graph_id 去重；这里再次按稳定身份收敛，兼容旧 API/历史缓存返回的物理重复节点。
    const uniqueNodes = uniqueGraphNodes(data.nodes);
    const availableTypes = new Set(uniqueNodes.filter((node) => node.type !== "Stage").map((node) => node.type));
    if (state.activeColumnType !== "*" && (!state.activeColumnType || !availableTypes.has(state.activeColumnType))) {
      const focusNode = uniqueNodes.find((node) => node.id === state.focusId && node.type !== "Stage");
      state.activeColumnType = focusNode?.type || uniqueNodes.find((node) => node.type !== "Stage")?.type || "";
    }
    const graphNodes = uniqueNodes.filter((node) => node.type !== "Stage" && (state.activeColumnType === "*" || !state.activeColumnType || node.type === state.activeColumnType));
    const graphNodeIds = new Set(graphNodes.map((node) => node.id));
    const nodes = graphNodes.map((node) => {
      const [background, border] = stableColor(node.type);
      const label = cardLabel(node);
      const metrics = nodeCardMetrics(label);
      return { group: "nodes", classes: node.type === "Stage" ? "stage-hidden" : "", data: {
        ...node, label, background, border, nodeWidth: metrics.width, nodeHeight: metrics.height,
        textWidth: metrics.textWidth, stageElement: node.type === "Stage",
      } };
    });
    const edges = data.relationships
      .filter((edge) => graphNodeIds.has(edge.source) && graphNodeIds.has(edge.target))
      .map((edge) => {
        const stageElement = uniqueNodes.some((node) => node.id === edge.source && node.type === "Stage") || uniqueNodes.some((node) => node.id === edge.target && node.type === "Stage");
        return { group: "edges", classes: stageElement ? "stage-hidden" : "", data: { ...edge, label: friendlyRelation(edge.type), stageElement } };
      });
    return [...nodes, ...edges];
  }

  function mergeGraphData(base, extra) {
    const nodes = new Map((base?.nodes || []).map((node) => [node.id, node]));
    const relationships = new Map((base?.relationships || []).map((edge) => [edge.id, edge]));
    (extra?.nodes || []).forEach((node) => nodes.set(node.id, node));
    (extra?.relationships || []).forEach((edge) => relationships.set(edge.id, edge));
    return { nodes: [...nodes.values()], relationships: [...relationships.values()] };
  }

  function graphLayout(animate = true, { fit = true } = {}) {
    if (!state.cy || state.cy.nodes(":visible").length === 0) return;
    const root = state.focusId ? state.cy.getElementById(state.focusId) : null;
    const radial = elements.layoutMode.value === "radial" && root && root.length > 0 && !root.hasClass("visibility-hidden");
    if (!radial) {
      const visibleNodes = state.cy.nodes(":visible");
      const typeOrder = ["Stock", "Sector", "Index", "Event", "ImpactClaim", "IndustryIndicator", "MacroObservation", "Source", "SourcePublisher", "Analysis", "DataSnapshot", "Stage", "Entity"];
      const typeRank = new Map(typeOrder.map((type, index) => [type, index]));
      const types = [...new Set(visibleNodes.map((node) => node.data("type")))].sort((left, right) => {
        const leftRank = typeRank.has(left) ? typeRank.get(left) : 999;
        const rightRank = typeRank.has(right) ? typeRank.get(right) : 999;
        return leftRank - rightRank || friendlyType(left).localeCompare(friendlyType(right), "zh-CN");
      });
      const positions = {};
      let columnX = 0;
      types.forEach((type) => {
        const nodeCollection = visibleNodes.filter((node) => node.data("type") === type).sort((left, right) => {
          const focusFirst = (node) => node.id() === state.focusId ? -1 : 0;
          return focusFirst(left) - focusFirst(right) || String(left.data("title") || "").localeCompare(String(right.data("title") || ""), "zh-CN");
        });
        const nodes = nodeCollection.toArray ? nodeCollection.toArray() : Array.from(nodeCollection);
        // 同一类型每列最多 12 个节点，超出后向右换列，避免单列无限向下延伸。
        for (let start = 0; start < nodes.length; start += 12) {
          const columnNodes = nodes.slice(start, start + 12);
          let rowY = 0;
          columnNodes.forEach((node) => {
            positions[node.id()] = { x: columnX, y: rowY };
            rowY += Number(node.data("nodeHeight") || 38) + 30;
          });
          const widestColumnNode = Math.max(72, ...columnNodes.map((node) => Number(node.data("nodeWidth") || 72)));
          columnX += widestColumnNode + 66;
        }
      });
      state.cy.layout({ name: "preset", positions, animate, animationDuration: 450, fit, padding: 82 }).run();
      return;
    }
    // 径向布局按节点实际卡片尺寸分环。breadthfirst 的 spacingFactor 只按节点中心
    // 间距计算，长文本节点较多时仍会互相遮挡，因此这里用 preset 写入自适应坐标。
    const visibleNodes = state.cy.nodes(":visible");
    const radialNodes = visibleNodes.filter((node) => node.id() !== root.id());
    const positions = { [root.id()]: { x: 0, y: 0 } };
    const gap = 10.5;
    const maxPerRing = 6;
    // 用无向 BFS 计算中心到节点的关系层级，让一跳节点始终优先靠近中心。
    const distances = new Map([[root.id(), 0]]);
    const queue = [root];
    while (queue.length) {
      const current = queue.shift();
      const nextDistance = distances.get(current.id()) + 1;
      current.connectedNodes(":visible").forEach((neighbor) => {
        if (!distances.has(neighbor.id())) {
          distances.set(neighbor.id(), nextDistance);
          queue.push(neighbor);
        }
      });
    }
    const previousAngles = new Map(radialNodes.map((node) => {
      const position = node.position();
      return [node.id(), Math.atan2(position.y || 0, position.x || 0)];
    }));
    const radialTypeOrder = ["Stock", "Sector", "Index", "Event", "ImpactClaim", "Driver", "IndustryIndicator", "MacroObservation", "Source", "SourcePublisher", "Analysis", "DataSnapshot", "Entity"];
    const radialTypeRank = new Map(radialTypeOrder.map((type, index) => [type, index]));
    const typeGroups = new Map();
    radialNodes.forEach((node) => {
      const type = node.data("type") || "Entity";
      if (!typeGroups.has(type)) typeGroups.set(type, []);
      typeGroups.get(type).push(node);
    });
    const groups = [...typeGroups.entries()].sort(([left], [right]) => (
      (radialTypeRank.get(left) ?? 999) - (radialTypeRank.get(right) ?? 999)
      || friendlyType(left).localeCompare(friendlyType(right), "zh-CN")
    ));
    groups.forEach(([, nodes]) => nodes.sort((left, right) => {
      const distanceDiff = (distances.get(left.id()) ?? Number.MAX_SAFE_INTEGER)
        - (distances.get(right.id()) ?? Number.MAX_SAFE_INTEGER);
      const angleDiff = (previousAngles.get(left.id()) ?? 0) - (previousAngles.get(right.id()) ?? 0);
      const degreeDiff = right.connectedEdges(":visible").length - left.connectedEdges(":visible").length;
      return distanceDiff || angleDiff || degreeDiff || String(left.data("title") || left.data("label") || "")
        .localeCompare(String(right.data("title") || right.data("label") || ""), "zh-CN");
    }));

    const rectsOverlap = (a, b) => (
      Math.abs(a.x - b.x) < (a.width + b.width) / 2 + 2
      && Math.abs(a.y - b.y) < (a.height + b.height) / 2 + 2
    );
    const baseRadius = Math.max(
      Number(root.data("nodeWidth") || 72), Number(root.data("nodeHeight") || 38),
    ) / 2 + gap + 8.5;
    const sectorGap = groups.length > 1 ? Math.min(0.12, Math.PI / groups.length / 5) : 0;
    const usableAngle = Math.max(Math.PI, 2 * Math.PI - sectorGap * groups.length);
    const groupWeights = groups.map(([, nodes]) => Math.max(1.5, Math.sqrt(nodes.length)));
    const totalWeight = groupWeights.reduce((sum, weight) => sum + weight, 0);
    let sectorCursor = -Math.PI / 2;

    groups.forEach(([, nodes], groupIndex) => {
      const sectorSpan = usableAngle * groupWeights[groupIndex] / totalWeight;
      const sectorStart = sectorCursor + sectorGap / 2;
      const sectorEnd = sectorStart + sectorSpan;
      const sectorCenter = (sectorStart + sectorEnd) / 2;
      let previousRingRadius = baseRadius;
      let previousRingDepth = 0;

      for (let start = 0, ringIndex = 0; start < nodes.length; start += maxPerRing, ringIndex += 1) {
        const ring = nodes.slice(start, start + maxPerRing);
        const sizes = ring.map((node) => ({
          node,
          width: Number(node.data("nodeWidth") || 72),
          height: Number(node.data("nodeHeight") || 38),
        }));
        const ringDepth = Math.max(...sizes.map((item) => Math.max(item.width, item.height)));
        let radius = ringIndex === 0
          ? baseRadius
          : previousRingRadius + previousRingDepth / 2 + ringDepth / 2 + gap;
        const angleStep = sectorSpan / Math.max(1, ring.length);
        // 每圈按黄金比例错开一个角度，避免不同半径上的节点与中心排成同一直线。
        const stagger = ringIndex === 0 ? 0 : (((ringIndex * 0.61803398875) % 1) - 0.5) * angleStep * 0.76;
        let ringRects = [];
        let attempts = 0;
        do {
          ringRects = sizes.map((item, index) => {
            const baseAngle = ring.length === 1
              ? sectorCenter
              : sectorStart + (index + 0.5) * angleStep;
            const angle = Math.min(sectorEnd - angleStep * 0.12, Math.max(sectorStart + angleStep * 0.12, baseAngle + stagger));
            return { ...item, x: Math.cos(angle) * radius, y: Math.sin(angle) * radius, angle };
          });
          const ringCollision = ringRects.some((rect, index) => (
            ringRects.slice(index + 1).some((other) => rectsOverlap(rect, other))
          ));
          if (!ringCollision) break;
          radius += 7.5;
          attempts += 1;
        } while (attempts < 56);

        ringRects.forEach((rect) => {
          positions[rect.node.id()] = { x: rect.x, y: rect.y };
        });
        previousRingRadius = radius;
        previousRingDepth = ringDepth;
      }
      sectorCursor = sectorEnd + sectorGap / 2;
    });
    state.cy.layout({ name: "preset", positions, animate, animationDuration: 450, fit, padding: 82 }).run();
  }

  function updateZoomBounds() {
    if (!state.cy) return;
    const visibleNodes = state.cy.nodes(":visible");
    if (!visibleNodes.length) return;
    const viewport = state.cy.getFitViewport(visibleNodes, 70);
    const fitZoom = Number(viewport?.zoom);
    if (!Number.isFinite(fitZoom) || fitZoom <= 0) return;
    state.viewZoomMin = Math.max(state.cy.minZoom(), fitZoom * 0.7);
    state.viewZoomMax = Math.min(state.cy.maxZoom(), Math.max(state.viewZoomMin, fitZoom * 1.6));
    elements.zoomSlider.min = String(Math.round(state.viewZoomMin * 100));
    elements.zoomSlider.max = String(Math.round(state.viewZoomMax * 100));
  }

  function renderGraph(data, { preserveViewport = false } = {}) {
    const previousAnchorId = preserveViewport && state.cy ? (state.selected?.id || state.focusId) : "";
    const previousAnchor = previousAnchorId ? state.cy.getElementById(previousAnchorId) : null;
    const previousViewport = preserveViewport && state.cy ? {
      zoom: state.cy.zoom(),
      pan: { ...state.cy.pan() },
      anchorId: previousAnchorId,
      anchorRenderedPosition: previousAnchor?.length
        ? { ...previousAnchor.renderedPosition() }
        : null,
    } : null;
    state.currentData = data;
    state.visibleData = state.activeColumnType === "*" ? data : {
      nodes: data.nodes.filter((node) => node.type !== "Stage" && node.type === state.activeColumnType),
      relationships: data.relationships.filter((edge) => data.nodes.some((node) => node.id === edge.source && node.type === state.activeColumnType)
        && data.nodes.some((node) => node.id === edge.target && node.type === state.activeColumnType)),
    };
    state.detailRevision += 1;
    state.marketRequest?.abort();
    state.marketRequest = null;
    state.selected = null;
    elements.detailContent.hidden = true;
    elements.marketSnapshot.hidden = true;
    renderColumnHeaders(data);
    if (state.cy) state.cy.destroy();
    state.cy = cytoscape({
      container: elements.canvas,
      elements: toCytoscapeElements(data),
      minZoom: 0.12,
      maxZoom: 2.4,
      style: [
        { selector: "node", style: {
          "shape": "round-rectangle", "width": "data(nodeWidth)", "height": "data(nodeHeight)",
          "background-color": "data(background)", "border-color": "data(border)", "border-width": 1.5,
          "label": "data(label)", "color": "#17221b", "font-family": "Microsoft YaHei UI, Microsoft YaHei, sans-serif",
          "font-size": 12, "font-weight": 400, "text-wrap": "wrap", "text-max-width": "data(textWidth)",
          "text-halign": "center", "text-valign": "center", "line-height": 1.45,
          "overlay-opacity": 0,
        } },
        { selector: ".stage-hidden", style: { "display": "none" } },
        { selector: "node:selected", style: { "border-width": 3, "border-color": "#176b45" } },
        { selector: "edge", style: {
          "width": 1.4, "line-color": "#a8b5ad", "target-arrow-color": "#7d9084", "target-arrow-shape": "triangle",
          "curve-style": "bezier", "label": "data(label)", "font-size": 9, "color": "#58675e",
          "text-background-color": "#f7f9f8", "text-background-opacity": 0.92, "text-background-padding": 3,
          "text-rotation": "autorotate", "overlay-opacity": 0,
        } },
        { selector: "edge:selected", style: { "width": 2.6, "line-color": "#176b45", "target-arrow-color": "#176b45" } },
        { selector: ".faded", style: { "opacity": 0.12 } },
        { selector: ".visibility-hidden", style: { "display": "none" } },
        { selector: ".column-hidden", style: { "display": "none" } },
        { selector: ".stage-hidden", style: { "display": "none" } },
      ],
    });
    state.cy.on("tap", "node", (event) => {
      state.cy.elements().unselect();
      event.target.select();
      const nodeId = event.target.id();
      const sourceNode = (state.currentData?.nodes || []).find((node) => node.id === nodeId);
      showDetail(sourceNode || event.target.data(), true);
    });
    state.cy.on("tap", "edge", (event) => {
      state.cy.elements().unselect();
      event.target.select();
      showDetail(event.target.data(), false);
    });
    state.cy.on("tap", (event) => { if (event.target === state.cy) clearDetail(); });
    state.cy.on("zoom", syncZoomControl);
    graphLayout(false, { fit: !previousViewport });
    updateZoomBounds();
    if (previousViewport) {
      state.cy.zoom(previousViewport.zoom);
      const anchor = previousViewport.anchorId ? state.cy.getElementById(previousViewport.anchorId) : null;
      if (previousViewport.anchorRenderedPosition && anchor?.length) {
        const position = anchor.position();
        state.cy.pan({
          x: previousViewport.anchorRenderedPosition.x - position.x * previousViewport.zoom,
          y: previousViewport.anchorRenderedPosition.y - position.y * previousViewport.zoom,
        });
      } else {
        state.cy.pan(previousViewport.pan);
      }
      syncZoomControl();
    }
    refreshFilters(data);
    applyColumnVisibility();
    updateVisibleStats();
    // 图谱加载后立即展示一个实体，避免用户误以为右侧没有数据。
    const initialData = (data.nodes || []).find((node) => node.id === state.focusId
      && (state.activeColumnType === "*" || node.type === state.activeColumnType))
      || (data.nodes || []).find((node) => state.activeColumnType === "*" || node.type === state.activeColumnType);
    const initialNode = initialData ? state.cy.getElementById(initialData.id) : null;
    if (initialNode && initialNode.length) initialNode.select();
    if (initialData) {
      try {
        showDetail(initialData, true);
      } catch (error) {
        elements.detailContent.hidden = false;
        elements.detailTitle.textContent = "详情渲染失败";
        elements.detailId.textContent = error.message || "未知错误";
        elements.propertyList.replaceChildren();
        appendProperty(elements.propertyList, "节点原始数据", JSON.stringify(initialData, null, 2));
        console.error("[knowledge-graph] detail render failed", error, initialData);
      }
    }
  }

  function renderColumnHeaders(data) {
    if (!elements.columnHeaders) return;
    const nodes = uniqueGraphNodes(data.nodes).filter((node) => node.type !== "Stage");
    const types = [...new Set(nodes.map((node) => node.type))];
    elements.columnHeaders.replaceChildren(...types.map((type) => {
      const typeNodes = nodes.filter((node) => node.type === type);
      const button = document.createElement("button");
      button.type = "button";
      button.className = "column-header";
      button.classList.toggle("active", type === state.activeColumnType);
      button.setAttribute("aria-pressed", String(type === state.activeColumnType));
      button.textContent = `${friendlyType(type)} ${typeNodes.length}`;
      button.title = `查看${friendlyType(type)}栏目实体`;
      button.addEventListener("click", () => {
        state.activeColumnType = type;
        renderGraph(state.currentData || data);
        showColumnDetail(type, typeNodes);
      });
      return button;
    }));
  }

  let columnDragState = null;
  elements.columnHeaders.addEventListener("wheel", (event) => {
    if (Math.abs(event.deltaY) > Math.abs(event.deltaX)) {
      event.preventDefault();
      elements.columnHeaders.scrollLeft += event.deltaY;
    }
  }, { passive: false });
  elements.columnHeaders.addEventListener("pointerdown", (event) => {
    if (event.target.closest("button")) return;
    columnDragState = { x: event.clientX, scrollLeft: elements.columnHeaders.scrollLeft, pointerId: event.pointerId };
    elements.columnHeaders.setPointerCapture(event.pointerId);
  });
  elements.columnHeaders.addEventListener("pointermove", (event) => {
    if (!columnDragState) return;
    elements.columnHeaders.scrollLeft = columnDragState.scrollLeft - (event.clientX - columnDragState.x);
  });
  elements.columnHeaders.addEventListener("pointerup", () => { columnDragState = null; });
  elements.columnHeaders.addEventListener("pointercancel", () => { columnDragState = null; });

  function applyColumnVisibility() {
    if (!state.cy) return;
    state.cy.elements().removeClass("column-hidden");
    if (!state.activeColumnType || state.activeColumnType === "*") return;
    state.cy.nodes().filter((node) => node.data("type") !== state.activeColumnType).addClass("column-hidden");
    state.cy.edges().forEach((edge) => {
      const sourceType = state.cy.getElementById(edge.data("source")).data("type");
      const targetType = state.cy.getElementById(edge.data("target")).data("type");
      if (sourceType !== state.activeColumnType && targetType !== state.activeColumnType) edge.addClass("column-hidden");
    });
  }

  function showColumnDetail(type, nodes, { record = true } = {}) {
    state.detailMode = "column";
    if (record && (!state.detailHistory.length || state.detailHistory.at(-1)?.kind !== "column" || state.detailHistory.at(-1).type !== type)) {
      state.detailHistory.push({ kind: "column", type, nodes });
    }
    state.detailRevision += 1;
    state.marketRequest?.abort();
    state.marketRequest = null;
    state.selected = null;
    elements.detailContent.hidden = false;
    elements.detailBack.hidden = state.detailHistory.length < 2;
    elements.detailType.textContent = friendlyType(type);
    elements.detailTitle.textContent = `${friendlyType(type)}栏目`;
    elements.detailId.textContent = `${nodes.length} 个实体`;
    elements.detailActions.hidden = true;
    elements.annotationEditor.hidden = true;
    elements.marketSnapshot.hidden = true;
    elements.propertyList.replaceChildren();
    const heading = document.createElement("div");
    heading.className = "property-group-title";
    heading.textContent = "类别聚合（点击查看该类别全部实体）";
    elements.propertyList.append(heading);
    const groups = new Map();
    nodes.forEach((node) => {
      const key = nodeCategory(node);
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(node);
    });
    [...groups.entries()].sort(([left], [right]) => left.localeCompare(right, "zh-CN")).forEach(([category, categoryNodes]) => {
      const row = document.createElement("div");
      row.className = "property-row column-entity-row";
      const button = document.createElement("button");
      button.type = "button";
      button.className = "column-entity-button";
      button.textContent = `${category}（${categoryNodes.length}）`;
      button.addEventListener("click", () => showCategoryDetail(type, category, categoryNodes));
      row.append(button);
      elements.propertyList.append(row);
    });
  }

  function nodeCategory(node) {
    const properties = node.properties || {};
    return String(
      properties.category_name || properties.category || properties.subtype || properties.event_type
      || properties.indicator_name || properties.stage_type || properties.object_type || node.type || "未分类",
    ).trim() || "未分类";
  }

  function showCategoryDetail(type, category, nodes, { record = true } = {}) {
    state.detailMode = "category";
    if (record) state.detailHistory.push({ kind: "category", type, category, nodes });
    elements.detailType.textContent = friendlyType(type);
    elements.detailTitle.textContent = category;
    elements.detailId.textContent = `${nodes.length} 个实体`;
    elements.detailActions.hidden = true;
    elements.annotationEditor.hidden = true;
    elements.detailBack.hidden = state.detailHistory.length < 2;
    elements.marketSnapshot.hidden = true;
    elements.propertyList.replaceChildren();
    const heading = document.createElement("div");
    heading.className = "property-group-title";
    heading.textContent = "类别实体（点击查看详情）";
    elements.propertyList.append(heading);
    nodes.forEach((node) => {
      const row = document.createElement("div");
      row.className = "property-row column-entity-row";
      const button = document.createElement("button");
      button.type = "button";
      button.className = "column-entity-button";
      const name = displayName(node) || node.title;
      button.textContent = node.identifier ? `${name} · ${node.identifier}` : name;
      button.addEventListener("click", () => {
        state.cy?.elements().unselect();
        state.cy?.getElementById(node.id)?.select();
        showDetail(node, true);
      });
      row.append(button);
      elements.propertyList.append(row);
    });
  }

  function syncZoomControl() {
    if (!state.cy) return;
    const zoomPercent = Math.round(state.cy.zoom() * 100);
    elements.zoomSlider.value = String(Math.min(Math.round(state.viewZoomMax * 100), Math.max(Math.round(state.viewZoomMin * 100), zoomPercent)));
    elements.zoomValue.textContent = `${zoomPercent}%`;
  }

  function setZoom(percent) {
    if (!state.cy) return;
    const zoom = Math.min(state.viewZoomMax, Math.max(state.viewZoomMin, Number(percent) / 100));
    state.cy.zoom({ level: zoom, renderedPosition: { x: elements.canvas.clientWidth / 2, y: elements.canvas.clientHeight / 2 } });
    syncZoomControl();
  }

  function refreshFilters(data) {
    const selectedType = elements.type.value;
    const types = [...new Set(data.nodes.map((node) => node.type))].filter((type) => type !== "Stage").sort();
    elements.type.replaceChildren(new Option("全部实体类型", ""), ...types.map((type) => new Option(friendlyType(type), type)));
    if (types.includes(selectedType)) elements.type.value = selectedType;
    const selectedRelation = elements.relation.value;
    const relations = [...new Set(data.relationships.map((edge) => edge.type))].sort();
    elements.relation.replaceChildren(new Option("全部关系类型", ""), ...relations.map((type) => new Option(friendlyRelation(type), type)));
    if (relations.includes(selectedRelation)) elements.relation.value = selectedRelation;
    renderVisibilityPanel(types, relations);
    elements.legend.replaceChildren(...types.map((type) => {
      const item = document.createElement("span"); item.className = "legend-item";
      const swatch = document.createElement("span"); swatch.className = "legend-swatch"; swatch.style.background = stableColor(type)[0];
      const label = document.createElement("span"); label.textContent = `${friendlyType(type)} ${data.nodes.filter((node) => node.type === type).length}`;
      item.append(swatch, label); return item;
    }));
  }

  function renderVisibilityPanel(types, relations) {
    const makeGroup = (title, values, hiddenSet, storageKey) => {
      const fieldset = document.createElement("fieldset"); const legend = document.createElement("legend"); legend.textContent = title; fieldset.append(legend);
      values.forEach((value) => {
        const label = document.createElement("label");
        const input = document.createElement("input");
        input.type = "checkbox";
        input.checked = !hiddenSet.has(value);
        input.addEventListener("change", () => {
          if (input.checked) hiddenSet.delete(value); else hiddenSet.add(value);
          localStorage.setItem(storageKey, JSON.stringify([...hiddenSet]));
          applyFilters();
        });
        label.append(input, document.createTextNode(storageKey === "kg-hidden-types" ? friendlyType(value) : friendlyRelation(value)));
        fieldset.append(label);
      });
      return fieldset;
    };
    elements.visibilityPanel.replaceChildren(makeGroup("节点类型", types, state.hiddenTypes, "kg-hidden-types"), makeGroup("关系类型", relations, state.hiddenRelations, "kg-hidden-relations"));
    const reset = document.createElement("button"); reset.type = "button"; reset.className = "visibility-reset"; reset.textContent = "恢复全部显示"; reset.addEventListener("click", () => { state.hiddenTypes.clear(); state.hiddenRelations.clear(); localStorage.removeItem("kg-hidden-types"); localStorage.removeItem("kg-hidden-relations"); renderVisibilityPanel(types, relations); applyFilters(); }); elements.visibilityPanel.append(reset);
  }

  function applyFilters() {
    if (!state.cy) return;
    const type = elements.type.value;
    const relation = elements.relation.value;
    state.cy.elements().removeClass("faded");
    state.cy.nodes().removeClass("visibility-hidden").filter((node) => state.hiddenTypes.has(node.data("type"))).addClass("visibility-hidden");
    state.cy.edges().removeClass("visibility-hidden").filter((edge) => state.hiddenRelations.has(edge.data("type"))).addClass("visibility-hidden");
    state.cy.edges().filter((edge) => edge.source().hasClass("visibility-hidden") || edge.target().hasClass("visibility-hidden")).addClass("visibility-hidden");
    if (type) state.cy.nodes().filter((node) => node.data("type") !== type).addClass("faded");
    if (relation) {
      state.cy.edges().filter((edge) => edge.data("type") !== relation).addClass("faded");
      state.cy.nodes().forEach((node) => {
        const matched = node.connectedEdges().some((edge) => edge.data("type") === relation);
        if (!matched) node.addClass("faded");
      });
    }
    updateVisibleStats();
  }

  function updateVisibleStats() {
    if (!state.cy) return;
    elements.nodeCount.textContent = String(state.cy.nodes().filter((node) => !node.hasClass("faded") && !node.hasClass("visibility-hidden")).length);
    elements.edgeCount.textContent = String(state.cy.edges().filter((edge) => !edge.hasClass("faded") && !edge.hasClass("visibility-hidden")).length);
  }

  function appendProperty(parent, key, value) {
    const row = document.createElement("div"); row.className = "property-row";
    const term = document.createElement("dt"); term.textContent = PROPERTY_NAMES[key] || key;
    const description = document.createElement("dd");
    const text = typeof value === "object" ? JSON.stringify(value, null, 2) : String(value ?? "");
    if (/^https?:\/\//i.test(text)) {
      const link = document.createElement("a"); link.href = text; link.target = "_blank"; link.rel = "noopener noreferrer"; link.textContent = text;
      description.append(link);
    } else description.textContent = text;
    row.append(term, description); parent.append(row);
  }

  function appendPropertyGroup(parent, title, properties) {
    if (!properties.length) return;
    const heading = document.createElement("div");
    heading.className = "property-group-title";
    heading.textContent = title;
    parent.append(heading);
    properties.forEach(([key, value]) => appendProperty(parent, key, value));
  }

  function annotationTargetId(node = state.selected) {
    return String(node?.properties?.graph_id || node?.properties?.entity_id || node?.id || "").trim();
  }

  function resetAnnotationEditor(status = "") {
    state.annotationId = "";
    elements.annotationNote.value = "";
    elements.annotationDelete.hidden = true;
    elements.annotationStatus.textContent = status;
  }

  async function parseApiResponse(response) {
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.error?.message || `请求失败（${response.status}）`);
    return payload;
  }

  async function loadAnnotation(node, detailRevision) {
    const requestId = ++state.annotationRequestId;
    resetAnnotationEditor("读取中…");
    const targetId = annotationTargetId(node);
    if (!targetId) {
      elements.annotationStatus.textContent = "该节点缺少稳定 ID";
      return;
    }
    try {
      const response = await fetch(`${apiBase()}/api/knowledge-graph/annotations?${new URLSearchParams({ target_id: targetId })}`, { headers: { "X-Neo4j-Password": state.password } });
      const payload = await parseApiResponse(response);
      if (requestId !== state.annotationRequestId || detailRevision !== state.detailRevision) return;
      const annotation = payload.data?.[0];
      if (!annotation) {
        elements.annotationStatus.textContent = "暂无内容";
        return;
      }
      state.annotationId = annotation.annotation_id;
      elements.annotationNote.value = [annotation.label, annotation.note].filter(Boolean).join("\n");
      elements.annotationDelete.hidden = false;
      elements.annotationStatus.textContent = annotation.updated_at ? `更新于 ${String(annotation.updated_at).replace("T", " ")}` : "已保存";
    } catch (error) {
      if (requestId !== state.annotationRequestId) return;
      elements.annotationStatus.textContent = error.message || "读取失败";
    }
  }

  async function saveAnnotation() {
    const targetId = annotationTargetId();
    const detailRevision = state.detailRevision;
    const note = elements.annotationNote.value.trim();
    if (!targetId || !note) {
      elements.annotationStatus.textContent = targetId ? "请填写笔记" : "该节点缺少稳定 ID";
      return;
    }
    elements.annotationSave.disabled = true;
    elements.annotationStatus.textContent = "保存中…";
    try {
      const response = await fetch(`${apiBase()}/api/knowledge-graph/annotations`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Neo4j-Password": state.password },
        body: JSON.stringify({ target_id: targetId, annotation_id: state.annotationId || undefined, label: "", note }),
      });
      const payload = await parseApiResponse(response);
      if (detailRevision !== state.detailRevision || targetId !== annotationTargetId()) return;
      state.annotationId = payload.data.annotation_id;
      elements.annotationDelete.hidden = false;
      elements.annotationStatus.textContent = "已保存";
    } catch (error) {
      if (detailRevision !== state.detailRevision) return;
      elements.annotationStatus.textContent = error.message || "保存失败";
    } finally {
      elements.annotationSave.disabled = false;
    }
  }

  async function deleteAnnotation() {
    const targetId = annotationTargetId();
    const detailRevision = state.detailRevision;
    if (!state.annotationId || !targetId || !window.confirm("确定删除这条标记和笔记吗？")) return;
    elements.annotationDelete.disabled = true;
    elements.annotationStatus.textContent = "删除中…";
    try {
      const params = new URLSearchParams({ annotation_id: state.annotationId, target_id: targetId });
      await parseApiResponse(await fetch(`${apiBase()}/api/knowledge-graph/annotations?${params}`, { method: "DELETE", headers: { "X-Neo4j-Password": state.password } }));
      if (detailRevision !== state.detailRevision || targetId !== annotationTargetId()) return;
      resetAnnotationEditor("已删除");
    } catch (error) {
      if (detailRevision !== state.detailRevision) return;
      elements.annotationStatus.textContent = error.message || "删除失败";
    } finally {
      elements.annotationDelete.disabled = false;
    }
  }

  function showDetail(data, isNode) {
    state.detailMode = isNode ? "entity" : "relationship";
    state.detailRevision += 1;
    state.marketRequest?.abort();
    state.marketRequest = null;
    const detailRevision = state.detailRevision;
    state.selected = isNode ? data : null;
    elements.detailContent.hidden = false;
    elements.detailContent.removeAttribute("hidden");
    elements.detailBack.hidden = state.detailHistory.length === 0;
    elements.detailPanel.scrollTo({ top: 0, behavior: "auto" });
    elements.detailType.textContent = isNode ? friendlyType(data.type) : friendlyRelation(data.type);
    elements.detailTitle.textContent = isNode ? (nodeText(data) || friendlyType(data.type)) : friendlyRelation(data.type);
    elements.detailId.textContent = isNode ? `${data.identifier || data.id} · 属性 ${Object.keys(data.properties || {}).length} 项` : data.id;
    elements.detailActions.hidden = !isNode;
    elements.annotationEditor.hidden = !isNode;
    elements.marketSnapshot.hidden = true;
    elements.propertyList.replaceChildren();
    if (!isNode) {
      const source = state.cy.getElementById(data.source).data();
      const target = state.cy.getElementById(data.target).data();
      appendProperty(elements.propertyList, "起点", nodeText(source) || data.source);
      appendProperty(elements.propertyList, "终点", nodeText(target) || data.target);
    }
    const rawProperties = data && data.properties && typeof data.properties === "object" ? data.properties : {};
    const fallbackProperties = isNode ? {
      type: data.type,
      title: data.title,
      identifier: data.identifier,
      code: data.code,
      name: data.name,
    } : {};
    const properties = { ...fallbackProperties, ...rawProperties };
    const entries = Object.entries(properties)
      .filter(([key]) => shouldDisplayProperty(data, isNode, key));
    const visibleEntries = entries.filter(([, value]) => value !== undefined && value !== null && String(value).trim() !== "");
    visibleEntries.sort(([a], [b]) => a.localeCompare(b, "zh-CN"));
    const groups = [
      ["核心信息", ["name", "canonical_name", "title", "stock_name", "sector_name", "code", "stock_code", "description", "summary", "direction", "impact_direction"]],
      ["时间信息", ["start_date", "end_date", "analysis_date", "event_date", "valid_from", "valid_to", "as_of_date", "data_cutoff", "research_window_start", "history_start"]],
      ["来源与证据", ["source", "source_url", "confidence", "confidence_score", "notes", "detail"]],
    ];
    const used = new Set();
    groups.forEach(([title, keys]) => {
      const groupEntries = visibleEntries.filter(([key]) => keys.includes(key));
      groupEntries.forEach(([key]) => used.add(key));
      appendPropertyGroup(elements.propertyList, title, groupEntries);
    });
    appendPropertyGroup(elements.propertyList, "其他属性", visibleEntries.filter(([key]) => !used.has(key)));
    if (!visibleEntries.length) appendProperty(elements.propertyList, "属性", "该实体暂无可显示属性");
    if (isNode) {
      void loadMarketSnapshot(data, detailRevision);
      void loadAnnotation(data, detailRevision);
    }
  }

  const HIDDEN_PROPERTY_KEYS = new Set([
    "graph_id", "entity_id", "relationship_id", "source_id", "target_id", "source_id_ref", "target_id_ref",
    "object_id", "object_type", "publisher_id", "source_snapshot", "source_snapshot_id", "local_path",
    "parquet_summary_path", "content_hash", "tags_auto", "extraction_status", "access_level", "base_url",
    "language", "fact_type", "relation_status", "relation_reason", "source_type", "classification_system",
    "stage_id", "snapshot_id", "market_benchmark_id", "reversal_threshold",
  ]);
  const TYPE_PROPERTY_KEYS = {
    Stage: new Set(["stage_type", "period_start", "period_end", "return_rate", "max_drawdown", "volatility", "excess_vs_market", "trading_days"]),
    Stock: new Set(["name", "code", "stock_name", "stock_code", "sector_name", "classification_system"]),
    Sector: new Set(["name", "code", "sector_name", "classification_system"]),
    Event: new Set(["event_title", "title", "name", "event_date", "start_date", "end_date", "summary", "description", "source"]),
  };
  function shouldDisplayProperty(data, isNode, key) {
    if (!isNode) return true;
    if (HIDDEN_PROPERTY_KEYS.has(key)) return false;
    const allowed = TYPE_PROPERTY_KEYS[data.type];
    return !allowed || allowed.has(key) || ["type", "title", "identifier", "code", "name"].includes(key);
  }

  function marketCode(node) {
    const code = String(node.properties?.code || node.properties?.stock_code || node.identifier || "").trim().toUpperCase();
    return node.type === "Sector" && /^\d{6}$/.test(code) ? `${code}.THS` : code;
  }

  function formatBarDate(timestamp) {
    if (!Number.isFinite(Number(timestamp))) return "";
    return new Date(Number(timestamp) * 1000).toLocaleDateString("zh-CN", { timeZone: "Asia/Shanghai" });
  }

  async function loadMarketSnapshot(node, detailRevision) {
    if (!["Stock", "Index", "Sector"].includes(node.type)) return;
    const code = marketCode(node);
    if (!code) return;
    const request = new AbortController();
    state.marketRequest = request;
    elements.marketSnapshot.hidden = false;
    elements.marketSnapshotDate.textContent = "";
    elements.marketSnapshotClose.textContent = "--";
    elements.marketSnapshotChange.textContent = "--";
    elements.marketSnapshotChange.className = "";
    elements.marketSnapshotStatus.textContent = "正在读取本地 Parquet…";
    const endpoint = node.type === "Stock" ? "/api/market/bars" : "/api/market/index/bars";
    const params = new URLSearchParams({ code, interval: "1day", limit: "2" });
    try {
      const response = await fetch(`${apiBase()}${endpoint}?${params}`, { signal: request.signal });
      const payload = await response.json();
      if (detailRevision !== state.detailRevision || state.selected?.id !== node.id) return;
      if (!response.ok) throw new Error(payload?.error?.message || `行情请求失败 (${response.status})`);
      const bars = Array.isArray(payload.bars) ? payload.bars : [];
      const latest = bars.at(-1);
      if (!latest) throw new Error("本地 Parquet 暂无该实体行情");
      const previous = bars.at(-2);
      const changePct = previous?.close ? (Number(latest.close) / Number(previous.close) - 1) * 100 : null;
      elements.marketSnapshotDate.textContent = formatBarDate(latest.time);
      elements.marketSnapshotClose.textContent = Number(latest.close).toLocaleString("zh-CN", { maximumFractionDigits: 3 });
      if (Number.isFinite(changePct)) {
        elements.marketSnapshotChange.textContent = `${changePct >= 0 ? "+" : ""}${changePct.toFixed(2)}%`;
        elements.marketSnapshotChange.className = changePct >= 0 ? "positive" : "negative";
      }
      elements.marketSnapshotStatus.textContent = `来源：${payload.meta?.base_path || "本地行情 Parquet"}。该值是本地最新数据，不保证为交易所实时行情。`;
    } catch (error) {
      if (error.name === "AbortError" || detailRevision !== state.detailRevision) return;
      elements.marketSnapshotStatus.textContent = error.message || "本地行情读取失败";
    } finally {
      if (state.marketRequest === request) state.marketRequest = null;
    }
  }

  function clearDetail() {
    state.detailHistory = [];
    elements.detailBack.hidden = true;
    state.detailRevision += 1;
    state.marketRequest?.abort();
    state.marketRequest = null;
    state.selected = null;
    state.annotationRequestId += 1;
    resetAnnotationEditor();
    elements.detailContent.hidden = true;
    elements.marketSnapshot.hidden = true;
    if (state.cy) state.cy.elements().unselect();
  }

  function hideCenterOptions() {
    state.centerActiveIndex = -1;
    elements.centerOptions.replaceChildren();
    elements.centerOptions.hidden = true;
  }

  function refreshCenterActiveStyle() {
    [...elements.centerOptions.children].forEach((item, index) => {
      item.classList.toggle("active", index === state.centerActiveIndex);
      item.setAttribute("aria-selected", index === state.centerActiveIndex ? "true" : "false");
    });
  }

  function chooseCenterItem(item) {
    if (!item) return;
    elements.center.value = item.display;
    elements.center.dataset.focusId = item.id;
    hideCenterOptions();
    elements.center.setCustomValidity("");
  }

  function renderCenterOptions(items) {
    state.centerItems = Array.isArray(items) ? items : [];
    state.centerChoices.clear();
    elements.centerOptions.replaceChildren();
    state.centerActiveIndex = -1;
    if (!state.centerItems.length) {
      const li = document.createElement("li");
      li.textContent = `未找到与「${elements.center.value.trim()}」匹配的股票或板块`;
      li.style.cssText = "color:var(--muted);padding:12px;text-align:center;cursor:default";
      elements.centerOptions.append(li);
      elements.centerOptions.hidden = false;
      return;
    }
    state.centerItems.forEach((node, index) => {
      const code = String(node.code || node.identifier || "").trim().toUpperCase();
      const name = displayName(node) || String(node.name || node.title || "").trim();
      const initials = String(node.pinyin_initials || "").trim().toUpperCase();
      const display = code && name ? `${name} (${code})` : (name || code);
      const item = { ...node, code, name, pinyin_initials: initials, display };
      state.centerItems[index] = item;
      state.centerChoices.set(display, item.id);
      const li = document.createElement("li");
      li.setAttribute("role", "option");
      li.dataset.index = String(index);
      const title = document.createElement("span"); title.className = "suggestion-title"; title.textContent = display;
      const meta = document.createElement("span"); meta.className = "suggestion-meta"; meta.textContent = `${friendlyType(item.type)}${initials ? ` · ${initials}` : ""}`;
      li.append(title, meta);
      li.addEventListener("mousedown", (event) => { event.preventDefault(); chooseCenterItem(item); });
      elements.centerOptions.append(li);
    });
    elements.centerOptions.hidden = false;
  }

  function scheduleCenterOptions() {
    if (state.centerTimer) clearTimeout(state.centerTimer);
    const query = elements.center.value.trim();
    elements.center.dataset.focusId = "";
    state.centerRequestId += 1;
    if (!query) { hideCenterOptions(); return; }
    state.centerTimer = setTimeout(() => { state.centerTimer = null; void loadCenterOptions(query); }, 180);
  }

  async function loadCenterOptions(query = elements.center.value.trim()) {
    query = String(query || "").trim();
    if (query.length < 1) { hideCenterOptions(); return; }
    const requestId = state.centerRequestId;
    try {
      const response = await fetch(`${apiBase()}/api/knowledge-graph/centers?${new URLSearchParams({ q: query, limit: "20" })}`, { headers: { "X-Neo4j-Password": state.password } });
      const payload = await response.json();
      if (!response.ok) return;
      if (requestId !== state.centerRequestId || query !== elements.center.value.trim()) return;
      renderCenterOptions(payload.data);
    } catch (_error) {
      hideCenterOptions();
    }
  }

  async function loadGraph({ query = "", focusId = "", append = false, nodeType = "" } = {}) {
    state.graphRequest?.abort();
    const request = new AbortController();
    state.graphRequest = request;
    elements.loading.hidden = false;
    elements.empty.hidden = true;
    elements.connection.textContent = "连接中";
    elements.connection.className = "connection-state";
    // 默认加载更多关系，避免已有事件/来源被摘要上限隐藏；API 最大值为 300。
    const params = new URLSearchParams({ limit: "300" });
    if (query) params.set("q", query);
    if (focusId) params.set("focus_id", focusId);
    if (nodeType) params.set("node_type", nodeType);
    try {
      const response = await fetch(`${apiBase()}/api/knowledge-graph?${params}`, { headers: { "X-Neo4j-Password": state.password }, signal: request.signal });
      const payload = await response.json();
      if (request !== state.graphRequest || request.signal.aborted) return;
      if (!response.ok) throw new Error(payload?.error?.message || `请求失败 (${response.status})`);
      state.focusId = focusId;
      state.currentQuery = query;
      // 每次仅查询当前焦点的一跳，并与此前已展示的内容合并；继续点击节点才查询下一跳。
      const graphData = append ? mergeGraphData(state.expandedData || state.visibleData, payload.data) : payload.data;
      renderGraph(graphData, { preserveViewport: append });
      if (!append) state.expandedData = state.visibleData;
      else state.expandedData = graphData;
      elements.connection.textContent = "已连接";
      elements.connection.className = "connection-state online";
      if (payload.data.nodes.length === 0) {
        elements.empty.textContent = query ? `未找到与「${query}」相关的内容` : "未找到相关内容";
        elements.empty.hidden = false;
      } else {
        elements.empty.hidden = true;
      }
      if (state.password) {
        elements.passwordGate.hidden = true;
        elements.passwordInput.value = "";
      }
    } catch (error) {
      if (request !== state.graphRequest || error.name === "AbortError") return;
      if (state.cy) state.cy.destroy();
      state.cy = null;
      elements.nodeCount.textContent = "0"; elements.edgeCount.textContent = "0";
      elements.connection.textContent = "连接失败";
      elements.connection.className = "connection-state error";
      elements.empty.textContent = error.message || "知识图谱读取失败";
      elements.empty.hidden = false;
      if (/认证失败|Unauthorized|authentication|401/i.test(error.message || "")) {
        elements.passwordError.textContent = "密码错误，请重新输入。";
        elements.passwordGate.hidden = false;
        elements.passwordInput.focus();
      }
    } finally {
      if (request === state.graphRequest) elements.loading.hidden = true;
    }
  }

  const searchEvents = () => {
    const query = elements.search.value.trim();
    state.activeColumnType = "*";
    // 搜索框同时覆盖 Event、Driver、IndustryIndicator 等语义节点；
    // “地缘避险”这类驱动因素不是 Event，不能强制限定 node_type=Event。
    loadGraph({ query });
  };
  document.getElementById("search-button").addEventListener("click", searchEvents);
  elements.search.addEventListener("keydown", (event) => { if (event.key === "Enter") searchEvents(); });
  document.getElementById("center-button").addEventListener("click", () => {
    const value = elements.center.value.trim();
    const focusId = elements.center.dataset.focusId || state.centerChoices.get(value);
    if (!focusId) {
      elements.center.setCustomValidity("请从候选列表中选择股票或板块");
      elements.center.reportValidity();
      return;
    }
    elements.center.setCustomValidity("");
    state.activeColumnType = "";
    clearDetail();
    loadGraph({ focusId });
  });
  elements.center.addEventListener("input", () => { elements.center.setCustomValidity(""); scheduleCenterOptions(); });
  elements.center.addEventListener("focus", () => scheduleCenterOptions());
  elements.center.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown" && state.centerItems.length) { event.preventDefault(); state.centerActiveIndex = Math.min(state.centerActiveIndex + 1, state.centerItems.length - 1); refreshCenterActiveStyle(); return; }
    if (event.key === "ArrowUp" && state.centerItems.length) { event.preventDefault(); state.centerActiveIndex = Math.max(state.centerActiveIndex - 1, 0); refreshCenterActiveStyle(); return; }
    if (event.key === "Escape") { hideCenterOptions(); return; }
    if (event.key === "Enter") {
      event.preventDefault();
      if (state.centerItems.length) chooseCenterItem(state.centerItems[state.centerActiveIndex >= 0 ? state.centerActiveIndex : 0]);
      document.getElementById("center-button").click();
    }
  });
  document.addEventListener("mousedown", (event) => { if (event.target !== elements.center && !elements.centerOptions.contains(event.target)) hideCenterOptions(); });
  document.getElementById("layout-button").addEventListener("click", () => { graphLayout(true); updateZoomBounds(); });
  document.getElementById("fit-button").addEventListener("click", () => {
    if (!state.cy) return;
    state.cy.fit(state.cy.nodes(":visible"), 70);
    updateZoomBounds();
    syncZoomControl();
  });
  document.getElementById("zoom-in-button").addEventListener("click", () => setZoom((Number(elements.zoomSlider.value) || 100) + 15));
  document.getElementById("zoom-out-button").addEventListener("click", () => setZoom((Number(elements.zoomSlider.value) || 100) - 15));
  elements.zoomSlider.addEventListener("input", () => setZoom(elements.zoomSlider.value));
  elements.layoutMode.addEventListener("change", () => { graphLayout(true); updateZoomBounds(); });
  function exitPreview() {
    if (!state.preview) return;
    const previousPreview = state.preview;
    document.body.classList.remove(previousPreview.className);
    document.querySelector(".workspace").classList.remove(previousPreview.className);
    state.preview = null;
    elements.previewExit.hidden = true;
    state.cy?.resize();
    if (state.cy) {
      state.cy.zoom(previousPreview.zoom);
      state.cy.pan(previousPreview.pan);
    }
    updateZoomBounds();
    syncZoomControl();
  }
  elements.previewButton.addEventListener("click", () => {
    if (state.preview || !state.cy) return;
    state.preview = { className: "full-preview", zoom: state.cy.zoom(), pan: { ...state.cy.pan() } };
    document.body.classList.add(state.preview.className);
    document.querySelector(".workspace").classList.add(state.preview.className);
    elements.previewExit.hidden = false;
    state.cy.resize();
    state.cy.fit(state.cy.nodes(":visible"), 70);
    syncZoomControl();
  });
  elements.previewExit.addEventListener("click", exitPreview);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && state.preview) {
      exitPreview();
      event.preventDefault();
    }
  });
  window.addEventListener("resize", () => {
    if (!state.cy) return;
    clearTimeout(state.resizeTimer);
    state.resizeTimer = setTimeout(() => {
      if (!state.cy) return;
      state.cy.resize();
      // 位置保持不变，只重新计算缩放和居中，让图形尽量填满新的可视区域。
      state.cy.fit(state.cy.nodes(":visible"), 56);
      updateZoomBounds();
      syncZoomControl();
    }, 120);
  });
  document.getElementById("close-detail").addEventListener("click", clearDetail);
  elements.type.addEventListener("change", () => {
    if (elements.type.value && elements.type.value !== state.activeColumnType) {
      state.activeColumnType = elements.type.value;
      renderGraph(state.currentData);
      return;
    }
    applyFilters();
  });
  elements.relation.addEventListener("change", applyFilters);
  elements.visibilityButton.addEventListener("click", (event) => { event.stopPropagation(); const willOpen = elements.visibilityPanel.hidden; elements.visibilityPanel.hidden = !willOpen; elements.visibilityButton.setAttribute("aria-expanded", String(willOpen)); });
  document.addEventListener("click", (event) => { if (!event.target.closest("#visibility-panel") && !event.target.closest("#visibility-button")) { elements.visibilityPanel.hidden = true; elements.visibilityButton.setAttribute("aria-expanded", "false"); } });
  elements.expand.addEventListener("click", () => {
    if (!state.selected) return;
    const focusId = state.selected.id;
    state.activeColumnType = "*";
    loadGraph({ query: state.currentQuery, focusId, append: true });
  });
  elements.annotationSave.addEventListener("click", saveAnnotation);
  elements.annotationDelete.addEventListener("click", deleteAnnotation);
  elements.detailBack.addEventListener("click", () => {
    if (!state.detailHistory.length) return;
    const current = state.detailHistory.at(-1);
    if (state.detailMode !== "entity" && state.detailMode !== "relationship") {
      state.detailHistory.pop();
    }
    if (!state.detailHistory.length) {
      elements.detailBack.hidden = true;
      return;
    }
    const previous = state.detailHistory.at(-1);
    if (previous.kind === "column") {
      showColumnDetail(previous.type, previous.nodes, { record: false });
    } else {
      showCategoryDetail(previous.type, previous.category, previous.nodes, { record: false });
    }
    elements.detailBack.hidden = state.detailHistory.length < 2;
  });
  elements.passwordForm.addEventListener("submit", (event) => {
    event.preventDefault();
    state.password = elements.passwordInput.value;
    elements.passwordError.textContent = "";
    elements.passwordGate.hidden = true;
    loadGraph();
  });

  if (typeof cytoscape !== "function") {
    elements.loading.hidden = true;
    elements.empty.textContent = "图形组件加载失败";
    elements.empty.hidden = false;
    elements.connection.textContent = "组件异常";
    elements.connection.className = "connection-state error";
  } else elements.passwordInput.focus();
})();
