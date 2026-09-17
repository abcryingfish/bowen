const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const files = [
    "shared/chart_board_core.js",
    "shared/chart_board_info_core.js",
    "结果展示/index.html",
];

function loadResolver(relativePath, { protocol = "https:", search = "", storage = {} } = {}) {
    const source = fs.readFileSync(path.join(__dirname, relativePath), "utf8");
    const isResults = relativePath.endsWith(".html");
    const name = isResults ? "getApiBase" : "resolveApiBaseUrl";
    const start = source.indexOf(`function ${name}()`);
    const nextSection = isResults ? source.indexOf("function apiUrl(", start)
        : source.indexOf("\n\n", source.indexOf("\n}", start) + 2);
    assert.notEqual(start, -1, `${relativePath} 缺少 resolveApiBaseUrl`);
    assert.notEqual(nextSection, -1, `${relativePath} 无法定位 resolveApiBaseUrl 结尾`);

    const context = {
        URL,
        URLSearchParams,
        localStorage: { getItem: (key) => storage[key] || null },
        window: {
            location: {
                protocol,
                hostname: "bowenquant.yishida.online",
                origin: "https://bowenquant.yishida.online",
                search,
            },
        },
    };
    vm.runInNewContext(`${source.slice(start, nextSection)}\nresult = ${name}();`, context);
    return context.result;
}

for (const file of files) {
    assert.equal(
        loadResolver(file),
        "https://bowenquant.yishida.online",
        `${file} 在 HTTPS 下必须使用同域 API`,
    );
    assert.equal(loadResolver(file, { protocol: "http:" }), "http://bowenquant.yishida.online:8000");
    assert.equal(loadResolver(file, { storage: { API_BASE_URL: "localhost:8123" } }), "http://localhost:8123");
    assert.equal(loadResolver(file, { search: "?api=https://example.org" }), "https://example.org");
}

console.log("API 地址解析测试通过");
