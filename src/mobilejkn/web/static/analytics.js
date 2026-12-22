(() => {
  const state = {
    initialized: false,
    range: "7d",
    service: "all",
    tplStatus: "open",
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
    if (!resp.ok) throw new Error(data.detail || `HTTP ${resp.status}`);
    return data;
  }

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function setTxt(id, val) {
    const el = document.getElementById(id);
    if (el) el.textContent = String(val ?? "-");
  }

  function renderInsights(insights) {
    const box = document.getElementById("la-insights-strip");
    if (!box) return;
    if (!insights || !insights.length) {
      box.innerHTML = "";
      return;
    }
    box.innerHTML = insights
      .map(
        (ins) => `
          <div class="la-insight-card is-${esc(ins.tone || "info")}">
            <span class="la-insight-title">${esc(ins.title)}</span>
            <span class="la-insight-detail">${esc(ins.detail)}</span>
          </div>
        `
      )
      .join("");
  }

  function renderServiceBreakdown(items) {
    const box = document.getElementById("la-service-breakdown");
    if (!box) return;
    if (!items || !items.length) {
      box.innerHTML = `<div class="kuma-empty-state">Belum ada distribusi layanan.</div>`;
      return;
    }
    box.innerHTML = items
      .map((s) => {
        const tot = Math.max(1, Number(s.total || 0));
        const pOk = (Number(s.ok || 0) / tot) * 100;
        const pWarn = (Number(s.warn || 0) / tot) * 100;
        const pErr = (Number(s.error || 0) / tot) * 100;
        return `
          <div class="la-svc-row" title="OK: ${s.ok}, Warn: ${s.warn}, Error: ${s.error}">
            <div class="la-svc-meta">
              <span class="la-svc-name">${esc(s.service)}</span>
              <span class="la-svc-pct">${esc(s.success_rate_pct)}% OK · ${esc(s.total)} event</span>
            </div>
            <div class="la-svc-track">
              <span class="la-svc-seg is-ok" style="width:${pOk.toFixed(1)}%"></span>
              <span class="la-svc-seg is-warn" style="width:${pWarn.toFixed(1)}%"></span>
              <span class="la-svc-seg is-err" style="width:${pErr.toFixed(1)}%"></span>
            </div>
          </div>
        `;
      })
      .join("");
  }

  function renderWeekdayChart(items) {
    const box = document.getElementById("la-weekday-chart");
    if (!box) return;
    const list = items || [];
    const maxVal = Math.max(1, ...list.map((d) => Number(d.issues || 0)));
    box.innerHTML = list
      .map((d) => {
        const val = Number(d.issues || 0);
        const h = val > 0 ? Math.max(8, Math.round((val / maxVal) * 100)) : 0;
        return `
          <div class="la-wd-col" title="${esc(d.day)}: ${val} warn/error dari ${d.total} event">
            <span class="la-wd-val">${val}</span>
            <div class="la-wd-bar-wrap">
              <div class="la-wd-bar" style="height:${h}%"></div>
            </div>
            <span class="la-wd-lbl">${esc(d.day)}</span>
          </div>
        `;
      })
      .join("");
  }

  function renderTrendChart(series) {
    const box = document.getElementById("la-trend-chart");
    const axis = document.getElementById("la-trend-axis");
    if (!box) return;
    if (!series || !series.length) {
      box.innerHTML = `<div class="kuma-empty-state" style="width:100%;">Belum ada data tren pada rentang ini.</div>`;
      if (axis) axis.innerHTML = "";
      return;
    }
    const visible = series.slice(-48);
    const maxVal = Math.max(1, ...visible.map((p) => (p.ok || 0) + (p.warn || 0) + (p.error || 0)));
    box.innerHTML = visible
      .map((p) => {
        const ok = Number(p.ok || 0);
        const warn = Number(p.warn || 0);
        const err = Number(p.error || 0);
        const hOk = Math.round((ok / maxVal) * 100);
        const hWarn = Math.round((warn / maxVal) * 100);
        const hErr = Math.round((err / maxVal) * 100);
        const tip = `${p.bucket.replace("T", " ").slice(0, 16)} · OK: ${ok}, Warn: ${warn}, Error: ${err}`;
        return `
          <div class="la-bar-col" title="${esc(tip)}">
            ${err > 0 ? `<div class="la-bar-seg is-err" style="height:${Math.max(4, hErr)}%"></div>` : ""}
            ${warn > 0 ? `<div class="la-bar-seg is-warn" style="height:${Math.max(4, hWarn)}%"></div>` : ""}
            ${ok > 0 ? `<div class="la-bar-seg is-ok" style="height:${Math.max(3, hOk)}%"></div>` : ""}
          </div>
        `;
      })
      .join("");
    if (axis) {
      const first = visible[0].bucket.replace("T", " ").slice(5, 16);
      const mid = visible[Math.floor(visible.length / 2)].bucket.replace("T", " ").slice(5, 16);
      const last = visible[visible.length - 1].bucket.replace("T", " ").slice(5, 16);
      axis.innerHTML = `<span>${esc(first)}</span><span>${esc(mid)}</span><span>${esc(last)}</span>`;
    }
  }

  function renderHeatmap(heatmap) {
    const box = document.getElementById("la-hour-heatmap");
    if (!box) return;
    const items = heatmap || [];
    const maxVal = Math.max(1, ...items.map((x) => Number(x.issues || 0)));
    box.innerHTML = items
      .map((x) => {
        const val = Number(x.issues || 0);
        const ratio = val / maxVal;
        let cls = "la-heat-cell";
        if (val > 0 && ratio >= 0.75) cls += " lvl-4";
        else if (val > 0 && ratio >= 0.45) cls += " lvl-3";
        else if (val > 0 && ratio >= 0.2) cls += " lvl-2";
        else if (val > 0) cls += " lvl-1";
        return `
          <div class="${cls}" title="Jam ${esc(x.hour)}:00 — ${val} warn/error">
            <span class="la-heat-hr">${esc(x.hour)}</span>
            <span class="la-heat-val">${val}</span>
          </div>
        `;
      })
      .join("");
  }

  function renderTemplates(templates) {
    const box = document.getElementById("la-templates-list");
    if (!box) return;
    if (!templates || !templates.length) {
      box.innerHTML = `<div class="kuma-empty-state">Tidak ada pola error untuk filter ini.</div>`;
      return;
    }
    box.innerHTML = templates
      .map((tpl) => {
        const newTag = tpl.is_new ? `<span class="kuma-status-pill is-wait">BARU</span>` : "";
        const stTag =
          tpl.status === "resolved"
            ? `<span class="kuma-status-pill is-up">SELESAI</span>`
            : tpl.status === "ignored"
            ? `<span class="kuma-status-pill is-off">ABAIKAN</span>`
            : "";
        return `
          <div class="la-tpl-item">
            <div class="la-tpl-top">
              <div class="kuma-item-name-wrap">
                <span class="kuma-tag">${esc(tpl.service)}</span>
                <span class="kuma-status-pill is-down">${esc(tpl.count)}x</span>
                ${newTag}${stTag}
              </div>
              <div class="la-tpl-actions">
                <button type="button" class="btn btn-sm kuma-btn" data-tpl-act="resolved" data-tpl-id="${esc(tpl.template_id)}">Selesai</button>
                <button type="button" class="btn btn-sm kuma-btn" data-tpl-act="ignored" data-tpl-id="${esc(tpl.template_id)}">Abaikan</button>
                ${tpl.status !== "open" ? `<button type="button" class="btn btn-sm kuma-btn" data-tpl-act="open" data-tpl-id="${esc(tpl.template_id)}">Buka Lagi</button>` : ""}
              </div>
            </div>
            <div class="la-tpl-pattern">${esc(tpl.pattern)}</div>
            <div class="la-tpl-rec">${esc(tpl.recommendation)}</div>
            <div class="la-tpl-sample">Contoh terakhir: ${esc(tpl.sample_message)}</div>
          </div>
        `;
      })
      .join("");
  }

  function renderStuckEntities(entities) {
    const box = document.getElementById("la-stuck-list");
    if (!box) return;
    if (!entities || !entities.length) {
      box.innerHTML = `<div class="kuma-empty-state">Tidak ada entity stuck retry berulang.</div>`;
      return;
    }
    box.innerHTML = entities
      .map(
        (ent) => `
          <div class="la-stuck-row">
            <div style="min-width:0;">
              <div class="kuma-item-name-wrap" style="margin-bottom:3px;">
                <span class="kuma-tag">${esc(ent.service)}</span>
                <code class="kuma-endpoint-code">${esc(ent.entity_id)}</code>
                ${Number(ent.duration_minutes || 0) > 0 ? `<span class="kuma-tag">${esc(ent.duration_minutes)} mnt</span>` : ""}
              </div>
              <div class="la-tpl-sample">${esc(ent.last_message)}</div>
            </div>
            <div style="display:flex; flex-direction:column; align-items:flex-end; gap:4px;">
              <span class="kuma-status-pill is-down">${esc(ent.retries)}x</span>
              <button type="button" class="btn btn-sm kuma-btn" data-copy-id="${esc(ent.entity_id)}">Salin</button>
            </div>
          </div>
        `
      )
      .join("");
  }

  function renderAnomalies(anomalies) {
    const box = document.getElementById("la-anomalies-list");
    if (!box) return;
    if (!anomalies || !anomalies.length) {
      box.innerHTML = `<div class="kuma-empty-state">Belum ada lonjakan anomali terdeteksi.</div>`;
      return;
    }
    box.innerHTML = anomalies
      .map(
        (an) => `
          <div class="kuma-event ${an.status === "open" ? "is-down" : "is-up"}">
            <span class="kuma-event-dot" aria-hidden="true"></span>
            <div class="kuma-event-body">
              <div class="kuma-event-top">
                <span class="kuma-tag">${esc(an.service)}</span>
                <span class="kuma-status-pill ${an.status === "open" ? "is-down" : "is-up"}">${esc(an.mode)}</span>
                <span class="kuma-event-name">Skor ${esc(an.score)}</span>
                <span class="kuma-event-time">${esc(String(an.bucket || "").replace("T", " ").slice(0, 16))}</span>
              </div>
              <div class="kuma-event-detail">${esc(an.summary)}</div>
              ${an.status === "open" ? `<div style="margin-top:4px;"><button type="button" class="btn btn-sm kuma-btn" data-anom-resolve="${esc(an.id)}">Tandai Ditangani</button></div>` : ""}
            </div>
          </div>
        `
      )
      .join("");
  }

  async function refreshAnalyticsPage() {
    const sub = document.getElementById("la-subtitle");
    try {
      const q = `range=${encodeURIComponent(state.range)}`;
      const qs = `${q}&service=${encodeURIComponent(state.service)}`;
      const [ov, tr, tpl, stuck, anom] = await Promise.all([
        apiJson(`/api/analytics/overview?${q}`),
        apiJson(`/api/analytics/trends?${qs}`),
        apiJson(`/api/analytics/templates?${qs}&status=${encodeURIComponent(state.tplStatus)}&limit=30`),
        apiJson(`/api/analytics/stuck-entities?${q}&limit=25`),
        apiJson(`/api/analytics/anomalies?range=${state.range === "24h" ? "7d" : state.range}&limit=25`),
      ]);
      setTxt("la-kpi-total", ov.total_events ?? 0);
      setTxt("la-kpi-total-sub", `Dropped queue: ${ov.dropped_count ?? 0}`);
      setTxt("la-kpi-rate", `${ov.error_rate_pct ?? 0}%`);
      setTxt("la-kpi-rate-sub", `${ov.error_count ?? 0} error · ${ov.warn_count ?? 0} warn`);
      setTxt("la-kpi-anomalies", ov.active_anomalies ?? 0);
      setTxt("la-kpi-new-tpl", `${ov.new_templates ?? 0} pola error baru`);
      setTxt("la-kpi-stuck", ov.stuck_entities ?? 0);
      setTxt(
        "la-mode-badge",
        ov.anomaly_mode === "half_space_trees" ? "HalfSpaceTrees Aktif" : "Baseline Z-Score"
      );
      setTxt("la-miner-sub", `Engine: ${ov.miner_engine || "-"} · otomatis kelompokkan format error baru`);
      if (sub) sub.textContent = `Sumber: stream log internal (0 query ke MySQL Khanza) · retensi 30h raw / 2th rollup`;

      renderInsights(tr.insights || []);
      renderTrendChart(tr.series || []);
      renderHeatmap(tr.hour_heatmap || []);
      renderServiceBreakdown(tr.service_breakdown || []);
      renderWeekdayChart(tr.weekday_pattern || []);
      renderTemplates(tpl.templates || []);
      renderStuckEntities(stuck.entities || []);
      renderAnomalies(anom.anomalies || []);
    } catch (err) {
      if (sub) sub.textContent = `Gagal memuat analisa log: ${err.message}`;
    }
  }

  function bindEvents() {
    document.getElementById("la-refresh-btn")?.addEventListener("click", () => void refreshAnalyticsPage());
    document.getElementById("la-range-select")?.addEventListener("change", (ev) => {
      state.range = ev.target.value || "7d";
      void refreshAnalyticsPage();
    });
    document.getElementById("la-service-select")?.addEventListener("change", (ev) => {
      state.service = ev.target.value || "all";
      void refreshAnalyticsPage();
    });

    document.querySelectorAll("[data-la-tpl-status]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.tplStatus = btn.getAttribute("data-la-tpl-status") || "open";
        document.querySelectorAll("[data-la-tpl-status]").forEach((b) => {
          b.classList.toggle("is-active", b === btn);
        });
        void refreshAnalyticsPage();
      });
    });

    document.getElementById("la-templates-list")?.addEventListener("click", async (ev) => {
      const btn = ev.target.closest("[data-tpl-act]");
      if (!btn) return;
      const id = btn.getAttribute("data-tpl-id");
      const status = btn.getAttribute("data-tpl-act");
      await apiJson(`/api/analytics/templates/${encodeURIComponent(id)}/status`, {
        method: "PATCH",
        body: JSON.stringify({ status }),
      });
      await refreshAnalyticsPage();
    });

    document.getElementById("la-stuck-list")?.addEventListener("click", async (ev) => {
      const btn = ev.target.closest("[data-copy-id]");
      if (!btn) return;
      const text = btn.getAttribute("data-copy-id") || "";
      try {
        await navigator.clipboard.writeText(text);
        btn.textContent = "Disalin";
        setTimeout(() => (btn.textContent = "Salin"), 1200);
      } catch (_err) {
        // clipboard may be blocked on non-HTTPS origin
      }
    });

    document.getElementById("la-anomalies-list")?.addEventListener("click", async (ev) => {
      const btn = ev.target.closest("[data-anom-resolve]");
      if (!btn) return;
      const id = btn.getAttribute("data-anom-resolve");
      await apiJson(`/api/analytics/anomalies/${encodeURIComponent(id)}/status`, {
        method: "PATCH",
        body: JSON.stringify({ status: "resolved" }),
      });
      await refreshAnalyticsPage();
    });
  }

  window.initAnalyticsPage = async function initAnalyticsPage() {
    if (!state.initialized) {
      state.initialized = true;
      bindEvents();
    }
    await refreshAnalyticsPage();
  };
})();
