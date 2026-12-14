(function () {
    "use strict";

    const list = document.querySelector(".model-list");
    const panels = document.getElementById("model-panels");
    const dialog = document.getElementById("model-unlock");
    const form = document.getElementById("unlock-form");
    const password = document.getElementById("model-password");
    const error = document.getElementById("unlock-error");
    const submit = form.querySelector("[type=submit]");
    const unlocked = new Map();
    let pendingRow = null;
    let request = null;

    function showModel(row) {
        const id = row.dataset.modelId;
        for (const [modelId, panel] of unlocked) panel.hidden = modelId !== id;
        for (const item of list.querySelectorAll("[data-model-id]")) {
            item.classList.toggle("is-active", item === row);
            if (item === row) item.setAttribute("aria-current", "true");
            else item.removeAttribute("aria-current");
        }
        for (const status of document.querySelectorAll("[data-status-for]")) {
            status.hidden = status.dataset.statusFor !== id;
        }
        document.getElementById("model-hint").hidden = true;
    }

    list.addEventListener("click", (event) => {
        const row = event.target.closest("button[data-model-id]");
        if (!row || dialog.open) return;
        if (unlocked.has(row.dataset.modelId)) {
            showModel(row);
            return;
        }
        pendingRow = row;
        const name = row.querySelector(".model-row-name")?.textContent || row.textContent.trim();
        document.getElementById("unlock-title").textContent = `解锁 · ${name}`;
        form.reset();
        error.textContent = "";
        submit.disabled = false;
        dialog.showModal();
        password.focus();
    });

    function closeDialog() {
        request?.abort();
        request = null;
        pendingRow = null;
        form.reset();
        dialog.close();
    }

    document.getElementById("unlock-cancel").addEventListener("click", closeDialog);
    dialog.addEventListener("cancel", (event) => {
        event.preventDefault();
        closeDialog();
    });

    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const row = pendingRow;
        if (!row || request) return;
        const controller = new AbortController();
        request = controller;
        submit.disabled = true;
        error.textContent = "";
        const id = row.dataset.modelId;
        try {
            const response = await fetch("/quant-models/unlock", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ model: id, password: password.value }),
                signal: controller.signal,
                cache: "no-store",
            });
            const result = await response.json();
            if (request !== controller) return;
            if (!response.ok || typeof result.html !== "string") {
                error.textContent = result.error || "暂时无法解锁，请重试";
                password.select();
                return;
            }
            const panel = document.createElement("div");
            panel.innerHTML = result.html; // 主站从该模型的固定模板读取。
            panels.append(panel);
            unlocked.set(id, panel);
            row.removeAttribute("aria-haspopup");
            closeDialog();
            showModel(row);
            panel.dispatchEvent(new CustomEvent("model-unlocked", { bubbles: true, detail: { id } }));
        } catch {
            if (request === controller) error.textContent = "无法连接解锁服务，请重试";
        } finally {
            if (request === controller) {
                request = null;
                submit.disabled = false;
            }
        }
    });
})();
