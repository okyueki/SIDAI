(() => {
  let _uptimeInitDone = false;

  async function apiJson(url, options = {}) {
    const resp = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const text = await resp.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch (_err) {
      data = { detail: text };
    }
    if (!resp.ok) {
      throw new Error(data.detail || `HTTP ${resp.status}`);
    }
    return data;
  }

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function statusBadge(item) {
    if (!item.enabled) return `<span class="pill">Nonaktif</span>`;
    if (item.status === "UP") return `<span class="pill pill-ok">UP</span>`;
    if (item.status === "DOWN") return `<span class="pill pill-err">DOWN</span>`;
    return `<span class="pill pill-warn">UNKNOWN</span>`;
  }

  function renderTargets(targets) {
    const tbody = document.getElementById("uptime-targets-tbody");
    if (!tbody) return;
    if (!targets || !targets.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="hint">Belum ada target monitor.</td></tr>`;
      return;
    }
    tbody.innerHTML = targets
      .map((item) => {
        const latency =
          typeof item.last_latency_ms === "number"
            ? `${item.last_latency_ms.toFixed(1)} ms`
            : "-";
        const checked = item.last_checked_at ? item.last_checked_at.replace("T", " ").slice(0, 19) : "-";
        const toggleLabel = item.enabled ? "Nonaktifkan" : "Aktifkan";
        const delBtn = item.is_system
          ? ""
          : `<button type="button" class="btn btn-sm btn-danger" data-up-del="${esc(item.id)}">Hapus</button>`;
        const sysTag = item.is_system ? `<span class="pill" style="margin-left:6px;">Sistem</span>` : "";
        const errHint = item.last_error ? `<div class="hint" style="margin-top:2px;">${esc(item.last_error)}</div>` : "";
        return `
          <tr>
            <td><strong>${esc(item.name)}</strong>${sysTag}${errHint}</td>
            <td class="mono">${esc(String(item.kind || "").toUpperCase())}</td>
            <td class="mono">${esc(item.target)}</td>
            <td>${statusBadge(item)}</td>
            <td class="mono">${esc(latency)}</td>
            <td class="mono">${esc(checked)}</td>
            <td>
              <div class="toolbar-inline" style="gap:6px;">
                <button type="button" class="btn btn-sm" data-up-toggle="${esc(item.id)}" data-up-enabled="${item.enabled ? "1" : "0"}">${toggleLabel}</button>
                ${delBtn}
              </div>
            </td>
          </tr>
        `;
      })
      .join("");
  }

  function renderIncidents(incidents) {
    const tbody = document.getElementById("uptime-incidents-tbody");
    if (!tbody) return;
    if (!incidents || !incidents.length) {
      tbody.innerHTML = `<tr><td colspan="4" class="hint">Belum ada insiden tercatat.</td></tr>`;
      return;
    }
    tbody.innerHTML = incidents
      .map((inc) => {
        const ts = (inc.resolved_at || inc.started_at || "-").replace("T", " ").slice(0, 19);
        const pill =
          inc.event === "DOWN"
            ? `<span class="pill pill-err">DOWN</span>`
            : `<span class="pill pill-ok">RECOVERED</span>`;
        return `
          <tr>
            <td class="mono">${esc(ts)}</td>
            <td>${esc(inc.target_name)}</td>
            <td>${pill}</td>
            <td>${esc(inc.detail || "-")}</td>
          </tr>
        `;
      })
      .join("");
  }

  async function refreshUptimePage() {
    const banner = document.getElementById("uptime-status-banner");
    try {
      const [statusData, incData] = await Promise.all([
        apiJson("/api/uptime/status"),
        apiJson("/api/uptime/incidents?limit=30"),
      ]);
      const sum = statusData.summary || {};
      const setTxt = (id, val) => {
        const el = document.getElementById(id);
        if (el) el.textContent = String(val ?? "-");
      };
      setTxt("up-kpi-total", sum.total ?? 0);
      setTxt("up-kpi-up", sum.up ?? 0);
      setTxt("up-kpi-down", sum.down ?? 0);
      setTxt("up-kpi-bot", statusData.bot_enabled ? (statusData.has_bot_token ? "AKTIF" : "NO TOKEN") : "NONAKTIF");

      if (banner) {
        banner.textContent = statusData.uptime_enabled
          ? `Uptime Monitor aktif (${statusData.uptime_running ? "Worker berjalan" : "Menunggu worker"}).`
          : "Uptime Monitor nonaktif. Aktifkan di tab 09 Diagnostik & Config (Kartu 11).";
      }
      renderTargets(statusData.targets || []);
      renderIncidents(incData.incidents || []);
    } catch (err) {
      if (banner) banner.textContent = `Gagal memuat Uptime: ${err.message}`;
    }
  }

  function bindEvents() {
    const refreshBtn = document.getElementById("uptime-refresh-btn");
    if (refreshBtn) refreshBtn.addEventListener("click", () => void refreshUptimePage());

    const checkBtn = document.getElementById("uptime-check-now-btn");
    if (checkBtn) {
      checkBtn.addEventListener("click", async () => {
        checkBtn.disabled = true;
        const banner = document.getElementById("uptime-status-banner");
        if (banner) banner.textContent = "Menjalankan probe ke semua target aktif...";
        try {
          await apiJson("/api/uptime/check-now", { method: "POST" });
          await refreshUptimePage();
        } catch (err) {
          if (banner) banner.textContent = `Gagal probe: ${err.message}`;
        } finally {
          checkBtn.disabled = false;
        }
      });
    }

    const addForm = document.getElementById("uptime-add-form");
    if (addForm) {
      addForm.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const st = document.getElementById("up-form-status");
        const val = (id) => String(document.getElementById(id)?.value ?? "").trim();
        const num = (id, fb) => {
          const parsed = Number.parseInt(val(id), 10);
          return Number.isNaN(parsed) ? fb : parsed;
        };
        try {
          await apiJson("/api/uptime/targets", {
            method: "POST",
            body: JSON.stringify({
              name: val("up-form-name"),
              kind: val("up-form-kind") || "http",
              target: val("up-form-target"),
              interval_seconds: num("up-form-interval", 60),
              timeout_seconds: num("up-form-timeout", 5),
              failure_threshold: num("up-form-threshold", 3),
              enabled: true,
            }),
          });
          addForm.reset();
          if (st) {
            st.textContent = "Target monitor berhasil ditambahkan.";
            st.className = "hint ok";
          }
          await refreshUptimePage();
        } catch (err) {
          if (st) {
            st.textContent = `Gagal menambah target: ${err.message}`;
            st.className = "hint error";
          }
        }
      });
    }

    const tbody = document.getElementById("uptime-targets-tbody");
    if (tbody) {
      tbody.addEventListener("click", async (ev) => {
        const toggleBtn = ev.target.closest("[data-up-toggle]");
        if (toggleBtn) {
          const id = toggleBtn.getAttribute("data-up-toggle");
          const enabled = toggleBtn.getAttribute("data-up-enabled") !== "1";
          await apiJson(`/api/uptime/targets/${encodeURIComponent(id)}`, {
            method: "PUT",
            body: JSON.stringify({ enabled }),
          });
          await refreshUptimePage();
          return;
        }
        const delBtn = ev.target.closest("[data-up-del]");
        if (delBtn) {
          const id = delBtn.getAttribute("data-up-del");
          await apiJson(`/api/uptime/targets/${encodeURIComponent(id)}`, {
            method: "DELETE",
          });
          await refreshUptimePage();
        }
      });
    }
  }

  window.initUptimePage = async function initUptimePage() {
    if (!_uptimeInitDone) {
      _uptimeInitDone = true;
      bindEvents();
    }
    await refreshUptimePage();
  };
})();
