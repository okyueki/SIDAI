(() => {
  "use strict";

  let initialized = false;
  let currentTemplates = [];
  let currentFilters = {};
  let currentSchedule = null;
  let countdownTimer = null;

  function el(id) {
    return document.getElementById(id);
  }

  function setStatusMsg(id, msg, isError = false) {
    const node = el(id);
    if (!node) return;
    node.textContent = msg || "";
    node.className = isError ? "hint error" : "hint";
  }

  async function apiJson(url, opts = {}) {
    const resp = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
      ...opts,
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.detail || `HTTP ${resp.status}`);
    }
    return data;
  }

  function escapeHtml(raw) {
    return String(raw || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  function formatWaText(raw) {
    return escapeHtml(raw).replace(/\*([^*\n]+)\*/g, "<strong>$1</strong>");
  }

  function switchSubTab(tabKey) {
    document.querySelectorAll("#page-wareport [data-wa-tab]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.waTab === tabKey);
    });
    document.querySelectorAll("#page-wareport [data-wa-panel]").forEach((panel) => {
      panel.classList.toggle("active", panel.dataset.waPanel === tabKey);
    });
    if (typeof window.ScrollTrigger !== "undefined") {
      window.ScrollTrigger.refresh();
    }
  }

  function updateCountdown() {
    const sub = el("wa-countdown-sub");
    if (!sub) return;
    if (!currentSchedule || currentSchedule.status !== "pending" || !currentSchedule.scheduled_at) {
      sub.textContent = currentSchedule ? `Status: ${currentSchedule.status}` : "Belum dijadwalkan";
      return;
    }
    const targetMs = Date.parse(currentSchedule.scheduled_at);
    if (Number.isNaN(targetMs)) {
      sub.textContent = "Countdown: --:--:--";
      return;
    }
    const diffSec = Math.max(0, Math.floor((targetMs - Date.now()) / 1000));
    const hh = String(Math.floor(diffSec / 3600)).padStart(2, "0");
    const mm = String(Math.floor((diffSec % 3600) / 60)).padStart(2, "0");
    const ss = String(diffSec % 60).padStart(2, "0");
    sub.textContent = diffSec > 0 ? `T-${hh}:${mm}:${ss}` : "Siap dieksekusi worker";
  }

  function renderScheduleBadge(sched) {
    currentSchedule = sched || null;
    const badge = el("wa-schedule-badge");
    const target = el("wa-target-time");
    const card = el("wa-sched-card");
    if (!sched) {
      if (badge) badge.textContent = "Belum Ada";
      if (target) target.textContent = "--:--:--";
      updateCountdown();
      return;
    }
    if (badge) badge.textContent = `${sched.status} (${sched.attempt_count}x)`;
    if (target) target.textContent = sched.scheduled_at ? sched.scheduled_at.slice(11, 19) : "--:--:--";
    if (card) {
      card.classList.remove("metric-ok", "metric-warn", "metric-err");
      if (sched.status === "sent") card.classList.add("metric-ok");
      else if (sched.status === "pending" || sched.status === "sending") card.classList.add("metric-warn");
      else if (sched.status === "failed" || sched.status === "missed") card.classList.add("metric-err");
    }
    updateCountdown();
  }

  function populateSettings(settings) {
    currentFilters = settings.khanza_filters || {};
    el("wa-enabled").checked = Boolean(settings.enabled);
    el("wa-enabled-sub").textContent = settings.enabled ? "Otomatis: Aktif" : "Otomatis: Nonaktif";
    el("wa-group-jid").value = settings.target_group_jid || "";
    el("wa-group-name").value = settings.target_group_name || "";
    el("wa-win-start").value = settings.window_start || "20:15";
    el("wa-win-end").value = settings.window_end || "21:45";
    el("wa-cutoff").value = settings.catchup_cutoff || "23:30";
    el("wa-delivery-mode").value = settings.delivery_mode || "split";
    el("wa-sim-threshold").value = String(settings.similarity_threshold ?? 0.85);
    const activeSections = new Set(settings.split_sections || ["ralan", "ranap", "igd"]);
    document.querySelectorAll(".wa-sec-cb").forEach((cb) => {
      cb.checked = activeSections.has(cb.value);
    });
    const splitWrap = el("wa-split-sections-wrap");
    if (splitWrap) {
      splitWrap.style.display = (settings.delivery_mode || "split") === "split" ? "" : "none";
    }

    el("wa-ranap-tt-source").value = currentFilters.ranap_tt_source || "aplicares";
    el("wa-excluded-poli").value = (currentFilters.excluded_poli || []).join(", ");
    el("wa-excluded-statuses").value = (currentFilters.excluded_statuses || ["Batal"]).join(", ");
    el("wa-excluded-bangsal").value = (currentFilters.excluded_bangsal_bor || []).join(", ");
    el("wa-igd-poli").value = (currentFilters.igd_poli || ["IGDK"]).join(", ");
    el("wa-ners-json").value = JSON.stringify(currentFilters.ners_stations || [], null, 2);
    el("wa-penjamin-json").value = JSON.stringify(currentFilters.penjamin_labels || {}, null, 2);

    const activeDays = new Set(settings.active_days || [0, 1, 2, 3, 4, 5, 6]);
    document.querySelectorAll(".wa-day-cb").forEach((cb) => {
      cb.checked = activeDays.has(Number(cb.value));
    });
  }

  function renderTemplatesUI(templates, placeholders) {
    currentTemplates = templates || [];
    const sel = el("wa-tpl-key");
    if (sel) {
      const prev = sel.value || "combined";
      sel.innerHTML = "";
      currentTemplates.forEach((tpl) => {
        const opt = document.createElement("option");
        opt.value = tpl.key;
        opt.textContent = tpl.label;
        sel.appendChild(opt);
      });
      if (currentTemplates.some((t) => t.key === prev)) sel.value = prev;
      loadSelectedTemplate();
    }

    const chipBox = el("wa-placeholder-chips");
    if (chipBox && Array.isArray(placeholders)) {
      chipBox.innerHTML = "";
      placeholders.forEach((ph) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "wa-chip mono";
        btn.title = ph.desc;
        btn.textContent = ph.token;
        btn.addEventListener("click", () => {
          const area = el("wa-tpl-body");
          if (!area) return;
          const start = area.selectionStart ?? area.value.length;
          const end = area.selectionEnd ?? area.value.length;
          area.value = area.value.slice(0, start) + ph.token + area.value.slice(end);
          area.focus();
        });
        chipBox.appendChild(btn);
      });
    }
  }

  function loadSelectedTemplate() {
    const key = el("wa-tpl-key")?.value || "combined";
    const tpl = currentTemplates.find((t) => t.key === key);
    if (!tpl) return;
    el("wa-tpl-body").value = tpl.body_template || "";
    el("wa-tpl-greetings").value = (tpl.greetings || []).join("\n");
    el("wa-tpl-closings").value = (tpl.closings || []).join("\n");
  }

  function renderHistory(data) {
    const tbody = el("wa-history-tbody");
    if (!tbody) return;
    tbody.innerHTML = "";
    const rows = data.telemetry || [];
    if (!rows.length) {
      const tr = document.createElement("tr");
      tr.innerHTML = `<td colspan="7" class="hint">Belum ada riwayat pengiriman WA.</td>`;
      tbody.appendChild(tr);
      return;
    }
    rows.forEach((r) => {
      const tr = document.createElement("tr");
      const statusText = r.error_message ? `${r.status}: ${r.error_message}` : (r.status || "-");
      const cells = [
        r.report_date || "-",
        r.trigger_type || "-",
        r.section_key || "-",
        (r.actual_sent_at || "-").replace("T", " "),
        `${r.typing_delay_ms || 0} ms`,
        Number(r.similarity_score || 0).toFixed(3),
        statusText,
      ];
      cells.forEach((val, idx) => {
        const td = document.createElement("td");
        if (idx === 6) {
          const span = document.createElement("span");
          span.className = r.status === "sent" ? "pill pill-ok" : "pill pill-err";
          span.textContent = String(val);
          td.appendChild(span);
        } else {
          td.textContent = String(val);
        }
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
  }

  async function refreshStatus(checkConn = false) {
    try {
      const data = await apiJson(`/api/wa-report/status?check_connection=${checkConn ? "true" : "false"}`);
      el("wa-conn-badge").textContent = data.connection_state || "-";
      el("wa-conn-sub").textContent = data.connection_error ? data.connection_error : (data.connection_state === "open" ? "Siap kirim" : "Periksa instance");
      const connCard = el("wa-conn-card");
      if (connCard) {
        connCard.classList.remove("metric-ok", "metric-warn", "metric-err");
        if (data.connection_state === "open") connCard.classList.add("metric-ok");
        else if (data.connection_state === "error" || data.connection_state === "close") connCard.classList.add("metric-err");
        else connCard.classList.add("metric-warn");
      }
      el("wa-instance-badge").textContent = data.instance_name || "(belum diisi)";
      el("wa-alert-badge").textContent = data.telegram_alert_configured ? "Aktif" : "Nonaktif";
      renderScheduleBadge(data.today_schedule);
      if (data.settings) populateSettings(data.settings);
    } catch (err) {
      setStatusMsg("wa-action-status", `Gagal memuat status: ${err.message}`, true);
    }
  }

  async function loadGroups() {
    setStatusMsg("wa-action-status", "Mengambil daftar grup dari Evolution API...");
    try {
      const data = await apiJson("/api/wa-report/groups");
      const sel = el("wa-group-select");
      sel.innerHTML = `<option value="">-- Pilih Grup WA (${data.groups.length}) --</option>`;
      data.groups.forEach((g) => {
        const opt = document.createElement("option");
        opt.value = g.jid;
        opt.textContent = `${g.subject} (${g.size} anggota)`;
        opt.dataset.subject = g.subject;
        sel.appendChild(opt);
      });
      setStatusMsg("wa-action-status", `Berhasil memuat ${data.groups.length} grup WA.`);
    } catch (err) {
      setStatusMsg("wa-action-status", `Gagal memuat grup: ${err.message}`, true);
    }
  }

  async function saveSettings(fromFiltersTab = false) {
    const days = [];
    document.querySelectorAll(".wa-day-cb").forEach((cb) => {
      if (cb.checked) days.push(Number(cb.value));
    });
    const splitSections = [];
    document.querySelectorAll(".wa-sec-cb").forEach((cb) => {
      if (cb.checked) splitSections.push(cb.value);
    });
    const splitList = (raw) =>
      String(raw || "")
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);

    let parsedNers = currentFilters.ners_stations || [];
    let parsedPenjamin = currentFilters.penjamin_labels || {};
    try {
      const rawNers = el("wa-ners-json").value.trim();
      parsedNers = rawNers ? JSON.parse(rawNers) : [];
      if (!Array.isArray(parsedNers)) throw new Error("Mapping Ners Stations harus berupa JSON array.");
      const rawPj = el("wa-penjamin-json").value.trim();
      parsedPenjamin = rawPj ? JSON.parse(rawPj) : {};
      if (typeof parsedPenjamin !== "object" || Array.isArray(parsedPenjamin)) {
        throw new Error("Mapping Label Penjamin harus berupa JSON object.");
      }
    } catch (err) {
      setStatusMsg("wa-action-status", `JSON tidak valid: ${err.message}`, true);
      return;
    }

    const updatedFilters = {
      ...currentFilters,
      ranap_tt_source: el("wa-ranap-tt-source").value || "aplicares",
      excluded_poli: splitList(el("wa-excluded-poli").value),
      excluded_statuses: splitList(el("wa-excluded-statuses").value),
      excluded_bangsal_bor: splitList(el("wa-excluded-bangsal").value),
      igd_poli: splitList(el("wa-igd-poli").value),
      ners_stations: parsedNers,
      penjamin_labels: parsedPenjamin,
    };

    try {
      const saved = await apiJson("/api/wa-report/settings", {
        method: "PUT",
        body: JSON.stringify({
          enabled: el("wa-enabled").checked,
          target_group_jid: el("wa-group-jid").value.trim(),
          target_group_name: el("wa-group-name").value.trim(),
          window_start: el("wa-win-start").value.trim(),
          window_end: el("wa-win-end").value.trim(),
          catchup_cutoff: el("wa-cutoff").value.trim(),
          active_days: days,
          delivery_mode: el("wa-delivery-mode").value,
          split_sections: splitSections.length ? splitSections : ["ralan", "ranap", "igd"],
          similarity_threshold: Number(el("wa-sim-threshold").value || 0.85),
          khanza_filters: updatedFilters,
        }),
      });
      populateSettings(saved);
      await refreshStatus(false);
      setStatusMsg(
        "wa-action-status",
        fromFiltersTab ? "Filter & mapping Khanza disimpan." : "Pengaturan Laporan WA disimpan."
      );
    } catch (err) {
      setStatusMsg("wa-action-status", `Gagal menyimpan pengaturan: ${err.message}`, true);
    }
  }

  async function saveTemplates() {
    const key = el("wa-tpl-key").value;
    const body = el("wa-tpl-body").value;
    const greetings = el("wa-tpl-greetings").value.split("\n").map((s) => s.trim()).filter(Boolean);
    const closings = el("wa-tpl-closings").value.split("\n").map((s) => s.trim()).filter(Boolean);

    const payload = currentTemplates.map((t) =>
      t.key === key
        ? { key, body_template: body, greetings, closings }
        : { key: t.key, body_template: t.body_template, greetings: t.greetings, closings: t.closings }
    );
    try {
      const data = await apiJson("/api/wa-report/templates", {
        method: "PUT",
        body: JSON.stringify({ templates: payload }),
      });
      currentTemplates = data.templates || currentTemplates;
      setStatusMsg("wa-tpl-status", "Template dan variasi salam/penutup disimpan.");
    } catch (err) {
      setStatusMsg("wa-tpl-status", `Gagal menyimpan template: ${err.message}`, true);
    }
  }

  async function previewReport() {
    const tanggal = el("wa-preview-date").value || null;
    setStatusMsg("wa-tpl-status", "Mengambil data Khanza & merender preview...");
    try {
      const data = await apiJson("/api/wa-report/preview", {
        method: "POST",
        body: JSON.stringify({ tanggal }),
      });
      const m = data.metrics || {};
      el("wa-preview-metrics").textContent =
        `Ralan: ${m.ralan_total ?? 0} | Ranap Dirawat: ${m.ranap_dirawat ?? 0}/${m.ranap_tt ?? 0} (BOR ${m.ranap_bor ?? 0}%) | IGD: ${m.igd_total ?? 0}`;

      const box = el("wa-bubble-preview");
      box.innerHTML = "";
      (data.messages || []).forEach((msg) => {
        const div = document.createElement("div");
        div.className = "wa-bubble";
        div.innerHTML =
          `<div class="wa-bubble-meta"><span>${escapeHtml(msg.section.toUpperCase())}</span><span>Similarity: ${Number(msg.similarity_score || 0).toFixed(3)}</span></div>` +
          `<div>${formatWaText(msg.text)}</div>`;
        box.appendChild(div);
      });
      setStatusMsg("wa-tpl-status", `Preview siap untuk tanggal ${data.report_date}.`);
    } catch (err) {
      setStatusMsg("wa-tpl-status", `Preview gagal: ${err.message}`, true);
    }
  }

  async function sendManual() {
    const tanggal = el("wa-preview-date").value || null;
    const mode = el("wa-manual-target-mode").value;
    const customTarget = mode === "custom" ? el("wa-manual-custom-target").value.trim() : "";
    if (mode === "custom" && !customTarget) {
      setStatusMsg("wa-tpl-status", "Isi Nomor HP atau JID tujuan kustom terlebih dahulu.", true);
      return;
    }
    const markDone = el("wa-mark-done").checked;
    const destLabel = mode === "custom" ? customTarget : (el("wa-group-jid").value || "target tersimpan");
    if (!window.confirm(`Kirim laporan pasien ke "${destLabel}" sekarang?`)) {
      return;
    }
    setStatusMsg("wa-tpl-status", "Mengirim pesan (termasuk simulasi typing)...");
    try {
      const data = await apiJson("/api/wa-report/send-manual", {
        method: "POST",
        body: JSON.stringify({
          tanggal,
          target_override: customTarget || null,
          mark_daily_done: markDone,
        }),
      });
      setStatusMsg(
        "wa-tpl-status",
        `Terkirim ke ${data.target} (${data.sections_sent} pesan) untuk ${data.report_date}.`
      );
      await Promise.all([refreshStatus(false), loadHistory()]);
    } catch (err) {
      setStatusMsg("wa-tpl-status", `Kirim manual gagal: ${err.message}`, true);
    }
  }

  async function rerollSchedule() {
    try {
      const data = await apiJson("/api/wa-report/reroll-schedule", { method: "POST" });
      renderScheduleBadge(data.schedule);
      setStatusMsg("wa-action-status", "Jam kirim malam ini berhasil diacak ulang.");
    } catch (err) {
      setStatusMsg("wa-action-status", `Gagal acak ulang: ${err.message}`, true);
    }
  }

  async function testTelegramAlert() {
    setStatusMsg("wa-action-status", "Mengirim uji coba alert Telegram...");
    try {
      await apiJson("/api/wa-report/test-alert", { method: "POST" });
      setStatusMsg("wa-action-status", "Alert uji coba Telegram berhasil dikirim ke chat IT.");
    } catch (err) {
      setStatusMsg("wa-action-status", `Test alert gagal: ${err.message}`, true);
    }
  }

  async function loadHistory() {
    try {
      const data = await apiJson("/api/wa-report/history?limit=30");
      renderHistory(data);
    } catch (err) {
      setStatusMsg("wa-action-status", `Gagal memuat riwayat: ${err.message}`, true);
    }
  }

  function bindEvents() {
    document.querySelectorAll("#page-wareport [data-wa-tab]").forEach((btn) => {
      btn.addEventListener("click", () => switchSubTab(btn.dataset.waTab));
    });
    el("wa-manual-target-mode")?.addEventListener("change", (ev) => {
      const isCustom = ev.target.value === "custom";
      el("wa-manual-custom-wrap").style.display = isCustom ? "" : "none";
      if (isCustom) el("wa-mark-done").checked = false;
    });
    el("wa-delivery-mode")?.addEventListener("change", (ev) => {
      const splitWrap = el("wa-split-sections-wrap");
      if (splitWrap) splitWrap.style.display = ev.target.value === "split" ? "" : "none";
    });
    el("wa-check-conn-btn")?.addEventListener("click", () => void refreshStatus(true));
    el("wa-load-groups-btn")?.addEventListener("click", () => void loadGroups());
    el("wa-reroll-btn")?.addEventListener("click", () => void rerollSchedule());
    el("wa-test-alert-btn")?.addEventListener("click", () => void testTelegramAlert());
    el("wa-save-settings-btn")?.addEventListener("click", () => void saveSettings(false));
    el("wa-save-filters-btn")?.addEventListener("click", () => void saveSettings(true));
    el("wa-tpl-key")?.addEventListener("change", loadSelectedTemplate);
    el("wa-save-tpl-btn")?.addEventListener("click", () => void saveTemplates());
    el("wa-preview-btn")?.addEventListener("click", () => void previewReport());
    el("wa-tpl-preview-btn")?.addEventListener("click", () => {
      switchSubTab("overview");
      void previewReport();
    });
    el("wa-send-manual-btn")?.addEventListener("click", () => void sendManual());
    el("wa-refresh-history-btn")?.addEventListener("click", () => void loadHistory());
    el("wa-group-select")?.addEventListener("change", (ev) => {
      const sel = ev.target;
      if (sel.value) {
        el("wa-group-jid").value = sel.value;
        const opt = sel.options[sel.selectedIndex];
        el("wa-group-name").value = opt?.dataset?.subject || "";
      }
    });
  }

  window.initWaReportPage = async function initWaReportPage() {
    if (!initialized) {
      initialized = true;
      bindEvents();
      const nowLocal = new Date();
      const today = `${nowLocal.getFullYear()}-${String(nowLocal.getMonth() + 1).padStart(2, "0")}-${String(nowLocal.getDate()).padStart(2, "0")}`;
      if (el("wa-preview-date") && !el("wa-preview-date").value) {
        el("wa-preview-date").value = today;
      }
      if (countdownTimer === null) {
        countdownTimer = window.setInterval(updateCountdown, 1000);
      }
    }
    await Promise.all([
      refreshStatus(false),
      apiJson("/api/wa-report/templates")
        .then((d) => renderTemplatesUI(d.templates, d.placeholders))
        .catch(() => {}),
      loadHistory(),
    ]);
  };
})();
