(() => {
  "use strict";

  const state = {
    logs: [],
    lastLogSeq: 0,
    paused: false,
    isSyncing: false,
    isSatuSehatSyncing: false,
    activePage: "monitor",
    activeSsTab: "summary",
    activeTab: "checkin",
    queues: { checkin: [], cancel: [], onsite: [] },
    selectedRow: null,
    inspectedNoRawat: "",
    manualPlan: null,
    bpjsTasks: [],
    ssVisits: [],
    ssTraces: [],
    ssTracesLoadedOnce: false,
    mwlLoadedOnce: false,
    orthancItems: [],
    orthancLoadedOnce: false,
  };

  const esc = (v) =>
    String(v ?? "").replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    }[ch]));

  const todayIso = () => {
    const d = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  };

  const fmtCountdown = (sec) => {
    if (!sec || sec <= 0) return "00:00";
    const s = Number(sec);
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const r = s % 60;
    const p = (n) => String(n).padStart(2, "0");
    return h > 0 ? `${p(h)}:${p(m)}:${p(r)}` : `${p(m)}:${p(r)}`;
  };

  const normLevel = (lvl) => {
    const k = String(lvl || "info").toLowerCase();
    if (k === "warning" || k === "warn") return "WARN";
    if (k === "success") return "SUCCESS";
    if (k === "error") return "ERROR";
    return "INFO";
  };

  async function api(url, opts = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json" },
      ...opts,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || `HTTP ${res.status}`);
    }
    return data;
  }

  // Navigation & Responsive Drawer
  const sidebarEl = document.getElementById("sidebar");
  const sidebarBackdrop = document.getElementById("sidebar-backdrop");
  const menuToggleBtn = document.getElementById("menu-toggle-btn");

  function setDrawerOpen(open) {
    if (!sidebarEl || !sidebarBackdrop || !menuToggleBtn) return;
    sidebarEl.classList.toggle("is-open", open);
    sidebarBackdrop.classList.toggle("hidden", !open);
    menuToggleBtn.setAttribute("aria-expanded", String(open));
  }

  if (menuToggleBtn && sidebarBackdrop) {
    menuToggleBtn.addEventListener("click", () => {
      setDrawerOpen(!sidebarEl.classList.contains("is-open"));
    });
    sidebarBackdrop.addEventListener("click", () => setDrawerOpen(false));
  }

  function refreshScrollTriggers() {
    if (typeof window.ScrollTrigger !== "undefined") {
      requestAnimationFrame(() => window.ScrollTrigger.refresh());
    }
  }

  function bindTabButtons(selector, onSelect) {
    document.querySelectorAll(selector).forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(selector).forEach((b) => {
          b.classList.remove("active");
          if (b.hasAttribute("aria-selected")) b.setAttribute("aria-selected", "false");
          if (b.hasAttribute("aria-current")) b.removeAttribute("aria-current");
        });
        btn.classList.add("active");
        if (btn.getAttribute("role") === "tab") btn.setAttribute("aria-selected", "true");
        if (btn.classList.contains("nav-btn")) btn.setAttribute("aria-current", "page");
        onSelect(btn);
      });
    });
  }

  bindTabButtons(".nav-btn", (btn) => {
    document.querySelectorAll(".page").forEach((p) => p.classList.remove("active"));
    const key = btn.dataset.page;
    state.activePage = key;
    document.getElementById(`page-${key}`).classList.add("active");
    const labelSpan = btn.querySelector(".sidai-nav-label") || btn.querySelector("span:last-child");
    document.getElementById("page-title").textContent = (labelSpan ? labelSpan.textContent : btn.textContent).trim();
    setDrawerOpen(false);
    const scroller = document.getElementById("main-content");
    if (scroller) scroller.scrollTop = 0;
    if (key === "monitor") renderLogs();
    if (key === "data" && !state.queuesLoadedOnce) {
      void loadQueues();
    }
    if (key === "aplicares" && !state.aplicaresLoadedOnce) {
      void loadAplicaresRooms();
    }
    if (key === "satusehat") {
      if (!state.satusehatLoadedOnce) void loadSatuSehatSummary();
      if (state.activeSsTab === "logs") renderSatuSehatLogs();
    }
    if (key === "mwl" && !state.mwlLoadedOnce) {
      void loadMwlStatus();
    }
    if (key === "orthanc") {
      if (!state.orthancLoadedOnce) void loadOrthancCrosscheck();
      renderOrthancLogs();
    }
    if (key === "dbsync" && typeof window.initDbSyncPage === "function") {
      void window.initDbSyncPage();
    }
    if (key === "wareport" && typeof window.initWaReportPage === "function") {
      void window.initWaReportPage();
    }
    if (key === "uptime" && typeof window.initUptimePage === "function") {
      void window.initUptimePage();
    }
    if (key === "beranda" && typeof window.initBerandaPage === "function") {
      void window.initBerandaPage();
    }
    if (key === "analytics" && typeof window.initAnalyticsPage === "function") {
      void window.initAnalyticsPage();
    }
    if (key === "diagnostics") {
      void loadPublicConfig();
    }
    refreshScrollTriggers();
  });

  // Monitor controls
  const monTgl1 = document.getElementById("mon-tgl1");
  const monTgl2 = document.getElementById("mon-tgl2");
  const dataTgl1 = document.getElementById("data-tgl1");
  const dataTgl2 = document.getElementById("data-tgl2");
  const ssTgl1 = document.getElementById("ss-tgl1");
  const ssTgl2 = document.getElementById("ss-tgl2");
  const orTgl1 = document.getElementById("or-tgl1");
  const orTgl2 = document.getElementById("or-tgl2");
  const t0 = todayIso();
  monTgl1.value = t0;
  monTgl2.value = t0;
  dataTgl1.value = t0;
  dataTgl2.value = t0;
  if (ssTgl1) ssTgl1.value = t0;
  if (ssTgl2) ssTgl2.value = t0;
  if (orTgl1) orTgl1.value = t0;
  if (orTgl2) orTgl2.value = t0;

  async function pushDateRange() {
    if (!monTgl1.value || !monTgl2.value) return;
    await api("/api/sync/date-range", {
      method: "POST",
      body: JSON.stringify({ tanggal1: monTgl1.value, tanggal2: monTgl2.value }),
    }).catch(() => {});
  }

  monTgl1.addEventListener("change", pushDateRange);
  monTgl2.addEventListener("change", pushDateRange);
  document.getElementById("mon-today-btn").addEventListener("click", () => {
    const d = todayIso();
    monTgl1.value = d;
    monTgl2.value = d;
    void pushDateRange();
  });

  document.getElementById("mon-run-btn").addEventListener("click", async () => {
    await api("/api/sync/trigger", { method: "POST" }).catch((e) => alert(e.message));
  });

  document.getElementById("mon-pause-btn").addEventListener("click", async () => {
    await api("/api/sync/pause", {
      method: "POST",
      body: JSON.stringify({ paused: !state.paused }),
    }).catch((e) => alert(e.message));
  });

  // Logs & filters
  const categorySelect = document.getElementById("log-category-filter");
  const levelSelect = document.getElementById("log-level-filter");
  const errorsOnlyBtn = document.getElementById("log-errors-only-btn");
  const logSearch = document.getElementById("log-search-input");
  const logViewer = document.getElementById("log-viewer");
  const logCountLabel = document.getElementById("log-count-label");
  const autoScrollChk = document.getElementById("log-autoscroll");

  function formatLogLine(entry) {
    const ts = String(entry.timestamp || "").replace("T", " ");
    return `[${ts}] [${normLevel(entry.level)}] ${entry.message}`;
  }

  function matchesCategory(entry) {
    const mode = categorySelect ? categorySelect.value : "bpjs";
    const cat = String(entry.category || "").toLowerCase();
    if (mode === "ALL") return true;
    if (mode === "bpjs") return cat !== "satusehat" && cat !== "mwl" && cat !== "orthanc";
    if (mode === "mjkn") return cat !== "satusehat" && cat !== "aplicares" && cat !== "mwl" && cat !== "orthanc";
    return cat === mode;
  }

  function matchesLog(entry) {
    if (!matchesCategory(entry)) return false;
    const target = levelSelect.value;
    if (target !== "ALL" && normLevel(entry.level) !== target) return false;
    const q = logSearch.value.trim().toLowerCase();
    if (q && !formatLogLine(entry).toLowerCase().includes(q)) return false;
    return true;
  }

  function appendLogDom(container, entries) {
    const frag = document.createDocumentFragment();
    for (const entry of entries) {
      const div = document.createElement("div");
      const lvl = normLevel(entry.level).toLowerCase();
      div.className = `log-line ${lvl}`;
      div.textContent = formatLogLine(entry);
      frag.appendChild(div);
    }
    container.replaceChildren(frag);
  }

  function renderLogs() {
    if (state.activePage === "monitor") {
      const categoryLogs = state.logs.filter(matchesCategory);
      const filtered = categoryLogs.filter((entry) => {
        const target = levelSelect.value;
        if (target !== "ALL" && normLevel(entry.level) !== target) return false;
        const q = logSearch.value.trim().toLowerCase();
        if (q && !formatLogLine(entry).toLowerCase().includes(q)) return false;
        return true;
      });
      appendLogDom(logViewer, filtered);
      logCountLabel.textContent =
        filtered.length === categoryLogs.length
          ? `${categoryLogs.length} log`
          : `${filtered.length} dari ${categoryLogs.length} log`;
      if (autoScrollChk.checked) {
        logViewer.scrollTop = logViewer.scrollHeight;
      }
    }
    renderSatuSehatLogs();
    renderOrthancLogs();
  }

  if (categorySelect) {
    categorySelect.addEventListener("change", renderLogs);
  }
  levelSelect.addEventListener("change", () => {
    errorsOnlyBtn.classList.toggle("active", levelSelect.value === "ERROR");
    renderLogs();
  });
  errorsOnlyBtn.addEventListener("click", () => {
    levelSelect.value = levelSelect.value === "ERROR" ? "ALL" : "ERROR";
    errorsOnlyBtn.classList.toggle("active", levelSelect.value === "ERROR");
    renderLogs();
  });
  logSearch.addEventListener("input", renderLogs);

  document.querySelectorAll(".metric-card").forEach((card) => {
    card.addEventListener("click", () => {
      levelSelect.value = card.dataset.level || "ALL";
      errorsOnlyBtn.classList.toggle("active", levelSelect.value === "ERROR");
      renderLogs();
    });
  });

  document.getElementById("log-clear-btn").addEventListener("click", async () => {
    await api("/api/logs", { method: "DELETE" });
    state.logs = [];
    renderLogs();
  });

  document.getElementById("log-export-btn").addEventListener("click", () => {
    const lines = state.logs.filter(matchesLog).map(formatLogLine).join("\n");
    const blob = new Blob([lines ? lines + "\n" : ""], { type: "text/plain;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `mobilejkn-log-${todayIso()}.txt`;
    a.click();
    URL.revokeObjectURL(a.href);
  });

  function applySnapshot(snap) {
    if (!snap) return;
    const prevSsSyncing = state.isSatuSehatSyncing;
    state.paused = Boolean(snap.paused);
    state.isSyncing = Boolean(snap.is_syncing);
    state.isSatuSehatSyncing = Boolean(snap.is_satusehat_syncing);

    const ssFastBtn = document.getElementById("ss-fast-btn");
    const ssFullBtn = document.getElementById("ss-sync-btn");
    if (ssFastBtn) ssFastBtn.disabled = state.isSatuSehatSyncing;
    if (ssFullBtn) ssFullBtn.disabled = state.isSatuSehatSyncing;

    const ssWorkerPill = document.getElementById("ss-worker-pill");
    if (ssWorkerPill) {
      if (state.isSatuSehatSyncing) {
        ssWorkerPill.textContent = "Sedang Mengirim...";
        ssWorkerPill.className = "pill pill-warn mono";
      } else if (snap.satusehat_active) {
        ssWorkerPill.textContent = `Batch: ${fmtCountdown(snap.satusehat_countdown_seconds)}`;
        ssWorkerPill.className = "pill pill-ok mono";
      } else {
        ssWorkerPill.textContent = "Batch: Nonaktif";
        ssWorkerPill.className = "pill pill-neutral mono";
      }
    }
    if (prevSsSyncing && !state.isSatuSehatSyncing && state.satusehatLoadedOnce) {
      void loadSatuSehatSummary();
      if (state.ssVisitsLoadedOnce) void loadSatuSehatVisits();
      if (state.ssTracesLoadedOnce) void loadSatuSehatTraces();
    }

    const envPill = document.getElementById("pill-env");
    envPill.textContent = snap.environment || "DEV";
    envPill.className = `pill ${snap.environment === "PROD" ? "pill-ok" : "pill-warn"}`;

    const dbPill = document.getElementById("pill-db");
    if (snap.db_connected === true) {
      dbPill.textContent = "DB: Terhubung";
      dbPill.className = "pill pill-ok";
    } else if (snap.db_connected === false) {
      dbPill.textContent = "DB: Terputus";
      dbPill.className = "pill pill-err";
    } else {
      dbPill.textContent = "DB: Belum Dicek";
      dbPill.className = "pill pill-neutral";
    }
    dbPill.title = snap.db_message || "";

    document.getElementById("pill-worker").textContent = `Worker: ${snap.status}`;
    document.getElementById("pill-countdown").textContent =
      `Siklus Berikutnya: ${fmtCountdown(snap.countdown_seconds)}`;

    document.getElementById("mon-run-btn").disabled = state.isSyncing;
    document.getElementById("mon-pause-btn").textContent = state.paused ? "Resume" : "Pause";

    if (snap.tanggal1 && document.activeElement !== monTgl1) monTgl1.value = snap.tanggal1;
    if (snap.tanggal2 && document.activeElement !== monTgl2) monTgl2.value = snap.tanggal2;

    const sum = snap.last_summary;
    const banner = document.getElementById("cycle-banner");
    const failedCard = document.getElementById("card-failed");
    if (sum) {
      document.getElementById("metric-processed").textContent = sum.total_processed;
      document.getElementById("metric-succeeded").textContent = sum.succeeded;
      document.getElementById("metric-failed").textContent = sum.failed;
      document.getElementById("metric-cancelled").textContent = sum.cancelled;
      failedCard.classList.toggle("has-error", sum.failed > 0);
      const ts = (snap.last_cycle_at || "").split("T")[1] || "";
      if (sum.failed > 0) {
        banner.className = "card banner error";
        banner.textContent = `Siklus terakhir ${ts} — Ditemukan ${sum.failed} kendala (${sum.succeeded} sukses, ${sum.total_processed} diperiksa). Klik kartu 'Gagal' untuk filter error.`;
      } else if (sum.total_processed === 0) {
        banner.className = "card banner ok";
        banner.textContent = `Siklus terakhir ${ts} — Tidak ada antrean baru yang perlu dikirim.`;
      } else {
        banner.className = "card banner ok";
        banner.textContent = `Siklus terakhir ${ts} — Semua proses lancar (${sum.total_processed} diperiksa, ${sum.succeeded} sukses, ${sum.cancelled} batal).`;
      }
    }
  }

  function startSSE() {
    const es = new EventSource("/api/events");
    const handlePayload = (ev) => {
      try {
        const payload = JSON.parse(ev.data);
        if (payload.snapshot) applySnapshot(payload.snapshot);
        if (Array.isArray(payload.logs) && payload.logs.length > 0) {
          for (const item of payload.logs) {
            if (item.seq > state.lastLogSeq) {
              state.logs.push(item);
              state.lastLogSeq = item.seq;
            }
          }
          if (state.logs.length > 2000) {
            const ssOnly = state.logs.filter((e) => String(e.category || "").toLowerCase() === "satusehat").slice(-2000);
            const otherOnly = state.logs.filter((e) => String(e.category || "").toLowerCase() !== "satusehat").slice(-2000);
            state.logs = [...otherOnly, ...ssOnly].sort((a, b) => a.seq - b.seq);
          }
          renderLogs();
        }
      } catch (_err) {}
    };
    es.addEventListener("snapshot", handlePayload);
    es.addEventListener("update", handlePayload);
  }

  // Data Antrean
  const COLUMNS = {
    checkin: [
      ["nobooking", "No. Booking"], ["no_rawat", "No. Rawat"], ["no_rkm_medis", "No. RM"],
      ["nm_pasien", "Nama Pasien"], ["tanggalperiksa", "Tgl Periksa"], ["nm_poli", "Poliklinik"],
      ["nm_dokter", "Dokter"], ["status", "Status"], ["stts", "Status RS"],
      ["jejak_layanan", "Jejak Layanan"], ["kroscek_status", "Kroscek"], ["validasi", "Validasi"],
      ["task_1", "T1"], ["task_2", "T2"], ["task_3", "T3"], ["task_4", "T4"],
      ["task_5", "T5"], ["task_6", "T6"], ["task_7", "T7"], ["task_99", "T99"],
      ["sync_note", "Catatan Sync"],
    ],
    cancel: [
      ["nobooking", "No. Booking"], ["no_rawat_batal", "No. Rawat Batal"], ["nomorreferensi", "No. Referensi"],
      ["tanggalbatal", "Tgl Batal"], ["keterangan", "Keterangan"], ["statuskirim", "Status Kirim"],
    ],
    onsite: [
      ["no_reg", "No. Reg"], ["no_rawat", "No. Rawat"], ["tgl_registrasi", "Tgl Reg"],
      ["jam_reg", "Jam Reg"], ["no_rkm_medis", "No. RM"], ["nm_pasien", "Nama Pasien"],
      ["nm_poli", "Poliklinik"], ["nm_dokter", "Dokter"], ["stts_daftar", "Status Daftar"],
      ["kd_pj", "Cara Bayar"], ["stts", "Status RS"], ["jejak_layanan", "Jejak Layanan"],
      ["kroscek_status", "Kroscek"],
      ["task_1", "T1"], ["task_2", "T2"], ["task_3", "T3"], ["task_4", "T4"],
      ["task_5", "T5"], ["task_6", "T6"], ["task_7", "T7"], ["task_99", "T99"],
      ["sync_note", "Catatan Sync"],
    ],
  };

  function badgeClassFor(key, val) {
    const v = String(val || "").trim();
    if (key === "task_99") return v === "Sudah" ? "badge badge-err" : "badge badge-muted";
    if (key.startsWith("task_")) return v === "Sudah" ? "badge badge-ok" : "badge badge-muted";
    if (key === "stts" || key === "statuskirim") {
      if (v === "Sudah") return "badge badge-ok";
      if (v === "Belum") return "badge badge-warn";
      if (v === "Batal") return "badge badge-err";
    }
    if (key === "status") {
      if (v === "Checkin") return "badge badge-info";
      if (v === "Batal") return "badge badge-err";
    }
    if (key === "kroscek_status") {
      if (v === "Terlayani (Lengkap)") return "badge badge-ok";
      if (v === "Terlayani (Farmasi Belum)") return "badge badge-info";
      if (v === "Terlayani (Task Macet)" || v === "Batal RS (Belum T99)") return "badge badge-err";
      if (v === "Belum Dilayani (Potensi Batal)" || v.includes("Tanpa Jejak")) return "badge badge-warn";
      return "badge badge-muted";
    }
    return "";
  }

  function filterQueueRows(rows, tab) {
    const q = document.getElementById("data-search-input").value.trim().toLowerCase();
    const poli = document.getElementById("data-poli-filter").value;
    const dokter = document.getElementById("data-dokter-filter").value;
    const st = document.getElementById("data-status-filter").value;
    return rows.filter((r) => {
      if (q) {
        const hay = Object.values(r).filter((v) => v != null).join(" ").toLowerCase();
        if (!hay.includes(q)) return false;
      }
      if (tab !== "cancel") {
        if (poli && String(r.nm_poli || "").trim() !== poli) return false;
        if (dokter && String(r.nm_dokter || "").trim() !== dokter) return false;
      }
      if (st === "ALL") return true;
      if (tab === "cancel") {
        return st === "BATAL" ? String(r.statuskirim || "").trim() === "Belum" : true;
      }
      if (st === "INCOMPLETE") return ["1","2","3","4","5"].some((t) => r[`task_${t}`] !== "Sudah") && r.task_99 !== "Sudah";
      if (st === "POLI_DONE") return r.task_5 === "Sudah";
      if (st === "FARMASI") return r.task_6 === "Sudah" || r.task_7 === "Sudah";
      if (st === "BATAL") return r.task_99 === "Sudah" || String(r.status || "").trim() === "Batal";
      return r.kroscek_status === st;
    });
  }

  function fillSelect(sel, items, allLabel) {
    const prev = sel.value;
    sel.innerHTML = `<option value="">${esc(allLabel)}</option>` + items.map((v) => `<option value="${esc(v)}">${esc(v)}</option>`).join("");
    if (items.includes(prev)) sel.value = prev;
  }

  function populateDropdowns() {
    const all = [...state.queues.checkin, ...state.queues.onsite];
    const polis = [...new Set(all.map((r) => String(r.nm_poli || "").trim()).filter(Boolean))].sort((a, b) => a.localeCompare(b));
    fillSelect(document.getElementById("data-poli-filter"), polis, "Semua Poli");
    refreshDokterOptions();
  }

  function refreshDokterOptions() {
    const poli = document.getElementById("data-poli-filter").value;
    const all = [...state.queues.checkin, ...state.queues.onsite];
    const doks = [
      ...new Set(
        all
          .filter((r) => !poli || String(r.nm_poli || "").trim() === poli)
          .map((r) => String(r.nm_dokter || "").trim())
          .filter(Boolean)
      ),
    ].sort((a, b) => a.localeCompare(b));
    fillSelect(document.getElementById("data-dokter-filter"), doks, "Semua Dokter");
  }

  function renderQueueTable() {
    if (!COLUMNS[state.activeTab]) {
      state.activeTab = "checkin";
    }
    const cols = COLUMNS[state.activeTab];
    const thead = document.getElementById("queue-thead");
    const tbody = document.getElementById("queue-tbody");

    const fCheckin = filterQueueRows(state.queues.checkin, "checkin");
    const fCancel = filterQueueRows(state.queues.cancel, "cancel");
    const fOnsite = filterQueueRows(state.queues.onsite, "onsite");

    const setTabLabel = (id, name, vis, tot) => {
      document.getElementById(id).textContent =
        tot === 0 ? `${name} (0)` : vis !== tot ? `${name} (${vis}/${tot})` : `${name} (${tot})`;
    };
    setTabLabel("tab-btn-checkin", "Mobile JKN Check-in", fCheckin.length, state.queues.checkin.length);
    setTabLabel("tab-btn-cancel", "Antrean Batal", fCancel.length, state.queues.cancel.length);
    setTabLabel("tab-btn-onsite", "Onsite / Non-JKN", fOnsite.length, state.queues.onsite.length);

    thead.innerHTML = `<tr>${cols.map(([, label]) => `<th>${esc(label)}</th>`).join("")}</tr>`;
    const activeRows = state.activeTab === "checkin" ? fCheckin : state.activeTab === "cancel" ? fCancel : fOnsite;

    const frag = document.createDocumentFragment();
    for (const row of activeRows) {
      const tr = document.createElement("tr");
      const nr = String(row.no_rawat || row.no_rawat_batal || "").trim();
      if (state.selectedRow && (state.selectedRow.no_rawat || state.selectedRow.no_rawat_batal) === nr && nr) {
        tr.classList.add("selected");
      }
      for (const [key] of cols) {
        const td = document.createElement("td");
        const val = row[key] ?? "";
        const cls = badgeClassFor(key, val);
        if (cls) {
          const span = document.createElement("span");
          span.className = cls;
          span.textContent = String(val);
          td.appendChild(span);
        } else {
          td.textContent = String(val);
        }
        tr.appendChild(td);
      }
      tr.addEventListener("click", () => {
        tbody.querySelectorAll("tr").forEach((el) => el.classList.remove("selected"));
        tr.classList.add("selected");
        state.selectedRow = row;
      });
      tr.addEventListener("dblclick", () => {
        state.selectedRow = row;
        void inspectSelectedRow();
      });
      frag.appendChild(tr);
    }
    tbody.replaceChildren(frag);
  }

  async function loadQueues() {
    const btn = document.getElementById("data-load-btn");
    const status = document.getElementById("data-status-label");
    btn.disabled = true;
    status.className = "hint";
    status.textContent = "Memuat data dari database...";
    try {
      const data = await api(
        `/api/queues?tanggal1=${encodeURIComponent(dataTgl1.value)}&tanggal2=${encodeURIComponent(dataTgl2.value)}`
      );
      state.queues = { checkin: data.checkin, cancel: data.cancel, onsite: data.onsite };
      state.queuesLoadedOnce = true;
      populateDropdowns();
      renderQueueTable();
      refreshScrollTriggers();
      status.className = "hint ok";
      status.textContent = `Data dimuat: ${data.counts.checkin} Check-in, ${data.counts.cancel} Batal, ${data.counts.onsite} Onsite`;
    } catch (err) {
      status.className = "hint error";
      status.textContent = `Gagal memuat data: ${err.message}`;
    } finally {
      btn.disabled = false;
    }
  }

  async function inspectSelectedRow() {
    const status = document.getElementById("data-status-label");
    const row = state.selectedRow;
    const nr = String(row?.no_rawat || row?.no_rawat_batal || "").trim();
    if (!nr) {
      status.className = "hint error";
      status.textContent = "Pilih baris pasien yang memiliki No. Rawat terlebih dahulu.";
      return;
    }
    await inspectNoRawat(nr);
  }

  async function inspectNoRawat(noRawat) {
    const status = document.getElementById("data-status-label");
    status.className = "hint";
    status.textContent = `Mendeteksi layanan untuk ${noRawat}...`;
    try {
      const rep = await api(`/api/timeline?no_rawat=${encodeURIComponent(noRawat)}`);
      state.inspectedNoRawat = rep.no_rawat;
      const services = rep.detected_services.length ? rep.detected_services.join(" • ") : "Belum ada aktivitas klinis";
      const sent = Object.keys(rep.sent_tasks).map((t) => `T${t}`).join(", ") || "-";
      const recs = ["4", "5", "6", "7"].map((t) => {
        const v = rep.recommended_times[t];
        return `T${t}=${v ? v.slice(11, 19) : "-"}`;
      }).join(" | ");
      document.getElementById("inspector-summary").innerHTML =
        `<b>No. Rawat:</b> ${esc(rep.no_rawat)} &nbsp;|&nbsp; <b>Layanan:</b> ${esc(services)} &nbsp;|&nbsp; <b>Task Terkirim:</b> ${esc(sent)}<br><b>Kandidat Task:</b> ${esc(recs)}`;

      const tbody = document.getElementById("timeline-tbody");
      tbody.innerHTML = rep.events.map((ev) =>
        `<tr><td>${esc(ev.waktu)}</td><td>${esc(ev.layanan)}</td><td>${esc(ev.sumber)}</td><td>${esc(ev.detail)}</td><td>${esc(ev.task_hint)}</td></tr>`
      ).join("");

      const notes = [...rep.warnings];
      if (rep.sync_note) notes.push(`Kendala Sync Terakhir: ${rep.sync_note}`);
      const warnEl = document.getElementById("inspector-warnings");
      if (notes.length) {
        warnEl.textContent = "Catatan: " + notes.join(" | ");
        warnEl.className = (rep.sync_note || notes.some((n) => n.includes("Anomali"))) ? "hint error" : "hint";
      } else {
        warnEl.textContent = "Catatan: Kronologi layanan normal, tidak ada anomali.";
        warnEl.className = "hint ok";
      }
      document.getElementById("inspector-card").classList.remove("hidden");
      refreshScrollTriggers();
      document.getElementById("inspector-card").scrollIntoView({ behavior: "smooth", block: "nearest" });
      status.className = "hint ok";
      status.textContent = `Deteksi layanan selesai untuk ${rep.no_rawat} (${rep.events.length} jejak waktu).`;
    } catch (err) {
      status.className = "hint error";
      status.textContent = `Gagal deteksi layanan: ${err.message}`;
    }
  }

  document.getElementById("data-today-btn").addEventListener("click", () => {
    const d = todayIso();
    dataTgl1.value = d;
    dataTgl2.value = d;
  });
  document.getElementById("data-load-btn").addEventListener("click", loadQueues);
  document.getElementById("data-inspect-btn").addEventListener("click", inspectSelectedRow);
  document.getElementById("btn-close-inspector").addEventListener("click", () => {
    document.getElementById("inspector-card").classList.add("hidden");
    refreshScrollTriggers();
  });
  document.getElementById("data-search-input").addEventListener("input", renderQueueTable);
  document.getElementById("data-poli-filter").addEventListener("change", () => {
    refreshDokterOptions();
    renderQueueTable();
  });
  document.getElementById("data-dokter-filter").addEventListener("change", renderQueueTable);
  document.getElementById("data-status-filter").addEventListener("change", renderQueueTable);
  document.getElementById("data-reset-filter-btn").addEventListener("click", () => {
    document.getElementById("data-search-input").value = "";
    document.getElementById("data-poli-filter").value = "";
    refreshDokterOptions();
    document.getElementById("data-status-filter").value = "ALL";
    renderQueueTable();
  });
  bindTabButtons("#page-data .tab-btn", (btn) => {
    if (!btn.dataset.tab || !COLUMNS[btn.dataset.tab]) return;
    state.activeTab = btn.dataset.tab;
    renderQueueTable();
    refreshScrollTriggers();
  });

  // Manual Task Modal
  const modal = document.getElementById("manual-modal");
  const closeModal = () => modal.classList.add("hidden");
  document.getElementById("manual-close-top").addEventListener("click", closeModal);
  document.getElementById("manual-close-btn").addEventListener("click", closeModal);

  const toInputDt = (isoStr) => (isoStr ? isoStr.slice(0, 19) : "");
  const fromInputDt = (val) => (val && val.length === 16 ? `${val}:00` : val);

  function renderManualTable() {
    const plan = state.manualPlan;
    if (!plan) return;
    const bpjsMap = {};
    for (const item of state.bpjsTasks) {
      const tid = String(item.taskid || "").trim();
      if (tid) bpjsMap[tid] = item.wakturs || item.waktu || "Sudah";
    }
    const tbody = document.getElementById("manual-tbody");
    tbody.innerHTML = "";
    const fallbackDt = new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 19);

    for (const step of plan.steps) {
      const locked = Boolean(step.sent_local) || Boolean(bpjsMap[step.task_id]);
      const tr = document.createElement("tr");
      const dtVal = toInputDt(step.sent_local || step.suggested_time || fallbackDt);
      const bpjsText = bpjsMap[step.task_id]
        ? `Sudah (${bpjsMap[step.task_id]})`
        : state.bpjsChecked ? "Belum" : "-";
      const tidEsc = esc(step.task_id);
      tr.innerHTML = `
        <td><input type="checkbox" data-tid="${tidEsc}" ${locked ? "disabled" : step.selected_default ? "checked" : ""}></td>
        <td><b>T${tidEsc}</b></td>
        <td>${esc(step.label)}</td>
        <td>${step.sent_local ? `Sudah (${esc(step.sent_local.slice(11, 19))})` : "Belum"}</td>
        <td>${esc(bpjsText)}</td>
        <td><input type="datetime-local" step="1" data-dt-tid="${tidEsc}" value="${esc(dtVal)}" ${locked || !step.selected_default ? "disabled" : ""}></td>
        <td data-res-tid="${tidEsc}">-</td>
      `;
      const chk = tr.querySelector(`input[data-tid="${step.task_id}"]`);
      const dtInput = tr.querySelector(`input[data-dt-tid="${step.task_id}"]`);
      chk.addEventListener("change", () => {
        dtInput.disabled = locked || !chk.checked;
      });
      tbody.appendChild(tr);
    }
    const localSent = new Set(plan.steps.filter((s) => s.sent_local).map((s) => s.task_id));
    const hasMissingLocal = state.bpjsTasks.some((t) => {
      const tid = String(t.taskid || "").trim();
      return tid && !localSent.has(tid);
    });
    document.getElementById("manual-sync-local-btn").disabled = !hasMissingLocal;
  }

  async function openManualModal(autoCheckBpjs) {
    if (!state.inspectedNoRawat) return;
    state.bpjsTasks = [];
    state.bpjsChecked = false;
    document.getElementById("manual-title").textContent = `Kirim Manual & Cek BPJS — ${state.inspectedNoRawat}`;
    document.getElementById("manual-action-status").textContent = "Memuat kandidat Task ID...";
    document.getElementById("manual-action-status").className = "hint";
    document.getElementById("manual-bpjs-status").textContent = "Belum cek ke server BPJS.";
    modal.classList.remove("hidden");
    try {
      const plan = await api(`/api/manual/plan?no_rawat=${encodeURIComponent(state.inspectedNoRawat)}`);
      state.manualPlan = plan;
      const jenis = plan.is_checkin ? "Mobile JKN Check-in" : "Onsite / Non-JKN";
      const addNote = plan.needs_add_antrean ? " | Perlu /antrean/add Non-JKN" : "";
      document.getElementById("manual-info").innerHTML =
        `<b>No. Rawat:</b> ${esc(plan.no_rawat)} &nbsp;|&nbsp; <b>Kode Booking:</b> ${esc(plan.kodebooking)} &nbsp;|&nbsp; <b>Pasien:</b> ${esc(plan.nm_pasien)} &nbsp;|&nbsp; <b>Status RS:</b> ${esc(plan.stts)} (${esc(jenis + addNote)})`;
      const warn = document.getElementById("manual-warnings");
      if (plan.warnings.length) {
        warn.textContent = "Peringatan: " + plan.warnings.join(" | ");
        warn.className = "hint error";
      } else {
        warn.textContent = "Kronologi siap diperiksa atau dikirim.";
        warn.className = "hint ok";
      }
      renderManualTable();
      document.getElementById("manual-action-status").textContent = "Siap. Periksa waktu lalu kirim atau cek ke server BPJS.";
      document.getElementById("manual-action-status").className = "hint ok";
      if (autoCheckBpjs) await runBpjsCheck(false);
    } catch (err) {
      document.getElementById("manual-action-status").textContent = `Gagal memuat plan: ${err.message}`;
      document.getElementById("manual-action-status").className = "hint error";
    }
  }

  async function runBpjsCheck(syncToLocal) {
    if (!state.manualPlan) return;
    const bpjsStatus = document.getElementById("manual-bpjs-status");
    const actStatus = document.getElementById("manual-action-status");
    bpjsStatus.textContent = syncToLocal ? "Menyinkronkan task BPJS ke lokal..." : "Mengecek task di server BPJS...";
    try {
      const res = await api("/api/manual/bpjs-tasks", {
        method: "POST",
        body: JSON.stringify({
          no_rawat: state.manualPlan.no_rawat,
          kodebooking: state.manualPlan.kodebooking,
          sync_to_local: syncToLocal,
        }),
      });
      if (!res.ok) {
        bpjsStatus.textContent = `BPJS (${res.code}): ${res.message}`;
        actStatus.textContent = `Cek task BPJS ditolak (${res.code}): ${res.message}`;
        actStatus.className = "hint error";
        return;
      }
      state.bpjsTasks = res.tasks || [];
      state.bpjsChecked = true;
      const tids = state.bpjsTasks.map((t) => `T${t.taskid}`).join(", ") || "kosong";
      if (res.inserted > 0) {
        bpjsStatus.textContent = `BPJS: ${tids} (${res.inserted} task disinkronkan ke lokal)`;
        await openManualModal(false);
        await inspectNoRawat(state.manualPlan.no_rawat);
        if (state.queuesLoadedOnce) await loadQueues();
        return;
      }
      bpjsStatus.textContent = `Server BPJS mencatat: ${tids}`;
      actStatus.textContent = `Cek BPJS selesai (${state.bpjsTasks.length} task ditemukan).`;
      actStatus.className = "hint ok";
      renderManualTable();
    } catch (err) {
      bpjsStatus.textContent = "Gagal cek server BPJS";
      actStatus.textContent = `Error: ${err.message}`;
      actStatus.className = "hint error";
    }
  }

  document.getElementById("btn-open-check-bpjs").addEventListener("click", () => openManualModal(true));
  document.getElementById("btn-open-manual-send").addEventListener("click", () => openManualModal(false));
  document.getElementById("manual-check-bpjs-btn").addEventListener("click", () => runBpjsCheck(false));
  document.getElementById("manual-sync-local-btn").addEventListener("click", () => runBpjsCheck(true));

  document.getElementById("manual-normalize-btn").addEventListener("click", () => {
    if (!state.manualPlan) return;
    let prevMs = null;
    for (const step of state.manualPlan.steps) {
      const tid = step.task_id;
      if (step.sent_local) {
        prevMs = Date.parse(step.sent_local);
        continue;
      }
      const chk = document.querySelector(`input[data-tid="${tid}"]`);
      const dtInput = document.querySelector(`input[data-dt-tid="${tid}"]`);
      const raw = chk && chk.checked ? fromInputDt(dtInput.value) : step.suggested_time;
      if (!raw) continue;
      let curMs = Date.parse(raw);
      if (Number.isNaN(curMs)) continue;
      if (prevMs !== null && curMs <= prevMs) {
        curMs = prevMs + 60000;
        const d = new Date(curMs - new Date().getTimezoneOffset() * 60000);
        if (dtInput) dtInput.value = d.toISOString().slice(0, 19);
      }
      prevMs = curMs;
    }
    const act = document.getElementById("manual-action-status");
    act.textContent = "Urutan waktu Task ID dirapikan secara berurutan (+1 menit).";
    act.className = "hint ok";
  });

  document.getElementById("manual-send-btn").addEventListener("click", async () => {
    if (!state.manualPlan) return;
    const tasks = [];
    for (const step of state.manualPlan.steps) {
      const chk = document.querySelector(`input[data-tid="${step.task_id}"]`);
      const dtInput = document.querySelector(`input[data-dt-tid="${step.task_id}"]`);
      if (chk && chk.checked && dtInput && dtInput.value) {
        tasks.push({ task_id: step.task_id, waktu: fromInputDt(dtInput.value) });
      }
    }
    const act = document.getElementById("manual-action-status");
    if (!tasks.length) {
      act.textContent = "Pilih minimal satu Task ID untuk dikirim.";
      act.className = "hint error";
      return;
    }
    act.textContent = "Mengirim Task ID terpilih ke BPJS...";
    act.className = "hint";
    try {
      const res = await api("/api/manual/send", {
        method: "POST",
        body: JSON.stringify({ no_rawat: state.manualPlan.no_rawat, tasks }),
      });
      for (const item of res.results || []) {
        const cell = document.querySelector(`td[data-res-tid="${item.task_id}"]`);
        if (cell) {
          cell.textContent = item.ok ? `Sukses (${item.code})` : `Gagal (${item.code}): ${item.message}`;
        }
      }
      act.textContent = res.ok ? "Pengiriman manual selesai sukses." : "Sebagian langkah gagal, cek kolom Hasil Kirim.";
      act.className = res.ok ? "hint ok" : "hint error";
      await inspectNoRawat(state.manualPlan.no_rawat);
      if (state.queuesLoadedOnce) await loadQueues();
    } catch (err) {
      act.textContent = `Gagal kirim: ${err.message}`;
      act.className = "hint error";
    }
  });

  // Diagnostics & Config (Editable non-secret service settings + read-only secrets)
  function setCfgDirty(dirty) {
    const bar = document.getElementById("cfg-save-bar");
    const lbl = document.getElementById("cfg-dirty-label");
    if (!bar || !lbl) return;
    bar.classList.toggle("is-dirty", Boolean(dirty));
    lbl.textContent = dirty
      ? "Ada perubahan belum disimpan — klik 'Simpan Semua Pengaturan' untuk menerapkan langsung."
      : "Semua pengaturan tersinkron. Secret kunci hanya bisa diubah via config.json / .env.";
  }

  function renderSecretPills(containerId, items) {
    const box = document.getElementById(containerId);
    if (!box) return;
    box.innerHTML = items
      .map(
        ([label, present]) =>
          `<span class="cfg-secret-pill ${present ? "is-ok" : "is-empty"}">${present ? "🔒" : "⚠️"} ${esc(label)}: ${present ? "Tersedia" : "Kosong"}</span>`
      )
      .join("");
  }

  function populateConfigForm(cfg) {
    const setVal = (id, val) => {
      const node = document.getElementById(id);
      if (node) node.value = val ?? "";
    };
    const setChk = (id, val) => {
      const node = document.getElementById(id);
      if (node) node.checked = Boolean(val);
    };

    if (cfg.database) {
      setVal("cfg-db-hostport", `${cfg.database.host}:${cfg.database.port}`);
      setVal("cfg-db-nameuser", `${cfg.database.database} (${cfg.database.user})`);
      setVal("cfg-db-timeout", cfg.database.connect_timeout);
      renderSecretPills("cfg-db-secrets", [["Password DB", cfg.database.has_password]]);
    }

    if (cfg.bpjs) {
      const envPill = document.getElementById("cfg-bpjs-env-pill");
      if (envPill) envPill.textContent = cfg.bpjs.environment || "DEV";
      setVal("cfg-bpjs-url", cfg.bpjs.base_url);
      setVal("cfg-bpjs-timeout", cfg.bpjs.timeout_seconds);
      setChk("cfg-bpjs-ssl", cfg.bpjs.verify_ssl);
      renderSecretPills("cfg-bpjs-secrets", [
        ["Cons ID", cfg.bpjs.has_cons_id],
        ["Secret Key", cfg.bpjs.has_secret_key],
        ["User Key", cfg.bpjs.has_user_key],
      ]);
    }

    if (cfg.aplicares) {
      setChk("cfg-ap-enabled", cfg.aplicares.enabled);
      setVal("cfg-ap-url", cfg.aplicares.base_url);
      setVal("cfg-ap-ppk", cfg.aplicares.kode_ppk);
      setVal("cfg-ap-interval", cfg.aplicares.sync_interval_minutes);
      setVal("cfg-ap-mode", cfg.aplicares.availability_mode);
      setVal("cfg-ap-timeout", cfg.aplicares.timeout_seconds);
      setChk("cfg-ap-local", cfg.aplicares.update_local_table);
      setChk("cfg-ap-ssl", cfg.aplicares.verify_ssl);
      renderSecretPills("cfg-ap-secrets", [
        ["Cons ID", cfg.aplicares.has_cons_id],
        ["Secret Key", cfg.aplicares.has_secret_key],
        ["User Key", cfg.aplicares.has_user_key],
      ]);
    }

    if (cfg.satusehat) {
      setChk("cfg-ss-enabled", cfg.satusehat.enabled);
      setVal("cfg-ss-auth", cfg.satusehat.auth_url);
      setVal("cfg-ss-fhir", cfg.satusehat.fhir_url);
      setVal("cfg-ss-fast", cfg.satusehat.fast_interval_minutes);
      setVal("cfg-ss-batch", cfg.satusehat.batch_interval_minutes);
      setVal("cfg-ss-workers", cfg.satusehat.max_workers);
      setVal("cfg-ss-rps", cfg.satusehat.max_requests_per_second);
      setVal("cfg-ss-timeout", cfg.satusehat.timeout_seconds);
      setChk("cfg-ss-startup", cfg.satusehat.run_on_startup);
      setChk("cfg-ss-med", cfg.satusehat.sync_medication_master);
      setChk("cfg-ss-paid", cfg.satusehat.require_paid_for_encounter);
      setChk("cfg-ss-ssl", cfg.satusehat.verify_ssl);
      renderSecretPills("cfg-ss-secrets", [
        ["Organization ID", cfg.satusehat.has_organization_id],
        ["Client ID", cfg.satusehat.has_client_id],
        ["Client Secret", cfg.satusehat.has_client_secret],
      ]);
    }

    if (cfg.orthanc) {
      setChk("cfg-or-enabled", cfg.orthanc.enabled);
      setVal("cfg-or-url", cfg.orthanc.url);
      setVal("cfg-or-port", cfg.orthanc.port);
      setVal("cfg-or-modality", cfg.orthanc.modality);
      setVal("cfg-or-timeout", cfg.orthanc.timeout_seconds);
      setChk("cfg-or-acsn", cfg.orthanc.auto_update_accession);
      setChk("cfg-or-ssl", cfg.orthanc.verify_ssl);
      renderSecretPills("cfg-orthanc-list", [
        ["Username", cfg.orthanc.has_username],
        ["Password", cfg.orthanc.has_password],
      ]);
    }

    if (cfg.mwl) {
      setChk("cfg-mwl-enabled", cfg.mwl.enabled);
      setVal("cfg-mwl-dir", cfg.mwl.worklist_dir);
      setVal("cfg-mwl-aetpath", cfg.mwl.modality_aet_path);
      setVal("cfg-mwl-aet", cfg.mwl.default_aet);
      setVal("cfg-mwl-interval", cfg.mwl.interval_minutes);
      setVal("cfg-mwl-lookback", cfg.mwl.lookback_days);
    }

    if (cfg.db_sync) {
      setChk("cfg-dbs-enabled", cfg.db_sync.enabled);
      setVal("cfg-dbs-hosts", cfg.db_sync.allowed_db_hosts);
      setVal("cfg-dbs-timeout", cfg.db_sync.backup_timeout_seconds);
      setChk("cfg-dbs-write", cfg.db_sync.allow_write);
      setChk("cfg-dbs-safe", cfg.db_sync.safe_mode);
      renderSecretPills("cfg-dbsync-list", [
        ["Status", cfg.db_sync.enabled],
        ["Izin Tulis", cfg.db_sync.allow_write],
      ]);
    }

    if (cfg.evolution) {
      setChk("cfg-evo-enabled", cfg.evolution.enabled);
      setVal("cfg-evo-url", cfg.evolution.base_url);
      setVal("cfg-evo-instance", cfg.evolution.instance_name);
      setVal("cfg-evo-timeout", cfg.evolution.timeout_seconds);
      setChk("cfg-evo-ssl", cfg.evolution.verify_ssl);
      renderSecretPills("cfg-evo-secrets", [["API Key", cfg.evolution.has_api_key]]);
    }

    const tgCfg = cfg.telegram || cfg.wa_alert;
    if (tgCfg) {
      setChk("cfg-tg-enabled", tgCfg.enabled ?? tgCfg.telegram_enabled);
      setVal("cfg-tg-chat", tgCfg.chat_id ?? tgCfg.telegram_chat_id);
      setVal("cfg-tg-thread", tgCfg.thread_id ?? tgCfg.telegram_thread_id);
      setVal("cfg-tg-timeout", tgCfg.timeout_seconds);
      setVal("cfg-tg-allowed-users", tgCfg.allowed_user_ids ?? "");
      setChk("cfg-tg-bot-enabled", Boolean(tgCfg.bot_enabled));
      renderSecretPills("cfg-tg-secrets", [["Bot Token", tgCfg.has_bot_token]]);
    }

    if (cfg.uptime) {
      setChk("cfg-uptime-enabled", cfg.uptime.enabled);
      setVal("cfg-uptime-interval", cfg.uptime.default_interval_seconds);
      setVal("cfg-uptime-timeout", cfg.uptime.default_timeout_seconds);
      setVal("cfg-uptime-threshold", cfg.uptime.default_failure_threshold);
      setVal("cfg-uptime-retention", cfg.uptime.retention_days);
    }

    if (cfg.sync) {
      setVal("cfg-sync-interval", cfg.sync.interval_minutes);
      setVal("cfg-sync-sec", cfg.sync.trigger_second);
      setVal("cfg-sync-reset", cfg.sync.daily_reset_time);
    }
    if (cfg.ui) {
      setVal("cfg-ui-logs", cfg.ui.max_log_lines);
    }
    setCfgDirty(false);
  }

  async function loadPublicConfig() {
    try {
      const cfg = await api("/api/config");
      populateConfigForm(cfg);
    } catch (_err) {}
  }

  async function saveAllServiceConfigs() {
    const val = (id) => String(document.getElementById(id)?.value ?? "").trim();
    const num = (id, fallback = 1) => {
      const parsed = Number.parseInt(val(id), 10);
      return Number.isNaN(parsed) ? fallback : parsed;
    };
    const chk = (id) => Boolean(document.getElementById(id)?.checked);

    const payload = {
      database: { connect_timeout: num("cfg-db-timeout", 10) },
      bpjs: {
        timeout_seconds: num("cfg-bpjs-timeout", 15),
        verify_ssl: chk("cfg-bpjs-ssl"),
      },
      aplicares: {
        enabled: chk("cfg-ap-enabled"),
        kode_ppk: val("cfg-ap-ppk"),
        sync_interval_minutes: num("cfg-ap-interval", 60),
        availability_mode: val("cfg-ap-mode") || "khanza_service",
        timeout_seconds: num("cfg-ap-timeout", 15),
        update_local_table: chk("cfg-ap-local"),
        verify_ssl: chk("cfg-ap-ssl"),
      },
      satusehat: {
        enabled: chk("cfg-ss-enabled"),
        fast_interval_minutes: num("cfg-ss-fast", 4),
        batch_interval_minutes: num("cfg-ss-batch", 240),
        max_workers: num("cfg-ss-workers", 2),
        max_requests_per_second: num("cfg-ss-rps", 4),
        timeout_seconds: num("cfg-ss-timeout", 15),
        run_on_startup: chk("cfg-ss-startup"),
        sync_medication_master: chk("cfg-ss-med"),
        require_paid_for_encounter: chk("cfg-ss-paid"),
        verify_ssl: chk("cfg-ss-ssl"),
      },
      orthanc: {
        enabled: chk("cfg-or-enabled"),
        modality: val("cfg-or-modality") || "DICOMROUTER",
        timeout_seconds: num("cfg-or-timeout", 15),
        auto_update_accession: chk("cfg-or-acsn"),
        verify_ssl: chk("cfg-or-ssl"),
      },
      mwl: {
        enabled: chk("cfg-mwl-enabled"),
        worklist_dir: val("cfg-mwl-dir"),
        modality_aet_path: val("cfg-mwl-aetpath"),
        default_aet: val("cfg-mwl-aet") || "ORTHANC",
        interval_minutes: num("cfg-mwl-interval", 2),
        lookback_days: num("cfg-mwl-lookback", 1),
      },
      db_sync: {
        backup_timeout_seconds: num("cfg-dbs-timeout", 3600),
      },
      evolution: {
        enabled: chk("cfg-evo-enabled"),
        instance_name: val("cfg-evo-instance"),
        timeout_seconds: num("cfg-evo-timeout", 20),
        verify_ssl: chk("cfg-evo-ssl"),
      },
      telegram: {
        enabled: chk("cfg-tg-enabled"),
        chat_id: val("cfg-tg-chat"),
        thread_id: val("cfg-tg-thread"),
        timeout_seconds: num("cfg-tg-timeout", 10),
        bot_enabled: chk("cfg-tg-bot-enabled"),
        allowed_user_ids: val("cfg-tg-allowed-users"),
      },
      uptime: {
        enabled: chk("cfg-uptime-enabled"),
        default_interval_seconds: num("cfg-uptime-interval", 60),
        default_timeout_seconds: num("cfg-uptime-timeout", 5),
        default_failure_threshold: num("cfg-uptime-threshold", 3),
        retention_days: num("cfg-uptime-retention", 30),
      },
      sync: {
        interval_minutes: num("cfg-sync-interval", 5),
        trigger_second: num("cfg-sync-sec", 1),
        daily_reset_time: val("cfg-sync-reset") || "01:01:01",
      },
      ui: {
        max_log_lines: num("cfg-ui-logs", 2000),
      },
    };

    const st = document.getElementById("diag-status-label");
    const dirtyLbl = document.getElementById("cfg-dirty-label");
    const saveBtn = document.getElementById("cfg-save-all-btn");
    if (saveBtn) saveBtn.disabled = true;
    if (dirtyLbl) dirtyLbl.textContent = "Menyimpan & menerapkan pengaturan...";
    try {
      const updated = await api("/api/config/services", {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      populateConfigForm(updated);
      st.textContent = "Pengaturan layanan disimpan & diterapkan langsung ke worker.";
      st.className = "hint ok";
    } catch (err) {
      const msg = `Gagal menyimpan konfigurasi: ${err.message}`;
      st.textContent = msg;
      st.className = "hint error";
      if (dirtyLbl) dirtyLbl.textContent = msg;
    } finally {
      if (saveBtn) saveBtn.disabled = false;
    }
  }

  document.querySelectorAll("#page-diagnostics [data-cfg-cat]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const cat = btn.dataset.cfgCat;
      document.querySelectorAll("#page-diagnostics [data-cfg-cat]").forEach((b) => {
        b.classList.toggle("active", b === btn);
      });
      document.querySelectorAll("#cfg-cards-grid .cfg-card").forEach((card) => {
        const show = cat === "all" || card.dataset.cfgGroup === cat;
        card.classList.toggle("is-hidden", !show);
      });
      refreshScrollTriggers();
    });
  });

  document.getElementById("cfg-cards-grid")?.addEventListener("input", () => setCfgDirty(true));
  document.getElementById("cfg-cards-grid")?.addEventListener("change", () => setCfgDirty(true));
  document.getElementById("cfg-save-all-btn")?.addEventListener("click", saveAllServiceConfigs);
  document.getElementById("diag-reload-btn")?.addEventListener("click", loadPublicConfig);

  document.getElementById("cfg-tg-chat-select")?.addEventListener("change", (ev) => {
    const opt = ev.target.options[ev.target.selectedIndex];
    if (!opt || !opt.value) return;
    document.getElementById("cfg-tg-chat").value = opt.dataset.chatId || "";
    document.getElementById("cfg-tg-thread").value = opt.dataset.threadId || "";
    setCfgDirty(true);
  });

  document.getElementById("diag-tg-detect-btn")?.addEventListener("click", async () => {
    const st = document.getElementById("diag-status-label");
    const sel = document.getElementById("cfg-tg-chat-select");
    st.textContent = "Mendeteksi chat Telegram terbaru...";
    st.className = "hint";
    try {
      const res = await api("/api/diagnostics/telegram-updates");
      const chats = res.chats || [];
      sel.innerHTML = `<option value="">-- Pilih Chat (${chats.length} terdeteksi) --</option>`;
      for (const ch of chats) {
        const opt = document.createElement("option");
        opt.value = `${ch.chat_id}:${ch.thread_id || ""}`;
        opt.dataset.chatId = ch.chat_id;
        opt.dataset.threadId = ch.thread_id || "";
        const thLabel = ch.thread_id ? ` [Topic ${ch.thread_id}]` : "";
        opt.textContent = `${ch.title} (${ch.chat_id}${thLabel})`;
        sel.appendChild(opt);
      }
      if (chats.length > 0 && !document.getElementById("cfg-tg-chat").value.trim()) {
        document.getElementById("cfg-tg-chat").value = chats[0].chat_id;
        document.getElementById("cfg-tg-thread").value = chats[0].thread_id || "";
        setCfgDirty(true);
      }
      st.textContent = chats.length
        ? `Ditemukan ${chats.length} chat Telegram. Pilih dari dropdown lalu Simpan.`
        : "Belum ada pesan masuk ke bot. Kirim 1 pesan ke bot/grup Anda lalu klik Deteksi lagi.";
      st.className = chats.length ? "hint ok" : "hint";
    } catch (err) {
      st.textContent = `Gagal deteksi Chat ID: ${err.message}`;
      st.className = "hint error";
    }
  });

  const diagModal = document.getElementById("diag-result-modal");
  function closeDiagModal() {
    diagModal?.classList.add("hidden");
  }
  document.getElementById("diag-modal-close-top")?.addEventListener("click", closeDiagModal);
  document.getElementById("diag-modal-close-btn")?.addEventListener("click", closeDiagModal);
  diagModal?.addEventListener("click", (ev) => {
    if (ev.target === diagModal) closeDiagModal();
  });

  async function runDiag(endpoint, label, opts = {}) {
    const st = document.getElementById("diag-status-label");
    const box = document.getElementById("diag-detail-box");
    const mTitle = document.getElementById("diag-modal-title");
    const mPill = document.getElementById("diag-modal-pill");
    const mMsg = document.getElementById("diag-modal-msg");
    const mDetail = document.getElementById("diag-modal-detail");

    st.textContent = `Menguji ${label}...`;
    st.className = "hint";
    box.classList.add("hidden");

    if (diagModal) {
      mTitle.textContent = `Uji ${label}`;
      mPill.textContent = "Sedang Proses...";
      mPill.className = "pill pill-warn";
      mMsg.textContent = `Menguji ${label}... Mohon tunggu.`;
      mDetail.classList.add("hidden");
      diagModal.classList.remove("hidden");
    }

    try {
      const res = await api(endpoint, opts);
      const ok = Boolean(res.ok);
      const msg = res.message || (ok ? "Koneksi berhasil." : "Uji gagal.");
      st.textContent = `[${ok ? "OK" : "Gagal"}] ${msg}`;
      st.className = ok ? "hint ok" : "hint error";
      if (res.detail) {
        box.textContent = res.detail;
        box.classList.remove("hidden");
      }
      if (diagModal) {
        mPill.textContent = ok ? "Sukses" : "Gagal";
        mPill.className = ok ? "pill pill-ok" : "pill pill-err";
        mMsg.textContent = msg;
        if (res.detail) {
          mDetail.textContent = res.detail;
          mDetail.classList.remove("hidden");
        }
      }
    } catch (err) {
      st.textContent = `Error: ${err.message}`;
      st.className = "hint error";
      if (diagModal) {
        mPill.textContent = "Gagal";
        mPill.className = "pill pill-err";
        mMsg.textContent = `Error: ${err.message}`;
      }
    }
  }

  for (const [btnId, endpoint, label, opts] of [
    ["diag-db-btn", "/api/diagnostics/db", "koneksi database", {}],
    ["diag-bpjs-btn", "/api/diagnostics/bpjs", "koneksi BPJS", {}],
    ["diag-aplicares-btn", "/api/diagnostics/aplicares", "koneksi Aplicares", {}],
    ["diag-satusehat-btn", "/api/diagnostics/satusehat", "koneksi Satu Sehat", {}],
    ["diag-orthanc-btn", "/api/diagnostics/orthanc", "koneksi Orthanc", {}],
    ["diag-evolution-btn", "/api/diagnostics/evolution", "koneksi Evolution WA", {}],
    ["diag-wa-alert-btn", "/api/wa-report/test-alert", "alert Telegram WA", { method: "POST" }],
    ["diag-mapping-btn", "/api/diagnostics/mapping", "mapping DB", {}],
  ]) {
    document.getElementById(btnId)?.addEventListener("click", () => runDiag(endpoint, label, opts));
  }

  // Server BPJS Panels (Dashboard, Pendaftaran, Jadwal HFIS)
  const dashMode = document.getElementById("dash-mode");
  const dashTgl = document.getElementById("dash-tgl");
  const dashBulan = document.getElementById("dash-bulan");
  const dashTahun = document.getElementById("dash-tahun");
  const pendMode = document.getElementById("pend-mode");
  const pendTgl = document.getElementById("pend-tgl");
  const jadTgl = document.getElementById("jad-tgl");
  const nowDt = new Date();
  dashTgl.value = t0;
  dashBulan.value = String(nowDt.getMonth() + 1);
  dashTahun.value = String(nowDt.getFullYear());
  pendTgl.value = t0;
  jadTgl.value = t0;

  bindTabButtons(".bpjs-tab-btn", (btn) => {
    document.querySelectorAll(".bpjs-panel").forEach((p) => p.classList.add("hidden"));
    document.getElementById(`bpjs-panel-${btn.dataset.bpjsTab}`).classList.remove("hidden");
    refreshScrollTriggers();
  });

  dashMode.addEventListener("change", () => {
    const isMonth = dashMode.value === "bulan";
    dashTgl.classList.toggle("hidden", isMonth);
    dashBulan.classList.toggle("hidden", !isMonth);
    dashTahun.classList.toggle("hidden", !isMonth);
  });
  pendMode.addEventListener("change", () => {
    pendTgl.disabled = pendMode.value === "aktif";
  });

  document.getElementById("dash-load-btn").addEventListener("click", async () => {
    const st = document.getElementById("dash-status");
    const tbody = document.getElementById("dash-tbody");
    st.textContent = "Memuat dashboard BPJS...";
    st.className = "hint";
    try {
      const waktu = document.getElementById("dash-waktu").value;
      const qs = dashMode.value === "bulan"
        ? `mode=bulan&bulan=${encodeURIComponent(dashBulan.value)}&tahun=${encodeURIComponent(dashTahun.value)}&waktu=${encodeURIComponent(waktu)}`
        : `mode=tanggal&tanggal=${encodeURIComponent(dashTgl.value)}&waktu=${encodeURIComponent(waktu)}`;
      const res = await api(`/api/bpjs/dashboard?${qs}`);
      const items = res.items || [];
      tbody.innerHTML = items.map((r) => {
        const avgs = [1, 2, 3, 4, 5, 6].map((i) => r[`avg_waktu_task${i}`] ?? 0).join(" / ");
        return `<tr>
          <td>${esc(r.tanggal || "-")}</td><td>${esc(r.kodepoli || "-")}</td><td>${esc(r.namapoli || "-")}</td>
          <td>${esc(r.jumlah_antrean ?? 0)}</td>
          <td>${esc(r.waktu_task1 ?? 0)}</td><td>${esc(r.waktu_task2 ?? 0)}</td><td>${esc(r.waktu_task3 ?? 0)}</td>
          <td>${esc(r.waktu_task4 ?? 0)}</td><td>${esc(r.waktu_task5 ?? 0)}</td><td>${esc(r.waktu_task6 ?? 0)}</td>
          <td>${esc(avgs)}</td>
        </tr>`;
      }).join("");
      st.textContent = res.ok ? `Dashboard dimuat (${items.length} poli).` : `BPJS (${res.code}): ${res.message}`;
      st.className = res.ok ? "hint ok" : "hint error";
      refreshScrollTriggers();
    } catch (err) {
      st.textContent = `Error: ${err.message}`;
      st.className = "hint error";
    }
  });

  let cachedPendItems = [];
  function renderPendTable() {
    const q = document.getElementById("pend-search").value.trim().toLowerCase();
    const rows = q
      ? cachedPendItems.filter((r) => Object.values(r).some((v) => v != null && String(v).toLowerCase().includes(q)))
      : cachedPendItems;
    const tbody = document.getElementById("pend-tbody");
    tbody.innerHTML = rows.map((r) => {
      const loc = String(r.local_status || "-");
      const cls = loc.startsWith("Belum") ? "badge badge-err" : loc.startsWith("Batal") ? "badge badge-warn" : "badge badge-ok";
      return `<tr>
        <td>${esc(r.kodebooking || "-")}</td><td>${esc(r.tanggal || "-")}</td><td>${esc(r.kodepoli || "-")}</td>
        <td>${esc(r.kodedokter ?? "-")}</td><td>${esc(r.noantrean || "-")}</td><td>${esc(r.norekammedis || "-")}</td>
        <td>${esc(r.sumberdata || "-")}</td><td>${esc(r.status || "-")}</td>
        <td><span class="${cls}">${esc(loc)}</span></td><td>${esc(r.local_no_rawat || "-")}</td>
      </tr>`;
    }).join("");
  }
  document.getElementById("pend-search").addEventListener("input", renderPendTable);

  document.getElementById("pend-load-btn").addEventListener("click", async () => {
    const st = document.getElementById("pend-status");
    st.textContent = "Memuat pendaftaran BPJS...";
    st.className = "hint";
    try {
      const qs = pendMode.value === "aktif"
        ? "mode=aktif"
        : `mode=tanggal&tanggal=${encodeURIComponent(pendTgl.value)}`;
      const res = await api(`/api/bpjs/pendaftaran?${qs}`);
      cachedPendItems = res.items || [];
      renderPendTable();
      const warn = res.warning ? ` (${res.warning})` : "";
      st.textContent = res.ok
        ? `Pendaftaran BPJS dimuat (${cachedPendItems.length} antrean)${warn}.`
        : `BPJS (${res.code}): ${res.message}`;
      st.className = res.ok ? "hint ok" : "hint error";
      refreshScrollTriggers();
    } catch (err) {
      st.textContent = `Error: ${err.message}`;
      st.className = "hint error";
    }
  });

  document.getElementById("jad-load-btn").addEventListener("click", async () => {
    const st = document.getElementById("jad-status");
    const poli = document.getElementById("jad-poli").value.trim().toUpperCase();
    if (!poli) {
      st.textContent = "Masukkan Kode Poli BPJS terlebih dahulu (mis. ANA).";
      st.className = "hint error";
      return;
    }
    st.textContent = `Mengecek jadwal HFIS ${poli}...`;
    st.className = "hint";
    try {
      const res = await api(`/api/bpjs/jadwal?kodepoli=${encodeURIComponent(poli)}&tanggal=${encodeURIComponent(jadTgl.value)}`);
      const items = res.items || [];
      document.getElementById("jad-tbody").innerHTML = items.map((r) => {
        const m = String(r.khanza_match || "-");
        const cls = m === "Cocok" ? "badge badge-ok" : m.startsWith("Jam") ? "badge badge-warn" : "badge badge-err";
        return `<tr>
          <td>${esc(r.kodedokter ?? "-")}</td><td>${esc(r.namadokter || "-")}</td>
          <td>${esc(r.namahari || r.hari || "-")}</td><td>${esc(r.jadwal || "-")}</td>
          <td>${esc(r.kapasitaspasien ?? "-")}</td><td>${r.libur ? "Ya" : "Tidak"}</td>
          <td><span class="${cls}">${esc(m)}</span></td>
        </tr>`;
      }).join("");
      document.getElementById("jad-khanza-tbody").innerHTML = (res.khanza_items || []).map((k) => `<tr>
        <td>${esc(k.hari_kerja || "-")}</td><td>${esc(k.nm_dokter || "-")}</td>
        <td>${esc(k.kd_dokter_bpjs || "-")}</td><td>${esc(k.nm_poli || "-")}</td>
        <td>${esc(k.jam_mulai || "-")}</td><td>${esc(k.jam_selesai || "-")}</td>
        <td>${esc(k.kuota ?? "-")}</td>
      </tr>`).join("");
      const warn = res.warning ? ` (${res.warning})` : "";
      st.textContent = res.ok
        ? `Jadwal HFIS ${poli} (${res.hari_kerja}): ${items.length} entri${warn}.`
        : `BPJS (${res.code}): ${res.message}`;
      st.className = res.ok ? "hint ok" : "hint error";
      refreshScrollTriggers();
      st.className = res.ok ? "hint ok" : "hint error";
    } catch (err) {
      st.textContent = `Error: ${err.message}`;
      st.className = "hint error";
    }
  });

  // Aplicares Bed Availability
  let cachedAplicaresItems = [];
  let cachedAplicaresOptions = [];
  let aplicaresModalMode = "create";

  function aplicaresBadgeClass(status) {
    if (status === "Cocok") return "badge badge-ok";
    if (status === "Perlu Sync") return "badge badge-warn";
    if (status === "Belum di BPJS" || status === "Hanya di BPJS") return "badge badge-err";
    return "badge badge-muted";
  }

  function fmtBpjsLastUpdate(raw) {
    const text = String(raw ?? "").trim();
    if (!text) return "-";
    if (/^\d{10,13}$/.test(text)) {
      const ms = text.length === 10 ? Number(text) * 1000 : Number(text);
      const d = new Date(ms);
      if (!Number.isNaN(d.getTime())) {
        const p = (n) => String(n).padStart(2, "0");
        return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
      }
    }
    return text;
  }

  function renderAplicaresTable() {
    const q = document.getElementById("ap-search").value.trim().toLowerCase();
    const stFilter = document.getElementById("ap-status-filter").value;
    const rows = cachedAplicaresItems.filter((r) => {
      if (stFilter !== "ALL" && r.match_status !== stFilter) return false;
      if (q) {
        const hay = [r.kodekelas, r.koderuang, r.namaruang, r.kelas, r.match_status]
          .filter(Boolean)
          .join(" ")
          .toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    const tbody = document.getElementById("ap-tbody");
    tbody.replaceChildren();
    const frag = document.createDocumentFragment();

    for (const r of rows) {
      const tr = document.createElement("tr");
      const capRs = r.kapasitas_rs ?? "-";
      const avRs = r.tersedia_rs ?? "-";
      const capBpjs = r.bpjs_kapasitas ?? "-";
      const avBpjs = r.bpjs_tersedia ?? "-";
      tr.innerHTML = `
        <td class="mono">${esc(r.kodekelas)}</td>
        <td class="mono">${esc(r.koderuang)}</td>
        <td>${esc(r.namaruang || "-")}</td>
        <td>${esc(r.kelas || "-")}</td>
        <td class="mono">${esc(capRs)}</td>
        <td class="mono">${esc(avRs)}</td>
        <td class="mono">${esc(capBpjs)}</td>
        <td class="mono">${esc(avBpjs)}</td>
        <td class="mono">${esc(fmtBpjsLastUpdate(r.bpjs_lastupdate))}</td>
        <td><span class="${aplicaresBadgeClass(r.match_status)}">${esc(r.match_status)}</span></td>
        <td></td>
      `;

      const actionCell = tr.lastElementChild;
      const group = document.createElement("div");
      group.className = "action-group";

      if (r.in_local) {
        const btnAction = document.createElement("button");
        btnAction.type = "button";
        btnAction.className = "btn btn-sm";
        btnAction.textContent = r.in_bpjs ? "Update" : "Create";
        btnAction.addEventListener("click", () => {
          openAplicaresRoomModal(r.in_bpjs ? "update" : "create", {
            kodekelas: r.kodekelas,
            koderuang: r.koderuang,
            namaruang: r.namaruang,
            kelas: r.kelas,
            kapasitas: r.kapasitas_rs ?? 0,
            tersedia: r.tersedia_rs ?? 0,
            save_local: true,
          });
        });
        group.appendChild(btnAction);
      }

      if (r.in_bpjs) {
        const btnDel = document.createElement("button");
        btnDel.type = "button";
        btnDel.className = "btn btn-sm btn-danger";
        btnDel.textContent = "Hapus";
        btnDel.addEventListener("click", async () => {
          const msg = r.in_local
            ? `Hapus ruangan ${r.kodekelas} (${r.namaruang || r.koderuang}) dari server BPJS Aplicares?`
            : `Hapus ruangan ${r.kodekelas} (${r.koderuang}) yang hanya ada di BPJS?`;
          if (!window.confirm(msg)) return;
          const banner = document.getElementById("ap-status-banner");
          banner.className = "card banner";
          banner.textContent = `Menghapus ${r.kodekelas}/${r.koderuang} di BPJS Aplicares...`;
          try {
            const res = await api("/api/aplicares/rooms/delete", {
              method: "POST",
              body: JSON.stringify({
                kodekelas: r.kodekelas,
                koderuang: r.koderuang,
                delete_local: false,
              }),
            });
            banner.className = res.ok ? "card banner ok" : "card banner error";
            banner.textContent = res.ok
              ? `Ruangan ${r.kodekelas}/${r.koderuang} berhasil dihapus dari BPJS (${res.message}).`
              : `Gagal hapus di BPJS (${res.code}): ${res.message}`;
            if (res.ok) await loadAplicaresRooms();
          } catch (err) {
            banner.className = "card banner error";
            banner.textContent = `Error hapus: ${err.message}`;
          }
        });
        group.appendChild(btnDel);
      }

      actionCell.appendChild(group);
      frag.appendChild(tr);
    }

    tbody.appendChild(frag);
    refreshScrollTriggers();
  }

  async function loadAplicaresRooms() {
    const btn = document.getElementById("ap-load-btn");
    const banner = document.getElementById("ap-status-banner");
    btn.disabled = true;
    banner.className = "card banner";
    banner.textContent = "Memuat data kamar Khanza & kroscek server BPJS Aplicares...";
    try {
      const res = await api("/api/aplicares/rooms");
      state.aplicaresLoadedOnce = true;
      cachedAplicaresItems = res.items || [];
      cachedAplicaresOptions = res.options || [];

      document.getElementById("ap-ppk-pill").textContent = `PPK: ${res.kode_ppk || "-"}`;
      const enPill = document.getElementById("ap-enabled-pill");
      enPill.textContent = res.enabled ? "Auto-Sync: Aktif" : "Auto-Sync: Nonaktif";
      enPill.className = `pill ${res.enabled ? "pill-ok" : "pill-neutral"}`;

      const counts = res.counts || {};
      document.getElementById("ap-metric-total").textContent = counts.total ?? 0;
      document.getElementById("ap-metric-cocok").textContent = counts.cocok ?? 0;
      document.getElementById("ap-metric-diff").textContent = counts.perlu_sync ?? 0;
      document.getElementById("ap-metric-unmatched").textContent =
        (counts.belum_di_bpjs ?? 0) + (counts.hanya_di_bpjs ?? 0);

      let totalTt = 0;
      let kosongTt = 0;
      for (const item of cachedAplicaresItems) {
        if (!item.in_local) continue;
        totalTt += Number(item.kapasitas_rs || 0);
        kosongTt += Number(item.tersedia_rs || 0);
      }
      const terisiTt = Math.max(0, totalTt - kosongTt);
      document.getElementById("ap-tt-total").textContent = totalTt;
      document.getElementById("ap-tt-kosong").textContent = kosongTt;
      document.getElementById("ap-tt-terisi").textContent = terisiTt;

      const optSel = document.getElementById("ap-form-option");
      optSel.innerHTML =
        `<option value="">-- Pilih dari kamar aktif Khanza --</option>` +
        cachedAplicaresOptions
          .map((o, idx) =>
            `<option value="${idx}">${esc(o.nm_bangsal)} (${esc(o.kd_bangsal)}) — ${esc(o.kelas)} [${esc(o.tersedia_live)}/${esc(o.kapasitas_live)}]</option>`
          )
          .join("");

      banner.className = res.bpjs_ok ? "card banner ok" : "card banner error";
      banner.textContent = res.bpjs_message || "Data lokal dimuat.";
      renderAplicaresTable();
    } catch (err) {
      banner.className = "card banner error";
      banner.textContent = `Gagal memuat Aplicares: ${err.message}`;
    } finally {
      btn.disabled = false;
    }
  }

  document.getElementById("ap-load-btn").addEventListener("click", loadAplicaresRooms);
  document.getElementById("ap-search").addEventListener("input", renderAplicaresTable);
  document.getElementById("ap-status-filter").addEventListener("change", renderAplicaresTable);

  document.getElementById("ap-sync-btn").addEventListener("click", async () => {
    const btn = document.getElementById("ap-sync-btn");
    const banner = document.getElementById("ap-status-banner");
    btn.disabled = true;
    banner.className = "card banner";
    banner.textContent = "Menyinkronkan seluruh ketersediaan bed ke BPJS Aplicares...";
    try {
      const res = await api("/api/aplicares/sync", { method: "POST" });
      banner.className = res.ok ? "card banner ok" : "card banner error";
      banner.textContent = res.message || "Sync selesai.";
      await loadAplicaresRooms();
    } catch (err) {
      banner.className = "card banner error";
      banner.textContent = `Gagal sync Aplicares: ${err.message}`;
    } finally {
      btn.disabled = false;
    }
  });

  const apRoomModal = document.getElementById("aplicares-room-modal");
  const closeApRoomModal = () => apRoomModal.classList.add("hidden");
  document.getElementById("ap-room-close-top").addEventListener("click", closeApRoomModal);
  document.getElementById("ap-room-close-btn").addEventListener("click", closeApRoomModal);

  function openAplicaresRoomModal(mode, prefill = {}) {
    aplicaresModalMode = mode === "update" ? "update" : "create";
    document.getElementById("ap-room-modal-title").textContent =
      aplicaresModalMode === "update" ? "Update Bed Aplicares" : "Tambah / Create Ruangan Aplicares";
    document.getElementById("ap-room-submit-btn").textContent =
      aplicaresModalMode === "update" ? "Kirim Update ke BPJS" : "Kirim Create ke BPJS";
    document.getElementById("ap-form-option").value = "";
    document.getElementById("ap-form-kodekelas").value = prefill.kodekelas || "";
    document.getElementById("ap-form-koderuang").value = prefill.koderuang || "";
    document.getElementById("ap-form-namaruang").value = prefill.namaruang || "";
    document.getElementById("ap-form-kelas").value = prefill.kelas || "";
    document.getElementById("ap-form-kapasitas").value = prefill.kapasitas ?? 0;
    document.getElementById("ap-form-tersedia").value = prefill.tersedia ?? 0;
    document.getElementById("ap-form-save-local").checked = prefill.save_local !== false;
    const st = document.getElementById("ap-room-modal-status");
    st.className = "hint";
    st.textContent = "Periksa kode kelas Aplicares dan kapasitas lalu kirim.";
    apRoomModal.classList.remove("hidden");
  }

  document.getElementById("ap-create-btn").addEventListener("click", () => {
    openAplicaresRoomModal("create");
  });

  document.getElementById("ap-form-option").addEventListener("change", (ev) => {
    const idx = ev.target.value;
    if (idx === "" || !cachedAplicaresOptions[Number(idx)]) return;
    const opt = cachedAplicaresOptions[Number(idx)];
    document.getElementById("ap-form-koderuang").value = opt.kd_bangsal || "";
    document.getElementById("ap-form-namaruang").value = opt.nm_bangsal || "";
    document.getElementById("ap-form-kelas").value = opt.kelas || "";
    document.getElementById("ap-form-kapasitas").value = opt.kapasitas_live ?? 0;
    document.getElementById("ap-form-tersedia").value = opt.tersedia_live ?? 0;
  });

  document.getElementById("ap-room-submit-btn").addEventListener("click", async () => {
    const st = document.getElementById("ap-room-modal-status");
    const body = {
      kodekelas: document.getElementById("ap-form-kodekelas").value.trim(),
      koderuang: document.getElementById("ap-form-koderuang").value.trim(),
      namaruang: document.getElementById("ap-form-namaruang").value.trim(),
      kelas: document.getElementById("ap-form-kelas").value,
      kapasitas: Number(document.getElementById("ap-form-kapasitas").value || 0),
      tersedia: Number(document.getElementById("ap-form-tersedia").value || 0),
      save_local: document.getElementById("ap-form-save-local").checked,
    };
    if (!body.kodekelas || !body.koderuang || !body.namaruang) {
      st.className = "hint error";
      st.textContent = "Kode kelas, kode ruang, dan nama ruang wajib diisi.";
      return;
    }
    st.className = "hint";
    st.textContent = `Mengirim ${aplicaresModalMode} ke BPJS Aplicares...`;
    try {
      const endpoint =
        aplicaresModalMode === "update" ? "/api/aplicares/rooms/update" : "/api/aplicares/rooms/create";
      const res = await api(endpoint, { method: "POST", body: JSON.stringify(body) });
      st.className = res.ok ? "hint ok" : "hint error";
      const note = res.local_note ? ` (${res.local_note})` : "";
      st.textContent = res.ok
        ? `Berhasil (${res.code}): ${res.message}${note}`
        : `BPJS menolak (${res.code}): ${res.message}`;
      if (res.ok) {
        await loadAplicaresRooms();
      }
    } catch (err) {
      st.className = "hint error";
      st.textContent = `Error: ${err.message}`;
    }
  });

  const apRefModal = document.getElementById("aplicares-ref-modal");
  const closeApRefModal = () => apRefModal.classList.add("hidden");
  document.getElementById("ap-ref-close-top").addEventListener("click", closeApRefModal);
  document.getElementById("ap-ref-close-btn").addEventListener("click", closeApRefModal);

  document.getElementById("ap-ref-btn").addEventListener("click", async () => {
    const st = document.getElementById("ap-ref-status");
    const tbody = document.getElementById("ap-ref-tbody");
    st.className = "hint";
    st.textContent = "Mengambil referensi kelas dari BPJS Aplicares...";
    tbody.innerHTML = "";
    apRefModal.classList.remove("hidden");
    try {
      const res = await api("/api/aplicares/ref-kelas");
      const items = res.items || [];
      tbody.innerHTML = items
        .map((it) => `<tr><td class="mono">${esc(it.kodekelas || "-")}</td><td>${esc(it.namakelas || "-")}</td></tr>`)
        .join("");
      document.getElementById("ap-kelas-datalist").innerHTML = items
        .map((it) => `<option value="${esc(it.kodekelas || "")}">${esc(it.namakelas || "")}</option>`)
        .join("");
      st.className = res.ok ? "hint ok" : "hint error";
      st.textContent = res.ok
        ? `Ditemukan ${items.length} referensi kelas.`
        : `BPJS (${res.code}): ${res.message}`;
    } catch (err) {
      st.className = "hint error";
      st.textContent = `Error: ${err.message}`;
    }
  });

  // Kemenkes Satu Sehat (Stage 1)
  function renderSatuSehatLogs() {
    const viewer = document.getElementById("ss-log-viewer");
    const countEl = document.getElementById("ss-log-count");
    const tabBtn = document.getElementById("ss-tab-logs-btn");
    const searchEl = document.getElementById("ss-log-search");
    if (!viewer) return;
    const ssLogs = state.logs.filter((e) => String(e.category || "").toLowerCase() === "satusehat");
    if (tabBtn) tabBtn.textContent = `Live Log Pengiriman (${ssLogs.length})`;
    if (state.activePage !== "satusehat" || state.activeSsTab !== "logs") return;
    const q = searchEl ? searchEl.value.trim().toLowerCase() : "";
    const shown = q ? ssLogs.filter((e) => formatLogLine(e).toLowerCase().includes(q)) : ssLogs;
    appendLogDom(viewer, shown);
    if (countEl) countEl.textContent = `${shown.length} log`;
    viewer.scrollTop = viewer.scrollHeight;
  }

  function renderSatuSehatVisits() {
    const tbody = document.getElementById("ss-visits-tbody");
    if (!tbody) return;
    const q = (document.getElementById("ss-visit-search")?.value || "").trim().toLowerCase();
    const stFilter = document.getElementById("ss-visit-status-filter")?.value || "ALL";
    const rows = state.ssVisits.filter((r) => {
      if (stFilter !== "ALL" && r.status_kirim !== stFilter) return false;
      if (q) {
        const hay = [r.no_rawat, r.no_rkm_medis, r.nm_pasien, r.nm_poli, r.id_encounter, r.encounter_status, r.catatan]
          .filter(Boolean).join(" ").toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
    tbody.innerHTML = rows.map((r) => {
      const cls = r.status_kirim === "Lengkap"
        ? "badge badge-ok"
        : r.status_kirim === "Sebagian" || r.status_kirim === "Pending"
          ? "badge badge-warn"
          : r.status_kirim === "Kendala Mapping/NIK"
            ? "badge badge-err"
            : "badge badge-muted";
      const encStatusBadge = r.id_encounter
        ? (r.encounter_status === "finished"
            ? `<div class="hint"><span class="badge badge-ok">finished</span></div>`
            : `<div class="hint"><span class="badge badge-warn">arrived</span></div>`)
        : "";
      return `<tr>
        <td class="mono">${esc(r.no_rawat)}</td>
        <td class="mono">${esc(r.tgl_registrasi)} ${esc(r.jam_reg)}</td>
        <td>${esc(r.nm_pasien)} <span class="hint mono">(${esc(r.no_rkm_medis)})</span></td>
        <td>${esc(r.nm_poli)}</td>
        <td class="mono">${esc(r.id_encounter || "-")}${encStatusBadge}</td>
        <td class="mono">${esc(r.diag)}</td>
        <td class="mono">${esc(r.ttv)}</td>
        <td class="mono">${esc(r.proc)}</td>
        <td class="mono">${esc(r.resep)}</td>
        <td><span class="${cls}">${esc(r.status_kirim)}</span></td>
        <td>${esc(r.catatan)}</td>
        <td>
          <div class="action-group">
            <button type="button" class="btn btn-sm ss-send-one-btn" data-nr="${esc(r.no_rawat)}">Kirim</button>
            <button type="button" class="btn btn-sm ss-view-trace-btn" data-nr="${esc(r.no_rawat)}">JSON</button>
          </div>
        </td>
      </tr>`;
    }).join("");
    refreshScrollTriggers();
  }

  const fmtJson = (val) => {
    if (val === null || val === undefined) return "null";
    if (typeof val === "string") return val;
    try {
      return JSON.stringify(val, null, 2);
    } catch (_err) {
      return String(val);
    }
  };

  const ssJsonModal = document.getElementById("ss-json-modal");
  const closeSsJsonModal = () => ssJsonModal?.classList.add("hidden");
  document.getElementById("ss-json-close-top")?.addEventListener("click", closeSsJsonModal);
  document.getElementById("ss-json-close-btn")?.addEventListener("click", closeSsJsonModal);
  ssJsonModal?.addEventListener("click", (ev) => {
    if (ev.target === ssJsonModal) closeSsJsonModal();
  });

  function openSatuSehatJsonModal(title, summaryText, traces) {
    const titleEl = document.getElementById("ss-json-title");
    const summaryEl = document.getElementById("ss-json-summary");
    const bodyEl = document.getElementById("ss-json-body");
    if (!ssJsonModal || !bodyEl) return;
    if (titleEl) titleEl.textContent = title || "Trace Payload JSON Satu Sehat";
    if (summaryEl) summaryEl.textContent = summaryText || "";
    if (!traces || traces.length === 0) {
      bodyEl.innerHTML = `<div class="card banner">Belum ada trace request/response JSON untuk kunjungan ini pada sesi saat ini. Coba klik "Kirim" untuk mengirim ulang dan merekam payload JSON.</div>`;
    } else {
      bodyEl.innerHTML = traces.map((t) => {
        const stCls = t.ok ? "badge badge-ok" : "badge badge-err";
        const stText = t.ok ? `HTTP ${t.status_code || 200} OK` : `GAGAL HTTP ${t.status_code ?? "-"}`;
        return `<div class="card" style="padding:12px;margin-bottom:10px;">
          <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:6px;">
            <span class="${stCls}">${esc(stText)}</span>
            <strong>${esc(t.resource || "-")}</strong>
            <span class="mono hint">${esc(t.method || "POST")} ${esc(t.path || "")}</span>
            <span class="mono hint">No. Rawat: ${esc(t.no_rawat || "-")}</span>
            <span class="mono hint">${esc(t.timestamp || "")}</span>
          </div>
          ${t.message ? `<div class="hint" style="margin-bottom:8px;">${esc(t.message)}</div>` : ""}
          <div class="hint" style="margin-bottom:4px;">Request JSON</div>
          <pre class="diag-box" style="margin-bottom:8px;">${esc(fmtJson(t.request_json))}</pre>
          <div class="hint" style="margin-bottom:4px;">Response JSON</div>
          <pre class="diag-box">${esc(fmtJson(t.response_json))}</pre>
        </div>`;
      }).join("");
    }
    ssJsonModal.classList.remove("hidden");
  }

  function renderSatuSehatTraces() {
    const tbody = document.getElementById("ss-traces-tbody");
    if (!tbody) return;
    const q = (document.getElementById("ss-trace-search")?.value || "").trim().toLowerCase();
    const rows = state.ssTraces.filter((t) => {
      if (!q) return true;
      const hay = [t.no_rawat, t.resource, t.method, t.path, t.message, t.status_code]
        .filter((v) => v !== null && v !== undefined)
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });
    tbody.innerHTML = rows.map((t) => {
      const cls = t.ok ? "badge badge-ok" : "badge badge-err";
      const label = t.ok ? `OK ${t.status_code || 200}` : `ERR ${t.status_code ?? "-"}`;
      return `<tr>
        <td class="mono">${esc((t.timestamp || "").slice(11, 19) || t.timestamp || "-")}</td>
        <td class="mono">${esc(t.no_rawat || "-")}</td>
        <td>${esc(t.resource || "-")}</td>
        <td class="mono">${esc(t.method || "")} ${esc(t.path || "")}</td>
        <td><span class="${cls}">${esc(label)}</span></td>
        <td>${esc(t.message || "-")}</td>
        <td><button type="button" class="btn btn-sm ss-trace-open-btn" data-seq="${esc(t.seq)}">Lihat JSON</button></td>
      </tr>`;
    }).join("");
    refreshScrollTriggers();
  }

  async function loadSatuSehatTraces() {
    const btn = document.getElementById("ss-traces-load-btn");
    const errOnly = Boolean(document.getElementById("ss-trace-errors-only")?.checked);
    if (btn) btn.disabled = true;
    try {
      const qs = `errors_only=${errOnly ? "true" : "false"}&limit=100`;
      const res = await api(`/api/satusehat/traces?${qs}`);
      state.ssTracesLoadedOnce = true;
      state.ssTraces = res.items || [];
      renderSatuSehatTraces();
    } catch (_err) {
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function sendSingleSatuSehatVisit(noRawat, triggerBtn = null) {
    const nr = (noRawat || "").trim();
    if (!nr) return;
    const banner = document.getElementById("ss-status-banner");
    if (triggerBtn) triggerBtn.disabled = true;
    if (banner) {
      banner.className = "card banner";
      banner.textContent = `Mengirim Satu Sehat manual untuk No. Rawat ${nr}...`;
    }
    try {
      const res = await api("/api/satusehat/sync", {
        method: "POST",
        body: JSON.stringify({ mode: "full", no_rawat: nr, background: false }),
      });
      if (banner) {
        banner.className = res.failed > 0 || !res.ok ? "card banner error" : "card banner ok";
        banner.textContent = res.message || `Kirim manual ${nr}: ${res.succeeded ?? 0} berhasil, ${res.failed ?? 0} gagal.`;
      }
      openSatuSehatJsonModal(
        `Hasil Kirim Manual: ${nr}`,
        res.message || "",
        res.traces || []
      );
      void loadSatuSehatSummary();
      if (state.ssVisitsLoadedOnce) void loadSatuSehatVisits();
      if (state.ssTracesLoadedOnce) void loadSatuSehatTraces();
    } catch (err) {
      if (banner) {
        banner.className = "card banner error";
        banner.textContent = `Gagal kirim manual ${nr}: ${err.message}`;
      }
    } finally {
      if (triggerBtn) triggerBtn.disabled = false;
    }
  }

  async function loadSatuSehatVisits() {
    const btn = document.getElementById("ss-visits-load-btn");
    const t1 = ssTgl1 ? ssTgl1.value : t0;
    const t2 = ssTgl2 ? ssTgl2.value : t0;
    if (btn) btn.disabled = true;
    try {
      const qs = `tanggal1=${encodeURIComponent(t1)}&tanggal2=${encodeURIComponent(t2)}&limit=150`;
      const res = await api(`/api/satusehat/visits?${qs}`);
      state.ssVisitsLoadedOnce = true;
      state.ssVisits = res.items || [];
      renderSatuSehatVisits();
    } catch (_err) {
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function selectSatuSehatTab(tabName) {
    state.activeSsTab = tabName;
    document.querySelectorAll(".ss-tab-btn").forEach((b) => {
      const isMatch = b.dataset.ssTab === tabName;
      b.classList.toggle("active", isMatch);
      b.setAttribute("aria-selected", String(isMatch));
    });
    document.querySelectorAll(".ss-panel").forEach((p) => p.classList.add("hidden"));
    const target = document.getElementById(`ss-panel-${tabName}`);
    if (target) target.classList.remove("hidden");
    if (tabName === "visits" && !state.ssVisitsLoadedOnce) void loadSatuSehatVisits();
    if (tabName === "traces") void loadSatuSehatTraces();
    if (tabName === "logs") renderSatuSehatLogs();
    refreshScrollTriggers();
  }

  bindTabButtons(".ss-tab-btn", (btn) => selectSatuSehatTab(btn.dataset.ssTab));
  document.getElementById("ss-visit-search")?.addEventListener("input", renderSatuSehatVisits);
  document.getElementById("ss-visit-status-filter")?.addEventListener("change", renderSatuSehatVisits);
  document.getElementById("ss-visits-load-btn")?.addEventListener("click", loadSatuSehatVisits);
  document.getElementById("ss-log-search")?.addEventListener("input", renderSatuSehatLogs);
  document.getElementById("ss-trace-search")?.addEventListener("input", renderSatuSehatTraces);
  document.getElementById("ss-trace-errors-only")?.addEventListener("change", loadSatuSehatTraces);
  document.getElementById("ss-traces-load-btn")?.addEventListener("click", loadSatuSehatTraces);
  document.getElementById("ss-manual-send-nr-btn")?.addEventListener("click", (ev) => {
    const input = document.getElementById("ss-manual-nr");
    void sendSingleSatuSehatVisit(input?.value || "", ev.currentTarget);
  });
  document.getElementById("ss-manual-nr")?.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") {
      ev.preventDefault();
      void sendSingleSatuSehatVisit(ev.currentTarget.value, document.getElementById("ss-manual-send-nr-btn"));
    }
  });
  document.getElementById("ss-visits-tbody")?.addEventListener("click", async (ev) => {
    const sendBtn = ev.target.closest(".ss-send-one-btn");
    if (sendBtn) {
      await sendSingleSatuSehatVisit(sendBtn.dataset.nr || "", sendBtn);
      return;
    }
    const viewBtn = ev.target.closest(".ss-view-trace-btn");
    if (viewBtn) {
      const nr = viewBtn.dataset.nr || "";
      viewBtn.disabled = true;
      try {
        const res = await api(`/api/satusehat/traces?no_rawat=${encodeURIComponent(nr)}&limit=50`);
        openSatuSehatJsonModal(`Trace JSON: ${nr}`, `${res.total || 0} trace tersimpan`, res.items || []);
      } catch (err) {
        openSatuSehatJsonModal(`Trace JSON: ${nr}`, `Gagal memuat trace: ${err.message}`, []);
      } finally {
        viewBtn.disabled = false;
      }
    }
  });
  document.getElementById("ss-traces-tbody")?.addEventListener("click", (ev) => {
    const btn = ev.target.closest(".ss-trace-open-btn");
    if (!btn) return;
    const seq = Number(btn.dataset.seq);
    const trace = state.ssTraces.find((item) => item.seq === seq);
    if (trace) {
      openSatuSehatJsonModal(
        `Trace ${trace.resource || "FHIR"}: ${trace.no_rawat || "-"}`,
        trace.message || "",
        [trace]
      );
    }
  });

  async function loadSatuSehatSummary() {
    const btn = document.getElementById("ss-load-btn");
    const banner = document.getElementById("ss-status-banner");
    const t1 = ssTgl1 ? ssTgl1.value : t0;
    const t2 = ssTgl2 ? ssTgl2.value : t0;
    btn.disabled = true;
    banner.className = "card banner";
    banner.textContent = "Memuat ringkasan tabel Satu Sehat dari Khanza...";
    try {
      const qs = `tanggal1=${encodeURIComponent(t1)}&tanggal2=${encodeURIComponent(t2)}`;
      const res = await api(`/api/satusehat/summary?${qs}`);
      state.satusehatLoadedOnce = true;

      const envPill = document.getElementById("ss-env-pill");
      envPill.textContent = res.environment || "STAGING";
      envPill.className = `pill ${res.environment === "PROD" ? "pill-ok" : "pill-neutral"} mono`;

      const enPill = document.getElementById("ss-enabled-pill");
      const autoActive = Boolean(res.enabled && res.has_organization_id && res.has_credentials);
      enPill.textContent = autoActive
        ? "Auto-Sync: Aktif"
        : res.enabled
          ? "Auto-Sync: Menunggu Kredensial"
          : "Auto-Sync: Nonaktif (config)";
      enPill.className = `pill ${autoActive ? "pill-ok" : "pill-neutral"}`;

      const items = res.items || [];
      const totals = res.totals || {};
      const readyCount = items.filter((it) => it.table_ready).length;
      document.getElementById("ss-metric-total").textContent = totals.total ?? 0;
      document.getElementById("ss-metric-sent").textContent = totals.sent ?? 0;
      document.getElementById("ss-metric-pending").textContent = totals.pending ?? 0;
      document.getElementById("ss-metric-tables").textContent = `${readyCount}/${items.length}`;

      const tbody = document.getElementById("ss-tbody");
      tbody.innerHTML = items.map((it) => {
        const badgeCls = !it.table_ready
          ? "badge badge-err"
          : it.pending > 0
            ? "badge badge-warn"
            : "badge badge-ok";
        const badgeLabel = !it.table_ready
          ? "Tabel Belum Ada"
          : it.pending > 0
            ? (it.blocked > 0 ? `${it.ready} siap / ${it.blocked} tertahan` : "Ada Pending")
            : "Siap / Selesai";
        const noteHtml = it.note ? `<div class="hint">${esc(it.note)}</div>` : "";
        return `<tr>
          <td>${esc(it.resource)}${noteHtml}</td>
          <td class="mono">${esc(it.table)}</td>
          <td class="mono">${esc(it.total)}</td>
          <td class="mono">${esc(it.sent)}</td>
          <td class="mono">${esc(it.pending)}</td>
          <td><span class="${badgeCls}">${esc(badgeLabel)}</span></td>
        </tr>`;
      }).join("");

      if (!res.has_organization_id || !res.has_credentials) {
        banner.className = "card banner error";
        banner.textContent = "Ringkasan lokal dimuat, tetapi Organization ID / Client ID / Client Secret Satu Sehat belum lengkap.";
      } else {
        banner.className = "card banner ok";
        const modeTxt = res.require_paid_for_encounter
          ? "Wajib Sudah Bayar"
          : "Real-Time (arrived tanpa tunggu bayar; finished saat Sudah Bayar)";
        banner.textContent = `Ringkasan Satu Sehat ${res.tanggal1}..${res.tanggal2}: ${totals.sent ?? 0} terkirim, ${totals.pending ?? 0} pending. [${modeTxt}]`;
      }
      renderSatuSehatLogs();
      if (state.ssVisitsLoadedOnce) void loadSatuSehatVisits();
      if (state.ssTracesLoadedOnce) void loadSatuSehatTraces();
      refreshScrollTriggers();
    } catch (err) {
      banner.className = "card banner error";
      banner.textContent = `Gagal memuat ringkasan Satu Sehat: ${err.message}`;
    } finally {
      btn.disabled = false;
    }
  }

  async function triggerSatuSehatSync(mode) {
    const fastBtn = document.getElementById("ss-fast-btn");
    const fullBtn = document.getElementById("ss-sync-btn");
    const banner = document.getElementById("ss-status-banner");
    fastBtn.disabled = true;
    fullBtn.disabled = true;
    banner.className = "card banner";
    banner.textContent = `Memulai pengiriman Satu Sehat (${mode}) di background — pantau Live Log di bawah...`;
    try {
      const res = await api("/api/satusehat/sync", {
        method: "POST",
        body: JSON.stringify({
          mode,
          tanggal1: ssTgl1 ? ssTgl1.value : null,
          tanggal2: ssTgl2 ? ssTgl2.value : null,
          background: true,
        }),
      });
      banner.className = res.ok ? "card banner ok" : "card banner error";
      banner.textContent = res.message || "Sinkronisasi Satu Sehat dimulai.";
      selectSatuSehatTab("logs");
    } catch (err) {
      banner.className = "card banner error";
      banner.textContent = `Gagal sync Satu Sehat: ${err.message}`;
      fastBtn.disabled = false;
      fullBtn.disabled = false;
    }
  }

  document.getElementById("ss-load-btn").addEventListener("click", loadSatuSehatSummary);
  document.getElementById("ss-fast-btn").addEventListener("click", () => triggerSatuSehatSync("fast"));
  document.getElementById("ss-sync-btn").addEventListener("click", () => triggerSatuSehatSync("full"));

  // GSAP + ScrollTrigger (scroll-driven progress bar, header elevation, back-to-top, one-time KPI entrance)
  function initMotion() {
    const scrollTopBtn = document.getElementById("scroll-top-btn");
    const scroller = document.getElementById("main-content");
    const headerEl = document.getElementById("app-header");
    if (scrollTopBtn && scroller) {
      scrollTopBtn.addEventListener("click", () => {
        scroller.scrollTo({ top: 0, behavior: "smooth" });
      });
    }

    if (typeof window.gsap === "undefined" || typeof window.ScrollTrigger === "undefined") {
      return;
    }

    const gsap = window.gsap;
    const ScrollTrigger = window.ScrollTrigger;
    gsap.registerPlugin(ScrollTrigger);

    const mm = gsap.matchMedia();
    mm.add("(prefers-reduced-motion: no-preference)", () => {
      // One-time load entrance for primary KPI cards (never re-triggered on scroll)
      gsap.from("#page-monitor .metric-card", {
        y: 10,
        opacity: 0,
        duration: 0.45,
        stagger: 0.05,
        ease: "power2.out",
        clearProps: "transform,opacity",
      });

      const progressBar = document.getElementById("scroll-progress-bar");
      if (scroller && document.querySelector(".content-inner") && progressBar) {
        const syncProgressVisibility = () => {
          const scrollable = scroller.scrollHeight > scroller.clientHeight + 2;
          progressBar.style.opacity = scrollable ? "1" : "0";
        };
        syncProgressVisibility();

        // Scroll-linked progress hairline under the header
        gsap.to(progressBar, {
          scaleX: 1,
          ease: "none",
          scrollTrigger: {
            id: "content-scroll-progress",
            trigger: ".content-inner",
            scroller: scroller,
            start: "top top",
            end: "bottom bottom",
            scrub: true,
            onRefresh: syncProgressVisibility,
          },
        });

        // Header elevation + back-to-top visibility based on .content scroll offset
        ScrollTrigger.create({
          id: "content-scroll-chrome",
          scroller: scroller,
          trigger: ".content-inner",
          start: "top -40",
          end: "max",
          onEnter: () => {
            if (headerEl) headerEl.classList.add("is-scrolled");
            if (scrollTopBtn) scrollTopBtn.classList.add("is-visible");
          },
          onLeaveBack: () => {
            if (headerEl) headerEl.classList.remove("is-scrolled");
            if (scrollTopBtn) scrollTopBtn.classList.remove("is-visible");
          },
        });
      }
    });
  }

  // Modality Worklist (MWL)
  function renderMwlRows(items) {
    const tbody = document.getElementById("mwl-tbody");
    if (!tbody) return;
    if (!items || items.length === 0) {
      tbody.innerHTML = '<tr><td colspan="8" class="hint">Tidak ada permintaan radiologi (H-1 s/d hari ini) dengan tgl_sampel terisi.</td></tr>';
      return;
    }
    tbody.innerHTML = items
      .map((item, idx) => {
        const badgeCls = item.status === "ok" || item.status === "skip" ? "pill-ok" : item.status === "gagal" ? "pill-err" : "pill-warn";
        return `<tr>
          <td class="mono">${idx + 1}</td>
          <td class="mono">${esc(item.noorder)}</td>
          <td class="mono">${esc(item.no_rkm_medis)}</td>
          <td>${esc(item.nm_pasien)}</td>
          <td>${esc(item.nm_perawatan)}</td>
          <td class="mono">${esc(item.modality)} / ${esc(item.station_aet)}</td>
          <td><span class="pill ${badgeCls}">${esc(String(item.status || "").toUpperCase())}</span></td>
          <td>${esc(item.pesan)}</td>
        </tr>`;
      })
      .join("");
  }

  async function loadMwlStatus() {
    const btn = document.getElementById("mwl-load-btn");
    const banner = document.getElementById("mwl-status-banner");
    if (btn) btn.disabled = true;
    try {
      const res = await api("/api/mwl/status");
      state.mwlLoadedOnce = true;
      const pill = document.getElementById("mwl-enabled-pill");
      const dirPill = document.getElementById("mwl-dir-pill");
      if (pill) {
        pill.textContent = res.enabled ? `Auto-Sync: Aktif (${res.interval_minutes} mnt)` : "Auto-Sync: Nonaktif";
        pill.className = res.enabled ? "pill pill-ok" : "pill pill-neutral";
      }
      if (dirPill) dirPill.textContent = `Folder: ${res.worklist_dir}`;
      document.getElementById("mwl-metric-total").textContent = res.total ?? 0;
      document.getElementById("mwl-metric-ready").textContent = res.ready ?? 0;
      document.getElementById("mwl-metric-pending").textContent = res.pending ?? 0;
      document.getElementById("mwl-metric-failed").textContent = res.failed ?? 0;
      renderMwlRows(res.items || []);
      if (banner) {
        banner.className = "card banner ok";
        banner.textContent = `Ditemukan ${res.total} order radiologi (${res.ready} file .wl siap, ${res.pending} belum dibuat).`;
      }
    } catch (err) {
      if (banner) {
        banner.className = "card banner error";
        banner.textContent = `Gagal memuat MWL: ${err.message}`;
      }
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function triggerMwlSync() {
    const btn = document.getElementById("mwl-sync-btn");
    const banner = document.getElementById("mwl-status-banner");
    if (btn) btn.disabled = true;
    try {
      const res = await api("/api/mwl/sync", { method: "POST" });
      state.mwlLoadedOnce = true;
      const items = res.items || [];
      const readyCount = items.filter((i) => i.status === "ok" || i.status === "skip").length;
      document.getElementById("mwl-metric-total").textContent = res.processed ?? 0;
      document.getElementById("mwl-metric-ready").textContent = readyCount;
      document.getElementById("mwl-metric-pending").textContent = 0;
      document.getElementById("mwl-metric-failed").textContent = res.failed ?? 0;
      renderMwlRows(items);
      if (banner) {
        banner.className = res.ok ? "card banner ok" : "card banner error";
        banner.textContent = res.message || "Sinkronisasi MWL selesai.";
      }
    } catch (err) {
      if (banner) {
        banner.className = "card banner error";
        banner.textContent = `Gagal generate MWL: ${err.message}`;
      }
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  document.getElementById("mwl-load-btn")?.addEventListener("click", loadMwlStatus);
  document.getElementById("mwl-sync-btn")?.addEventListener("click", triggerMwlSync);

  // Orthanc & DICOM Router Crosscheck
  function renderOrthancLogs() {
    if (state.activePage !== "orthanc") return;
    const viewer = document.getElementById("or-log-viewer");
    const countEl = document.getElementById("or-log-count");
    if (!viewer) return;
    const orLogs = state.logs.filter((entry) => {
      const cat = String(entry.category || "").toLowerCase();
      return cat === "orthanc" || String(entry.message || "").includes("DicomRouter");
    });
    appendLogDom(viewer, orLogs);
    if (countEl) countEl.textContent = `${orLogs.length} log`;
    if (autoScrollChk?.checked) viewer.scrollTop = viewer.scrollHeight;
  }

  function renderOrthancRows() {
    const tbody = document.getElementById("or-tbody");
    if (!tbody) return;
    const q = (document.getElementById("or-search")?.value || "").trim().toLowerCase();
    const statusFilter = document.getElementById("or-status-filter")?.value || "ALL";
    const filtered = (state.orthancItems || []).filter((item) => {
      if (statusFilter === "ACTIONABLE") {
        if (!["siap_kirim", "perlu_acsn", "beda_acsn", "ambigu"].includes(item.status)) return false;
      } else if (statusFilter !== "ALL" && item.status !== statusFilter) {
        return false;
      }
      if (!q) return true;
      return [
        item.no_rawat,
        item.no_rkm_medis,
        item.nm_pasien,
        item.noorder,
        item.nm_perawatan,
        item.target_acsn,
        item.study_id,
        item.orthanc_acsn,
        item.pesan,
      ].some((v) => String(v || "").toLowerCase().includes(q));
    });

    if (filtered.length === 0) {
      tbody.innerHTML = '<tr><td colspan="8" class="hint">Tidak ada data order radiologi yang cocok dengan filter.</td></tr>';
      return;
    }

    const badgeMap = {
      terkirim: ["pill-ok", "TERKIRIM"],
      siap_kirim: ["pill-ok", "SIAP KIRIM"],
      perlu_acsn: ["pill-warn", "PERLU ACSN"],
      beda_acsn: ["pill-warn", "BEDA ACSN"],
      ambigu: ["pill-err", "AMBIGU"],
      belum_orthanc: ["pill-neutral", "BELUM DI ORTHANC"],
      gagal: ["pill-err", "GAGAL"],
    };

    tbody.innerHTML = filtered
      .map((item, idx) => {
        const [badgeCls, badgeLabel] = badgeMap[item.status] || ["pill-neutral", String(item.status || "").toUpperCase()];
        const orthancInfo = item.study_id
          ? `<div class="mono">${esc(item.study_id.slice(0, 14))}${item.study_id.length > 14 ? "…" : ""}</div>
             <div class="hint mono">ACSN: ${esc(item.orthanc_acsn || "(kosong)")}${item.modalities ? ` • ${esc(item.modalities)}` : ""} • ${item.series_count || 0} series</div>`
          : `<span class="hint">${esc(item.pesan || "Belum ada di Orthanc")}</span>`;

        const orBtn = (label, cls, updateFlag) =>
          `<button class="btn btn-sm ${cls} or-action-btn" type="button" data-study-id="${esc(item.study_id)}" data-study-uid="${esc(item.study_uid)}" data-acsn="${esc(item.target_acsn)}" data-nr="${esc(item.no_rawat)}" data-update="${updateFlag}">${label}</button>`;

        let actionHtml = '<span class="hint">-</span>';
        if (item.status === "siap_kirim") {
          actionHtml = orBtn("Kirim DICOMROUTER", "btn-primary", "0");
        } else if (item.status === "perlu_acsn" || item.status === "beda_acsn") {
          actionHtml = orBtn("Update ACSN &amp; Kirim", "btn-primary", "1");
        } else if (item.status === "ambigu" && (item.candidate_studies || []).length > 0) {
          const opts = item.candidate_studies
            .map((st) => {
              const label = `${st.study_id.slice(0, 10)} | ACSN:${st.orthanc_acsn || "-"} | ${st.study_date || ""}`;
              return `<option value="${esc(st.study_id)}" data-uid="${esc(st.study_uid || "")}">${esc(label)}</option>`;
            })
            .join("");
          actionHtml = `<div style="display:flex;flex-direction:column;gap:4px;">
            <select class="or-study-select" aria-label="Pilih study Orthanc">${opts}</select>
            <button class="btn btn-sm or-ambigu-btn" type="button" data-acsn="${esc(item.target_acsn)}" data-nr="${esc(item.no_rawat)}">Update ACSN &amp; Kirim</button>
          </div>`;
        } else if (item.status === "terkirim" && item.study_id) {
          actionHtml = orBtn("Kirim Ulang", "", "0");
        }

        return `<tr>
          <td class="mono">${idx + 1}</td>
          <td class="mono">${esc(item.tgl_permintaan)}<div class="hint">${esc(item.jam_permintaan)}</div></td>
          <td class="mono">${esc(item.no_rawat)}<div class="hint">RM: ${esc(item.no_rkm_medis)}</div></td>
          <td><strong>${esc(item.nm_pasien)}</strong><div class="hint">${esc(item.nm_perawatan)} (${esc(item.noorder)})</div></td>
          <td class="mono">${esc(item.target_acsn)}</td>
          <td>${orthancInfo}</td>
          <td><span class="pill ${badgeCls}">${esc(badgeLabel)}</span><div class="hint">${esc(item.pesan)}</div></td>
          <td>${actionHtml}</td>
        </tr>`;
      })
      .join("");
  }

  function applyOrthancSnapshot(res) {
    state.orthancLoadedOnce = true;
    state.orthancItems = res.items || [];
    const pill = document.getElementById("or-enabled-pill");
    const hostPill = document.getElementById("or-host-pill");
    const autoChk = document.getElementById("or-auto-acsn-chk");
    if (pill) {
      pill.textContent = res.enabled ? "Auto-Sync: Aktif" : "Auto-Sync: Nonaktif";
      pill.className = res.enabled ? "pill pill-ok" : "pill pill-neutral";
    }
    if (hostPill) {
      hostPill.textContent = res.url ? `Orthanc: ${res.url}:${res.port || 8042} -> ${res.modality || "DICOMROUTER"}` : "Orthanc: Belum diisi";
    }
    if (autoChk && !autoChk.dataset.userToggled) {
      autoChk.checked = Boolean(res.auto_update_accession);
    }
    const s = res.summary || {};
    document.getElementById("or-metric-total").textContent = s.total ?? 0;
    document.getElementById("or-metric-sent").textContent = s.terkirim ?? 0;
    document.getElementById("or-metric-action").textContent = (s.siap_kirim ?? 0) + (s.perlu_acsn ?? 0);
    document.getElementById("or-metric-pending").textContent = (s.ambigu ?? 0) + (s.belum_orthanc ?? 0) + (s.gagal ?? 0);
    renderOrthancRows();
  }

  async function loadOrthancCrosscheck() {
    const btn = document.getElementById("or-load-btn");
    const banner = document.getElementById("or-status-banner");
    const t1 = orTgl1 ? orTgl1.value : t0;
    const t2 = orTgl2 ? orTgl2.value : t0;
    if (btn) btn.disabled = true;
    try {
      const res = await api(`/api/orthanc/crosscheck?tanggal1=${encodeURIComponent(t1)}&tanggal2=${encodeURIComponent(t2)}`);
      applyOrthancSnapshot(res);
      const s = res.summary || {};
      if (banner) {
        banner.className = (res.errors || []).length > 0 ? "card banner error" : "card banner ok";
        banner.textContent = res.configured
          ? `Kroscek selesai: ${s.total || 0} order Khanza (${s.terkirim || 0} terkirim, ${s.siap_kirim || 0} siap kirim, ${s.perlu_acsn || 0} perlu ACSN, ${s.ambigu || 0} ambigu, ${s.belum_orthanc || 0} belum di Orthanc).`
          : "URL Orthanc belum diisi di config.json — menampilkan data order Khanza saja.";
      }
    } catch (err) {
      if (banner) {
        banner.className = "card banner error";
        banner.textContent = `Gagal kroscek Orthanc: ${err.message}`;
      }
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function triggerOrthancAutoSync() {
    const btn = document.getElementById("or-sync-btn");
    const banner = document.getElementById("or-status-banner");
    const t1 = orTgl1 ? orTgl1.value : t0;
    const t2 = orTgl2 ? orTgl2.value : t0;
    const autoAcsn = Boolean(document.getElementById("or-auto-acsn-chk")?.checked);
    if (btn) btn.disabled = true;
    try {
      const res = await api("/api/orthanc/auto-sync", {
        method: "POST",
        body: JSON.stringify({ tanggal1: t1, tanggal2: t2, auto_update_acsn: autoAcsn }),
      });
      applyOrthancSnapshot(res);
      if (banner) {
        banner.className = res.ok ? "card banner ok" : "card banner error";
        banner.textContent = res.message || "Proses Orthanc selesai.";
      }
    } catch (err) {
      if (banner) {
        banner.className = "card banner error";
        banner.textContent = `Gagal proses Orthanc: ${err.message}`;
      }
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function runSingleOrthancAction(payload, btn) {
    const banner = document.getElementById("or-status-banner");
    if (btn) btn.disabled = true;
    try {
      const res = await api("/api/orthanc/study-action", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if (banner) {
        banner.className = "card banner ok";
        banner.textContent = `Sukses: ACSN ${res.accession || "-"} -> ${res.modality || "DICOMROUTER"} (Study ID: ${res.study_id}).`;
      }
      await loadOrthancCrosscheck();
    } catch (err) {
      if (banner) {
        banner.className = "card banner error";
        banner.textContent = `Gagal aksi Orthanc: ${err.message}`;
      }
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  document.getElementById("or-auto-acsn-chk")?.addEventListener("change", (ev) => {
    ev.currentTarget.dataset.userToggled = "1";
  });
  document.getElementById("or-load-btn")?.addEventListener("click", loadOrthancCrosscheck);
  document.getElementById("or-sync-btn")?.addEventListener("click", triggerOrthancAutoSync);
  document.getElementById("or-search")?.addEventListener("input", renderOrthancRows);
  document.getElementById("or-status-filter")?.addEventListener("change", renderOrthancRows);
  document.getElementById("or-tbody")?.addEventListener("click", async (ev) => {
    const actionBtn = ev.target.closest(".or-action-btn");
    if (actionBtn) {
      await runSingleOrthancAction(
        {
          study_id: actionBtn.dataset.studyId || "",
          study_uid: actionBtn.dataset.studyUid || "",
          target_acsn: actionBtn.dataset.acsn || "",
          no_rawat: actionBtn.dataset.nr || "",
          update_acsn: actionBtn.dataset.update === "1",
          send_dicom: true,
        },
        actionBtn
      );
      return;
    }
    const ambiguBtn = ev.target.closest(".or-ambigu-btn");
    if (ambiguBtn) {
      const sel = ambiguBtn.parentElement?.querySelector(".or-study-select");
      const opt = sel?.selectedOptions?.[0];
      if (!sel || !sel.value) return;
      await runSingleOrthancAction(
        {
          study_id: sel.value,
          study_uid: opt?.dataset?.uid || "",
          target_acsn: ambiguBtn.dataset.acsn || "",
          no_rawat: ambiguBtn.dataset.nr || "",
          update_acsn: true,
          send_dicom: true,
        },
        ambiguBtn
      );
    }
  });

  // Boot
  initMotion();
  api("/api/status").then(applySnapshot).catch(() => {});
  startSSE();
})();
