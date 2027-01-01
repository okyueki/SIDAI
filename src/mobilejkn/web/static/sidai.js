(() => {
  const CMD_ITEMS = [
    { label: "Beranda", group: "Overview", action: () => goPage("beranda") },
    { label: "Task ID MJKN", group: "Overview", action: () => goPage("monitor") },
    { label: "Data Antrean", group: "Overview", action: () => goPage("data") },
    { label: "Analisa Log", group: "Overview", action: () => goPage("analytics") },
    { label: "Server BPJS", group: "Integrasi", action: () => goPage("bpjs") },
    { label: "Aplicares Bed", group: "Integrasi", action: () => goPage("aplicares") },
    { label: "Satu Sehat", group: "Integrasi", action: () => goPage("satusehat") },
    { label: "Modality Worklist", group: "Radiologi & data", action: () => goPage("mwl") },
    { label: "Orthanc & DICOM", group: "Radiologi & data", action: () => goPage("orthanc") },
    { label: "DB Sync & Backup", group: "Radiologi & data", action: () => goPage("dbsync") },
    { label: "Ticketing", group: "Sistem", action: () => goPage("ticketing") },
    { label: "Uptime & Bot IT", group: "Sistem", action: () => goPage("uptime") },
    { label: "Laporan WA", group: "Sistem", action: () => goPage("wareport") },
    { label: "Diagnostik & Config", group: "Sistem", action: () => goPage("diagnostics") },
    { label: "Aksi: Sync BPJS Sekarang", group: "Aksi cepat", action: () => void triggerSyncBpjs() },
    { label: "Aksi: Cek Semua Uptime", group: "Aksi cepat", action: () => void triggerUptimeCheck() },
    { label: "Aksi: Ganti Tema Light / Dark", group: "Tampilan", action: () => toggleTheme() },
  ];

  function toggleTheme() {
    const isLight = document.documentElement.getAttribute("data-theme") === "light";
    if (isLight) {
      document.documentElement.removeAttribute("data-theme");
      try { localStorage.setItem("sidai-theme", "dark"); } catch (_e) {}
      sidaiToast("Tema Dark NOC aktif", "info");
    } else {
      document.documentElement.setAttribute("data-theme", "light");
      try { localStorage.setItem("sidai-theme", "light"); } catch (_e) {}
      sidaiToast("Tema White / Light aktif", "info");
    }
    if (document.getElementById("page-beranda")?.classList.contains("active")) {
      void refreshBeranda();
    }
  }

  let cmdIndex = 0;
  let cmdFiltered = CMD_ITEMS.slice();
  let berandaTimer = null;
  let berandaInFlight = false;
  let activePageTriggers = [];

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

  function sidaiToast(message, tone = "info") {
    const stack = document.getElementById("sidai-toast-stack");
    if (!stack) return;
    const node = document.createElement("div");
    node.className = `sidai-toast is-${tone}`;
    node.textContent = message;
    stack.appendChild(node);
    setTimeout(() => {
      node.classList.add("is-out");
      setTimeout(() => node.remove(), 220);
    }, 3200);
  }
  window.sidaiToast = sidaiToast;

  function goPage(pageKey) {
    const btn = document.querySelector(`.nav-btn[data-page="${pageKey}"]`);
    if (btn) btn.click();
  }

  function updateClock() {
    const el = document.getElementById("sidai-clock");
    if (!el) return;
    const d = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    el.textContent = `Update ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())} · ${pad(d.getDate())}/${pad(d.getMonth() + 1)}/${d.getFullYear()}`;
  }

  async function triggerSyncBpjs() {
    try {
      const res = await apiJson("/api/sync/trigger", { method: "POST" });
      sidaiToast(res.message || "Sinkronisasi BPJS dijadwalkan.", res.queued ? "ok" : "warn");
    } catch (err) {
      sidaiToast(`Gagal sync BPJS: ${err.message}`, "err");
    }
  }

  async function triggerUptimeCheck() {
    sidaiToast("Menjalankan probe uptime ke semua target...", "info");
    try {
      await apiJson("/api/uptime/check-now", { method: "POST" });
      sidaiToast("Cek uptime selesai.", "ok");
      void refreshBeranda();
    } catch (err) {
      sidaiToast(`Gagal cek uptime: ${err.message}`, "err");
    }
  }

  // Smooth dual-line SVG area chart (Orvis signature style, zero deps)
  function renderAreaChart(containerId, labels, s1, s2, c1, c2, gradId) {
    const box = document.getElementById(containerId);
    if (!box) return;
    if (!labels.length) {
      box.innerHTML = `<div class="kuma-empty-state" style="padding:46px 12px;">Belum ada data 24 jam terakhir.</div>`;
      return;
    }
    const W = 560;
    const H = 175;
    const padL = 34;
    const padR = 10;
    const padT = 12;
    const padB = 24;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const maxV = Math.max(1, ...s1, ...s2);

    const toPts = (arr) =>
      arr.map((v, i) => {
        const x = padL + (arr.length === 1 ? plotW / 2 : (i / (arr.length - 1)) * plotW);
        const y = padT + plotH - (v / maxV) * plotH;
        return [x, y];
      });

    const smoothPath = (pts) => {
      if (pts.length === 1) return `M ${pts[0][0]},${pts[0][1]} L ${pts[0][0] + 1},${pts[0][1]}`;
      let d = `M ${pts[0][0].toFixed(1)},${pts[0][1].toFixed(1)}`;
      for (let i = 1; i < pts.length; i += 1) {
        const prev = pts[i - 1];
        const cur = pts[i];
        const cx = ((prev[0] + cur[0]) / 2).toFixed(1);
        d += ` C ${cx},${prev[1].toFixed(1)} ${cx},${cur[1].toFixed(1)} ${cur[0].toFixed(1)},${cur[1].toFixed(1)}`;
      }
      return d;
    };

    const p1 = toPts(s1);
    const p2 = toPts(s2);
    const line1 = smoothPath(p1);
    const line2 = smoothPath(p2);
    const area1 = `${line1} L ${p1[p1.length - 1][0].toFixed(1)},${padT + plotH} L ${p1[0][0].toFixed(1)},${padT + plotH} Z`;
    const area2 = `${line2} L ${p2[p2.length - 1][0].toFixed(1)},${padT + plotH} L ${p2[0][0].toFixed(1)},${padT + plotH} Z`;

    const isLight = document.documentElement.getAttribute("data-theme") === "light";
    const gridStroke = isLight ? "#e2e8f0" : "#1f2937";
    const labelFill = isLight ? "#475569" : "#8b95a7";
    const gridLines = [0, 0.25, 0.5, 0.75, 1]
      .map((f) => {
        const y = (padT + plotH - f * plotH).toFixed(1);
        const val = Math.round(maxV * f);
        return `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="${gridStroke}" stroke-width="1"/>
                <text x="${padL - 6}" y="${Number(y) + 3}" text-anchor="end" fill="${labelFill}" font-size="9" font-family="JetBrains Mono, monospace">${val}</text>`;
      })
      .join("");

    const step = Math.max(1, Math.floor(labels.length / 6));
    const xTicks = labels
      .map((lbl, i) => {
        if (i !== 0 && i !== labels.length - 1 && i % step !== 0) return "";
        const x = padL + (labels.length === 1 ? plotW / 2 : (i / (labels.length - 1)) * plotW);
        return `<text x="${x.toFixed(1)}" y="${H - 6}" text-anchor="middle" fill="#64748b" font-size="9" font-family="JetBrains Mono, monospace">${esc(lbl)}</text>`;
      })
      .join("");

    box.innerHTML = `
      <svg viewBox="0 0 ${W} ${H}" class="orv-area-svg" preserveAspectRatio="none">
        <defs>
          <linearGradient id="${gradId}a" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="${c1}" stop-opacity="0.34"/>
            <stop offset="100%" stop-color="${c1}" stop-opacity="0.02"/>
          </linearGradient>
          <linearGradient id="${gradId}b" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="${c2}" stop-opacity="0.32"/>
            <stop offset="100%" stop-color="${c2}" stop-opacity="0.02"/>
          </linearGradient>
        </defs>
        ${gridLines}
        <path d="${area2}" fill="url(#${gradId}b)"/>
        <path d="${area1}" fill="url(#${gradId}a)"/>
        <path d="${line2}" fill="none" stroke="${c2}" stroke-width="2"/>
        <path d="${line1}" fill="none" stroke="${c1}" stroke-width="2"/>
        ${xTicks}
      </svg>
    `;
  }

  function renderServices(targets, statusData) {
    const grid = document.getElementById("sidai-services-grid");
    if (!grid) return;
    const cards = (targets || []).map((t) => {
      const cls = !t.enabled ? "is-off" : t.status === "UP" ? "is-ok" : t.status === "DOWN" ? "is-err" : "is-warn";
      const label = !t.enabled ? "Off" : t.status === "UP" ? "Up" : t.status === "DOWN" ? "Down" : "Wait";
      const lat = typeof t.last_latency_ms === "number" ? `${t.last_latency_ms.toFixed(0)}ms` : "—";
      const checked = t.last_checked_at ? t.last_checked_at.replace("T", " ").slice(11, 16) : "—";
      return `
        <button type="button" class="sidai-svc-card ${cls}" data-sidai-go="uptime">
          <div class="sidai-svc-top">
            <span class="sidai-svc-dot ${cls}">● ${label}</span>
            <span class="sidai-svc-kind mono">${esc(String(t.kind || "").toUpperCase())}</span>
          </div>
          <strong class="sidai-svc-name">${esc(t.name)}</strong>
          <div class="sidai-svc-bottom">
            <span class="mono">cek ${esc(checked)}</span>
            <span class="mono sidai-svc-lat">${esc(lat)}</span>
          </div>
        </button>
      `;
    });

    if (!cards.length) {
      const fallback = [
        ["BPJS Antrean", statusData.worker_running ? "is-ok" : "is-warn", statusData.worker_running ? "Up" : "Idle", "monitor"],
        ["Satu Sehat", statusData.satusehat_running ? "is-ok" : "is-off", statusData.satusehat_running ? "Up" : "Off", "satusehat"],
        ["Orthanc & DICOM", statusData.orthanc_running ? "is-ok" : "is-off", statusData.orthanc_running ? "Up" : "Off", "orthanc"],
        ["Laporan WA", statusData.wa_running ? "is-ok" : "is-off", statusData.wa_running ? "Up" : "Off", "wareport"],
      ];
      grid.innerHTML = fallback
        .map(
          ([name, cls, lbl, page]) => `
            <button type="button" class="sidai-svc-card ${cls}" data-sidai-go="${page}">
              <div class="sidai-svc-top"><span class="sidai-svc-dot ${cls}">● ${lbl}</span></div>
              <strong class="sidai-svc-name">${esc(name)}</strong>
              <div class="sidai-svc-bottom"><span>status worker</span><span class="mono">live</span></div>
            </button>
          `
        )
        .join("");
      return;
    }
    grid.innerHTML = cards.join("");
  }

  function updateSidebarDots(statusData, upSum, ov) {
    const setDot = (key, cls) => {
      const dot = document.querySelector(`[data-nav-dot="${key}"]`);
      if (dot) dot.className = `sidai-nav-dot ${cls}`;
    };
    setDot("beranda", upSum.down > 0 ? "is-err" : "is-ok");
    setDot("monitor", statusData.worker_running ? "is-ok" : "is-warn");
    setDot("satusehat", statusData.satusehat_running ? "is-ok" : "is-off");
    setDot("orthanc", statusData.orthanc_running ? "is-ok" : "is-off");
    setDot("wareport", statusData.wa_running ? "is-ok" : "is-off");
    setDot("uptime", upSum.down > 0 ? "is-err" : upSum.up > 0 ? "is-ok" : "is-off");
    setDot("analytics", ov.active_anomalies > 0 ? "is-warn" : "is-ok");
  }

  function clearPageTriggers() {
    while (activePageTriggers.length) {
      const st = activePageTriggers.pop();
      try {
        if (st && typeof st.kill === "function") st.kill();
      } catch (_err) {}
    }
  }

  function animateActivePage(pageKey) {
    if (!window.gsap) return;
    if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const section = document.getElementById(`page-${pageKey}`);
    if (!section) return;

    clearPageTriggers();
    const gsap = window.gsap;
    const targets = Array.from(
      section.querySelectorAll(
        ".orv-hero-grid > *, .orv-kpi-card, .orv-panel, .orv-anom-card, .card, .metric-card, .kuma-hero, .kuma-kpi, .kuma-sidebar-card, .kuma-detail-card, .kuma-incidents-card, .la-hero, .la-card, .la-insight-card, .cfg-card"
      )
    ).filter((el) => !el.classList.contains("is-hidden") && el.offsetParent !== null);

    if (!targets.length) return;
    const immediate = targets.slice(0, 8);
    const belowFold = targets.slice(8);

    gsap.fromTo(
      immediate,
      { y: 12, opacity: 0 },
      { y: 0, opacity: 1, duration: 0.3, stagger: 0.032, ease: "power2.out", clearProps: "transform,opacity" }
    );

    if (window.ScrollTrigger && belowFold.length) {
      gsap.registerPlugin(window.ScrollTrigger);
      const scroller = document.getElementById("main-content");
      belowFold.forEach((el) => {
        const tween = gsap.fromTo(
          el,
          { y: 16, opacity: 0 },
          {
            y: 0,
            opacity: 1,
            duration: 0.34,
            ease: "power2.out",
            clearProps: "transform,opacity",
            scrollTrigger: {
              trigger: el,
              scroller: scroller || undefined,
              start: "top 92%",
              once: true,
            },
          }
        );
        if (tween.scrollTrigger) activePageTriggers.push(tween.scrollTrigger);
      });
      setTimeout(() => {
        try {
          window.ScrollTrigger.refresh();
        } catch (_err) {}
      }, 60);
    }
  }

  function animateBerandaEntrance() {
    animateActivePage("beranda");
  }

  async function refreshBeranda() {
    updateClock();
    if (berandaInFlight) return;
    berandaInFlight = true;
    try {
      const [statusData, upData, ov, tr, anom] = await Promise.all([
        apiJson("/api/status"),
        apiJson("/api/uptime/status"),
        apiJson("/api/analytics/overview?range=24h"),
        apiJson("/api/analytics/trends?range=24h&service=all"),
        apiJson("/api/analytics/anomalies?range=7d&limit=3"),
      ]);
      const upSum = upData.summary || {};
      const down = Number(upSum.down || 0);
      const up = Number(upSum.up || 0);
      const totalSvc = Number(upSum.total || 0);
      const retry = Number(ov.stuck_entities || 0);
      const openAnom = Number(ov.active_anomalies || 0);
      const totalEvt = Number(ov.total_events || 0);
      const okPct = totalEvt > 0 ? (100 - Number(ov.error_rate_pct || 0)).toFixed(1) : "100.0";

      // Conditional Top Critical Strip
      const critStrip = document.getElementById("sidai-crit-strip");
      if (critStrip) {
        if (down > 0) {
          critStrip.hidden = false;
          const downNames = (upData.targets || [])
            .filter((t) => t.enabled && t.status === "DOWN")
            .map((t) => `${t.name} (${t.last_error || "DOWN"})`)
            .join(" · ");
          setTxt("sidai-crit-title", `${down} layanan KRITIS membutuhkan perhatian segera`);
          setTxt("sidai-crit-sub", downNames);
        } else {
          critStrip.hidden = true;
        }
      }

      // Beacon Status Hero
      const banner = document.getElementById("sidai-alert-banner");
      const badge = document.getElementById("sidai-alert-badge");
      const title = document.getElementById("sidai-alert-title");
      if (banner && badge && title) {
        banner.classList.remove("is-ok", "is-warn", "is-err");
        if (down > 0) {
          banner.classList.add("is-err");
          badge.textContent = "CRITICAL";
          title.textContent = "Tindakan segera diperlukan pada layanan yang tidak merespons.";
        } else if (retry > 0 || openAnom > 0) {
          banner.classList.add("is-warn");
          badge.textContent = "WARNING";
          title.textContent = "Terdeteksi antrean retry atau anomali yang perlu ditinjau tim IT.";
        } else {
          banner.classList.add("is-ok");
          badge.textContent = "ALL HEALTHY";
          title.textContent = "Seluruh layanan & integrasi RS Siti Fatimah berjalan normal.";
        }
      }

      setTxt("sidai-alert-down", `● ${down} layanan down`);
      setTxt("sidai-alert-retry", `● ${retry} antrean retry`);
      setTxt("sidai-alert-anom", `● ${openAnom} anomali`);

      const sla = totalSvc > 0 ? (((totalSvc - down) / totalSvc) * 100).toFixed(2).replace(".", ",") : okPct.replace(".", ",");
      setTxt("sidai-sla-val", `${sla}%`);
      const slaNum = Number.parseFloat(sla.replace(",", "."));
      const slaSub = document.getElementById("sidai-sla-sub");
      if (slaSub) {
        slaSub.textContent = slaNum >= 99.5 ? "▲ di atas target" : "▼ di bawah target";
        slaSub.className = `orv-sla-trend ${slaNum >= 99.5 ? "is-ok" : "is-warn"}`;
      }

      setTxt("sidai-kpi-up", up);
      setTxt("sidai-kpi-up-sub", `dari ${totalSvc} layanan monitor`);
      setTxt("sidai-kpi-down", down);
      const downShort = (upData.targets || []).filter((t) => t.enabled && t.status === "DOWN").map((t) => t.name).slice(0, 2).join(", ");
      setTxt("sidai-kpi-down-sub", down > 0 ? downShort || "perlu perhatian" : "semua sehat");
      setTxt("sidai-kpi-retry", retry);
      setTxt("sidai-kpi-events", totalEvt.toLocaleString("id-ID"));
      setTxt("sidai-kpi-events-sub", `${okPct.replace(".", ",")}% sukses`);

      // Render Dual Smooth Area Charts
      const series = (tr.series || []).slice(-24);
      const labels = series.map((p) => String(p.bucket || "").slice(11, 16) || "--:--");
      const okArr = series.map((p) => Number(p.ok || 0));
      const badArr = series.map((p) => Number(p.warn || 0) + Number(p.error || 0));
      const totalArr = series.map((p, i) => okArr[i] + badArr[i]);
      renderAreaChart("sidai-area-volume", labels, okArr, totalArr, "#29b6f6", "#a78bfa", "orvG1");
      renderAreaChart("sidai-area-errors", labels, okArr, badArr, "#22c55e", "#f59e0b", "orvG2");

      // Anomalies
      const anomList = anom.anomalies || [];
      setTxt("sidai-anom-head", `✦ Anomali terdeteksi (${anomList.filter((a) => a.status === "open").length})`);
      const anomBody = document.getElementById("sidai-anom-body");
      if (anomBody) {
        if (!anomList.length) {
          anomBody.innerHTML = `<div class="kuma-empty-state">Tidak ada lonjakan anomali aktif.</div>`;
        } else {
          anomBody.innerHTML = anomList
            .map(
              (a) => `
                <div class="sidai-anom-item">
                  <span class="kuma-tag">${esc(String(a.service || "").toUpperCase())}</span>
                  <p>${esc(a.summary)}</p>
                </div>
              `
            )
            .join("");
        }
      }

      renderServices(upData.targets || [], statusData);
      updateSidebarDots(statusData, upSum, ov);
    } catch (_err) {
      // keep silent; header pills show connection state
    } finally {
      berandaInFlight = false;
    }
  }

  // Instant 0ms Command Palette (Ctrl+K)
  function renderCmdk() {
    const list = document.getElementById("sidai-cmdk-list");
    if (!list) return;
    if (!cmdFiltered.length) {
      list.innerHTML = `<div class="kuma-empty-state">Tidak ditemukan.</div>`;
      return;
    }
    list.innerHTML = cmdFiltered
      .map(
        (it, idx) => `
          <button type="button" class="sidai-cmdk-item ${idx === cmdIndex ? "is-active" : ""}" data-cmdk-idx="${idx}">
            <span>${esc(it.label)}</span>
            <span class="sidai-cmdk-grp">${esc(it.group)}</span>
          </button>
        `
      )
      .join("");
  }

  function openCmdk() {
    const backdrop = document.getElementById("sidai-cmdk");
    const input = document.getElementById("sidai-cmdk-input");
    if (!backdrop || !input) return;
    backdrop.hidden = false;
    input.value = "";
    cmdFiltered = CMD_ITEMS.slice();
    cmdIndex = 0;
    renderCmdk();
    input.focus();
  }

  function closeCmdk() {
    const backdrop = document.getElementById("sidai-cmdk");
    if (backdrop) backdrop.hidden = true;
  }

  let handlingPopState = false;

  function pagePath(key) {
    return !key || key === "beranda" ? "/" : `/${key}`;
  }

  function currentPageFromUrl() {
    const slug = (window.location.pathname || "/").replaceAll("/", "").trim().toLowerCase();
    return slug && document.querySelector(`.nav-btn[data-page="${slug}"]`) ? slug : "beranda";
  }

  function bindGlobal() {
    document.querySelectorAll(".nav-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const key = btn.getAttribute("data-page");
        if (key) {
          const targetUrl = pagePath(key);
          if (!handlingPopState && window.location.pathname !== targetUrl) {
            window.history.pushState({ page: key }, "", targetUrl);
          }
          requestAnimationFrame(() => animateActivePage(key));
        }
      });
    });

    window.addEventListener("popstate", () => {
      const targetPage = currentPageFromUrl();
      const targetBtn = document.querySelector(`.nav-btn[data-page="${targetPage}"]`);
      if (!targetBtn) return;
      handlingPopState = true;
      try {
        targetBtn.click();
      } finally {
        handlingPopState = false;
      }
    });

    document.getElementById("sidai-qa-sync")?.addEventListener("click", () => void triggerSyncBpjs());
    document.getElementById("sidai-qa-uptime")?.addEventListener("click", () => void triggerUptimeCheck());
    document.getElementById("sidai-qa-backup")?.addEventListener("click", () => goPage("dbsync"));
    document.getElementById("sidai-qa-wa")?.addEventListener("click", () => goPage("wareport"));

    document.getElementById("page-beranda")?.addEventListener("click", (ev) => {
      const target = ev.target.closest("[data-sidai-go]");
      if (target) goPage(target.getAttribute("data-sidai-go"));
    });

    document.getElementById("sidai-cmdk-btn")?.addEventListener("click", openCmdk);
    document.getElementById("sidai-theme-btn")?.addEventListener("click", toggleTheme);
    document.getElementById("sidai-cmdk")?.addEventListener("click", (ev) => {
      if (ev.target.id === "sidai-cmdk") closeCmdk();
      const row = ev.target.closest("[data-cmdk-idx]");
      if (row) {
        const it = cmdFiltered[Number(row.getAttribute("data-cmdk-idx"))];
        closeCmdk();
        if (it) it.action();
      }
    });
    document.getElementById("sidai-cmdk-input")?.addEventListener("input", (ev) => {
      const q = String(ev.target.value || "").trim().toLowerCase();
      cmdFiltered = CMD_ITEMS.filter(
        (it) => it.label.toLowerCase().includes(q) || it.group.toLowerCase().includes(q)
      );
      cmdIndex = 0;
      renderCmdk();
    });
    document.addEventListener("keydown", (ev) => {
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "k") {
        ev.preventDefault();
        const backdrop = document.getElementById("sidai-cmdk");
        if (backdrop && backdrop.hidden) openCmdk();
        else closeCmdk();
        return;
      }
      const backdrop = document.getElementById("sidai-cmdk");
      if (!backdrop || backdrop.hidden) return;
      if (ev.key === "Escape") {
        closeCmdk();
      } else if (ev.key === "ArrowDown") {
        ev.preventDefault();
        cmdIndex = (cmdIndex + 1) % Math.max(1, cmdFiltered.length);
        renderCmdk();
      } else if (ev.key === "ArrowUp") {
        ev.preventDefault();
        cmdIndex = (cmdIndex - 1 + Math.max(1, cmdFiltered.length)) % Math.max(1, cmdFiltered.length);
        renderCmdk();
      } else if (ev.key === "Enter") {
        ev.preventDefault();
        const it = cmdFiltered[cmdIndex];
        closeCmdk();
        if (it) it.action();
      }
    });
  }

  window.initBerandaPage = async function initBerandaPage() {
    await refreshBeranda();
    animateBerandaEntrance();
  };

  document.addEventListener("DOMContentLoaded", () => {
    bindGlobal();
    const initialPage = currentPageFromUrl();
    if (initialPage !== "beranda") {
      const initialBtn = document.querySelector(`.nav-btn[data-page="${initialPage}"]`);
      if (initialBtn) {
        handlingPopState = true;
        try {
          initialBtn.click();
        } finally {
          handlingPopState = false;
        }
      }
    } else {
      void refreshBeranda();
      animateBerandaEntrance();
    }
    if (!berandaTimer) {
      berandaTimer = setInterval(() => {
        updateClock();
        if (document.getElementById("page-beranda")?.classList.contains("active")) {
          void refreshBeranda();
        }
      }, 30000);
    }
  });
})();
