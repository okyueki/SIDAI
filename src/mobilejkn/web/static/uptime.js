(() => {
  const state = {
    initialized: false,
    targets: [],
    incidents: [],
    summary: {},
    selectedId: null,
    filter: "all",
    search: "",
    incScope: "all",
    meta: {},
    refreshTimer: null,
  };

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

  function formatRelative(iso) {
    if (!iso) return "Belum dicek";
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return iso.replace("T", " ").slice(0, 19);
    const diffSec = Math.max(0, Math.round((Date.now() - dt.getTime()) / 1000));
    if (diffSec < 10) return "Baru saja";
    if (diffSec < 60) return `${diffSec} dtk lalu`;
    const diffMin = Math.round(diffSec / 60);
    if (diffMin < 60) return `${diffMin} mnt lalu`;
    const diffHr = Math.round(diffMin / 60);
    if (diffHr < 24) return `${diffHr} jam lalu`;
    return iso.replace("T", " ").slice(0, 16);
  }

  function formatTimestamp(iso) {
    if (!iso) return "-";
    return iso.replace("T", " ").slice(0, 19);
  }

  function statusInfo(item) {
    if (!item.enabled) return { cls: "is-off", label: "OFF" };
    if (item.status === "UP") return { cls: "is-up", label: "UP" };
    if (item.status === "DOWN") return { cls: "is-down", label: "DOWN" };
    return { cls: "is-wait", label: "WAIT" };
  }

  function latencyClass(ms) {
    if (typeof ms !== "number") return "";
    if (ms < 150) return "is-fast";
    if (ms < 500) return "is-mid";
    return "is-slow";
  }

  function buildHeartbeatBars(item, count = 16) {
    const bars = [];
    const st = statusInfo(item);
    const history = Array.isArray(item.heartbeats) ? item.heartbeats : null;

    if (history !== null) {
      const slice = history.slice(-count);
      const pad = Math.max(0, count - slice.length);
      for (let i = 0; i < pad; i += 1) {
        const cls = !item.enabled ? "kuma-beat is-off" : "kuma-beat";
        const tip = !item.enabled ? "Monitor nonaktif" : "Belum ada data historis";
        bars.push(`<span class="${cls}" title="${esc(tip)}"></span>`);
      }
      if (slice.length === 0 && item.enabled && st.cls === "is-wait" && bars.length > 0) {
        bars[bars.length - 1] = `<span class="kuma-beat is-warn" title="Menunggu probe pertama"></span>`;
      }
      slice.forEach((hb) => {
        const ts = formatTimestamp(hb.checked_at);
        let cls = "kuma-beat";
        let tip = ts;
        if (!item.enabled) {
          cls += " is-off";
          tip = `${ts} · Monitor nonaktif`;
        } else if (hb.ok) {
          cls += " is-up";
          const lat = typeof hb.latency_ms === "number" ? `${hb.latency_ms.toFixed(1)} ms` : "-";
          tip = `${ts} · UP (${lat})`;
        } else {
          cls += " is-down";
          tip = `${ts} · DOWN (${hb.error || "unreachable"})`;
        }
        bars.push(`<span class="${cls}" title="${esc(tip)}"></span>`);
      });
      return bars.join("");
    }

    const fails = Math.max(0, Number(item.consecutive_failures || 0));
    for (let i = 0; i < count; i += 1) {
      const fromEnd = count - 1 - i;
      let cls = "kuma-beat";
      let tip = "Belum ada data historis";
      if (!item.enabled) {
        cls += " is-off";
        tip = "Monitor nonaktif";
      } else if (item.status === "DOWN") {
        cls += fromEnd < Math.max(1, Math.min(fails, count)) ? " is-down" : "";
        tip = fromEnd === 0 ? `DOWN (${item.last_error || "unreachable"})` : tip;
      } else if (item.status === "UP" && fromEnd === 0) {
        cls += " is-up";
        tip = `UP (${typeof item.last_latency_ms === "number" ? item.last_latency_ms.toFixed(1) + " ms" : "-"})`;
      } else if (fromEnd === 0 && st.cls === "is-wait") {
        cls += " is-warn";
        tip = "Menunggu probe pertama";
      }
      bars.push(`<span class="${cls}" title="${esc(tip)}"></span>`);
    }
    return bars.join("");
  }

  function filteredTargets() {
    const q = state.search.trim().toLowerCase();
    return state.targets.filter((item) => {
      if (state.filter === "up" && !(item.enabled && item.status === "UP")) return false;
      if (state.filter === "down" && !(item.enabled && item.status === "DOWN")) return false;
      if (state.filter === "off" && item.enabled) return false;
      if (!q) return true;
      return (
        String(item.name || "").toLowerCase().includes(q) ||
        String(item.target || "").toLowerCase().includes(q) ||
        String(item.kind || "").toLowerCase().includes(q)
      );
    });
  }

  function renderHero() {
    const hero = document.getElementById("kuma-hero");
    const title = document.getElementById("kuma-hero-title");
    const banner = document.getElementById("uptime-status-banner");
    const sum = state.summary || {};
    const down = Number(sum.down || 0);
    const up = Number(sum.up || 0);
    const total = Number(sum.total || 0);

    if (hero) {
      hero.classList.remove("is-ok", "is-err", "is-warn", "is-unknown");
      if (!state.meta.uptime_enabled) {
        hero.classList.add("is-warn");
      } else if (down > 0) {
        hero.classList.add("is-err");
      } else if (up > 0) {
        hero.classList.add("is-ok");
      } else {
        hero.classList.add("is-unknown");
      }
    }

    if (title) {
      if (!state.meta.uptime_enabled) {
        title.textContent = "Uptime Monitor Nonaktif";
      } else if (down > 0) {
        title.textContent = `${down} layanan mengalami gangguan`;
      } else if (total > 0 && up > 0) {
        title.textContent = "Semua layanan terpantau normal";
      } else {
        title.textContent = "Menunggu pemeriksaan pertama";
      }
    }

    if (banner) {
      banner.textContent = state.meta.uptime_enabled
        ? `Worker ${state.meta.uptime_running ? "berjalan" : "menunggu"} · ${up} UP · ${down} DOWN dari ${total} monitor`
        : "Aktifkan worker di tab 09 Diagnostik & Config (Kartu 11 Uptime Monitor).";
    }

    const setTxt = (id, val) => {
      const el = document.getElementById(id);
      if (el) el.textContent = String(val ?? "-");
    };
    const sysCount = state.targets.filter((t) => t.is_system).length;
    const customCount = state.targets.length - sysCount;
    setTxt("up-kpi-total", sum.total ?? 0);
    setTxt("up-kpi-total-sub", `${sysCount} sistem · ${customCount} kustom`);
    setTxt("up-kpi-up", sum.up ?? 0);
    setTxt("up-kpi-down", sum.down ?? 0);
    setTxt(
      "up-kpi-bot",
      state.meta.bot_enabled ? (state.meta.has_bot_token ? "AKTIF" : "NO TOKEN") : "OFF"
    );
  }

  function renderMonitorList() {
    const list = document.getElementById("kuma-monitor-list");
    if (!list) return;
    const items = filteredTargets();
    if (!items.length) {
      list.innerHTML = `<div class="kuma-empty-state">Tidak ada monitor sesuai filter.</div>`;
      return;
    }

    if (!state.selectedId || !state.targets.some((t) => t.id === state.selectedId)) {
      state.selectedId = items[0].id;
    }

    list.innerHTML = items
      .map((item) => {
        const st = statusInfo(item);
        const lat =
          typeof item.last_latency_ms === "number"
            ? `${item.last_latency_ms.toFixed(0)} ms`
            : "-";
        const isSel = item.id === state.selectedId;
        const sysTag = item.is_system ? `<span class="kuma-tag">Sys</span>` : "";
        return `
          <button
            type="button"
            class="kuma-item ${isSel ? "is-selected" : ""}"
            role="option"
            aria-selected="${isSel ? "true" : "false"}"
            data-kuma-select="${esc(item.id)}"
          >
            <div class="kuma-item-top">
              <span class="kuma-item-name-wrap">
                <span class="kuma-status-pill ${st.cls}">${st.label}</span>
                <span class="kuma-item-name">${esc(item.name)}</span>
                ${sysTag}
              </span>
              <span class="kuma-tag">${esc(String(item.kind || "http").toUpperCase())}</span>
            </div>
            <div class="kuma-item-bottom">
              <div class="kuma-beats">${buildHeartbeatBars(item, 16)}</div>
              <span class="kuma-latency ${latencyClass(item.last_latency_ms)}">${esc(lat)}</span>
            </div>
          </button>
        `;
      })
      .join("");
  }

  function renderDetail() {
    const card = document.getElementById("kuma-detail-card");
    if (!card) return;
    const item = state.targets.find((t) => t.id === state.selectedId);
    if (!item) {
      card.innerHTML = `<div class="kuma-empty-state"><p>Pilih salah satu monitor di sebelah kiri untuk melihat detail.</p></div>`;
      return;
    }

    const st = statusInfo(item);
    const lat =
      typeof item.last_latency_ms === "number"
        ? `${item.last_latency_ms.toFixed(1)} ms`
        : "-";
    const toggleLabel = item.enabled ? "Pause Monitor" : "Aktifkan";
    const delBtn = item.is_system
      ? ""
      : `<button type="button" class="btn btn-sm btn-danger kuma-btn" data-up-del="${esc(item.id)}">Hapus</button>`;
    const errBlock = item.last_error
      ? `<div class="kuma-error-box">${esc(item.last_error)}</div>`
      : "";

    card.innerHTML = `
      <div class="kuma-detail-head">
        <div>
          <h3 class="kuma-detail-title">
            <span class="kuma-status-pill ${st.cls}">${st.label}</span>
            <span>${esc(item.name)}</span>
            ${item.is_system ? `<span class="kuma-tag">Sistem</span>` : `<span class="kuma-tag">Kustom</span>`}
          </h3>
          <div class="kuma-endpoint-row">
            <span class="kuma-tag">${esc(String(item.kind || "http").toUpperCase())}</span>
            <code class="kuma-endpoint-code">${esc(item.target)}</code>
          </div>
        </div>
        <div class="kuma-detail-actions">
          <button
            type="button"
            class="btn btn-sm kuma-btn"
            data-up-toggle="${esc(item.id)}"
            data-up-enabled="${item.enabled ? "1" : "0"}"
          >${toggleLabel}</button>
          ${delBtn}
        </div>
      </div>

      <div class="kuma-detail-beats">
        <div class="kuma-detail-beats-head">
          <span>Status Heartbeat Terkini</span>
          <span class="mono">${esc(formatRelative(item.last_checked_at))}</span>
        </div>
        <div class="kuma-beats">${buildHeartbeatBars(item, 28)}</div>
      </div>

      <div class="kuma-meta-grid">
        <div class="kuma-meta-tile">
          <span class="kuma-meta-label">Latensi Terakhir</span>
          <span class="kuma-meta-val ${latencyClass(item.last_latency_ms)}">${esc(lat)}</span>
        </div>
        <div class="kuma-meta-tile">
          <span class="kuma-meta-label">Interval Cek</span>
          <span class="kuma-meta-val">${esc(item.interval_seconds)} dtk</span>
        </div>
        <div class="kuma-meta-tile">
          <span class="kuma-meta-label">Timeout</span>
          <span class="kuma-meta-val">${esc(item.timeout_seconds)} dtk</span>
        </div>
        <div class="kuma-meta-tile">
          <span class="kuma-meta-label">Gagal Beruntun</span>
          <span class="kuma-meta-val">${esc(item.consecutive_failures)} / ${esc(item.failure_threshold)}</span>
        </div>
      </div>

      ${errBlock}
    `;
  }

  function renderIncidents() {
    const wrap = document.getElementById("kuma-incident-timeline");
    if (!wrap) return;
    const items =
      state.incScope === "selected" && state.selectedId
        ? state.incidents.filter((i) => i.target_id === state.selectedId)
        : state.incidents;

    if (!items.length) {
      wrap.innerHTML = `<div class="kuma-empty-state">Belum ada insiden tercatat. Layanan berjalan mulus.</div>`;
      return;
    }

    wrap.innerHTML = items
      .map((inc) => {
        const isDown = inc.event === "DOWN";
        const ts = inc.resolved_at || inc.started_at || "";
        return `
          <div class="kuma-event ${isDown ? "is-down" : "is-up"}">
            <span class="kuma-event-dot" aria-hidden="true"></span>
            <div class="kuma-event-body">
              <div class="kuma-event-top">
                <span class="kuma-status-pill ${isDown ? "is-down" : "is-up"}">${isDown ? "DOWN" : "RECOVERED"}</span>
                <span class="kuma-event-name">${esc(inc.target_name)}</span>
                <span class="kuma-event-time" title="${esc(formatTimestamp(ts))}">${esc(formatRelative(ts))}</span>
              </div>
              <div class="kuma-event-detail">${esc(inc.detail || "-")}</div>
            </div>
          </div>
        `;
      })
      .join("");
  }

  function renderAll() {
    renderHero();
    renderMonitorList();
    renderDetail();
    renderIncidents();
  }

  async function refreshUptimePage() {
    const banner = document.getElementById("uptime-status-banner");
    try {
      const [statusData, incData] = await Promise.all([
        apiJson("/api/uptime/status"),
        apiJson("/api/uptime/incidents?limit=30"),
      ]);
      state.meta = {
        uptime_enabled: Boolean(statusData.uptime_enabled),
        uptime_running: Boolean(statusData.uptime_running),
        bot_enabled: Boolean(statusData.bot_enabled),
        has_bot_token: Boolean(statusData.has_bot_token),
      };
      state.summary = statusData.summary || {};
      state.targets = statusData.targets || [];
      state.incidents = incData.incidents || [];
      renderAll();
    } catch (err) {
      if (banner) banner.textContent = `Gagal memuat Uptime: ${err.message}`;
    }
  }

  function openAddModal() {
    const modal = document.getElementById("kuma-add-modal");
    const st = document.getElementById("up-form-status");
    if (st) {
      st.textContent = "";
      st.className = "hint kuma-span-2";
    }
    if (modal) {
      modal.hidden = false;
      const firstInput = document.getElementById("up-form-name");
      if (firstInput) setTimeout(() => firstInput.focus(), 30);
    }
  }

  function closeAddModal() {
    const modal = document.getElementById("kuma-add-modal");
    if (modal) modal.hidden = true;
  }

  function bindEvents() {
    const refreshBtn = document.getElementById("uptime-refresh-btn");
    if (refreshBtn) refreshBtn.addEventListener("click", () => void refreshUptimePage());

    const checkBtn = document.getElementById("uptime-check-now-btn");
    if (checkBtn) {
      checkBtn.addEventListener("click", async () => {
        checkBtn.disabled = true;
        const banner = document.getElementById("uptime-status-banner");
        if (banner) banner.textContent = "Menjalankan probe ke semua monitor aktif...";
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

    document.getElementById("kuma-open-add-btn")?.addEventListener("click", openAddModal);
    document.getElementById("kuma-close-add-btn")?.addEventListener("click", closeAddModal);
    document.getElementById("kuma-cancel-add-btn")?.addEventListener("click", closeAddModal);

    const modal = document.getElementById("kuma-add-modal");
    if (modal) {
      modal.addEventListener("click", (ev) => {
        if (ev.target === modal) closeAddModal();
      });
    }
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && modal && !modal.hidden) closeAddModal();
    });

    const searchInput = document.getElementById("kuma-search-input");
    if (searchInput) {
      searchInput.addEventListener("input", () => {
        state.search = searchInput.value || "";
        renderMonitorList();
        renderDetail();
      });
    }

    document.querySelectorAll("[data-kuma-filter]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.filter = btn.getAttribute("data-kuma-filter") || "all";
        document.querySelectorAll("[data-kuma-filter]").forEach((b) => {
          const active = b === btn;
          b.classList.toggle("is-active", active);
          b.setAttribute("aria-selected", active ? "true" : "false");
        });
        renderMonitorList();
        renderDetail();
      });
    });

    document.querySelectorAll("[data-inc-scope]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.incScope = btn.getAttribute("data-inc-scope") || "all";
        document.querySelectorAll("[data-inc-scope]").forEach((b) => {
          b.classList.toggle("is-active", b === btn);
        });
        renderIncidents();
      });
    });

    const list = document.getElementById("kuma-monitor-list");
    if (list) {
      list.addEventListener("click", (ev) => {
        const row = ev.target.closest("[data-kuma-select]");
        if (!row) return;
        state.selectedId = row.getAttribute("data-kuma-select");
        renderMonitorList();
        renderDetail();
        renderIncidents();
      });
    }

    const detail = document.getElementById("kuma-detail-card");
    if (detail) {
      detail.addEventListener("click", async (ev) => {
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
          if (state.selectedId === id) state.selectedId = null;
          await refreshUptimePage();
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
          const res = await apiJson("/api/uptime/targets", {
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
          if (res.target?.id) state.selectedId = res.target.id;
          closeAddModal();
          await refreshUptimePage();
        } catch (err) {
          if (st) {
            st.textContent = `Gagal menambah monitor: ${err.message}`;
            st.className = "hint error kuma-span-2";
          }
        }
      });
    }
  }

  function ensureAutoRefresh() {
    if (state.refreshTimer) return;
    state.refreshTimer = setInterval(() => {
      if (document.hidden) return;
      const hero = document.getElementById("kuma-hero");
      if (!hero || hero.offsetParent === null) return;
      void refreshUptimePage();
    }, 15000);
  }

  window.initUptimePage = async function initUptimePage() {
    if (!state.initialized) {
      state.initialized = true;
      bindEvents();
    }
    ensureAutoRefresh();
    await refreshUptimePage();
  };
})();
