(() => {
  "use strict";

  const dbs = {
    initialized: false,
    status: null,
    compareResult: null,
    dataOverview: [],
    activeSubTab: "diff",
  };

  function el(tag, attrs = {}, text = null) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k === "class") node.className = String(v);
      else if (v === true) node.setAttribute(k, "");
      else node.setAttribute(k, String(v));
    }
    if (text !== null) node.textContent = String(text);
    return node;
  }

  async function apiJson(url, body) {
    const res = await fetch(url, {
      method: body === undefined ? "GET" : "POST",
      headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || data.message || `HTTP ${res.status}`);
    }
    return data;
  }

  function readConn(prefix, needDb = true) {
    const host = (document.getElementById(`dbs-${prefix}-host`)?.value || "").trim();
    const portRaw = (document.getElementById(`dbs-${prefix}-port`)?.value || "3306").trim();
    const user = (document.getElementById(`dbs-${prefix}-user`)?.value || "").trim();
    const password = document.getElementById(`dbs-${prefix}-pass`)?.value || "";
    const database = needDb ? (document.getElementById(`dbs-${prefix}-db`)?.value || "").trim() : null;
    return {
      host,
      port: Number(portRaw) || 3306,
      user,
      password,
      ...(needDb ? { database } : {}),
    };
  }

  function setBanner(msg, kind = "") {
    const banner = document.getElementById("dbs-status-banner");
    if (!banner) return;
    banner.className = kind ? `card banner ${kind}` : "card banner";
    banner.textContent = msg;
  }

  function applyStatusControls(st) {
    dbs.status = st;
    const enPill = document.getElementById("dbs-enabled-pill");
    const modePill = document.getElementById("dbs-mode-pill");
    const dumpPill = document.getElementById("dbs-dump-pill");
    if (enPill) {
      enPill.textContent = st.enabled ? "DB Sync: Aktif" : "DB Sync: Nonaktif";
      enPill.className = `pill ${st.enabled ? "pill-ok" : "pill-neutral"}`;
    }
    if (modePill) {
      modePill.textContent = st.allow_write
        ? `Mode Tulis${st.safe_mode ? " (Aman)" : " (Lanjut)"}`
        : "Mode Baca Saja";
      modePill.className = `pill ${st.allow_write ? "pill-warn" : "pill-neutral"}`;
    }
    if (dumpPill) {
      dumpPill.textContent = st.has_mysqldump ? "Backup: mysqldump" : "Backup: Python Fallback";
      dumpPill.className = "pill pill-neutral mono";
    }

    for (const id of ["dbs-src-load-btn", "dbs-tgt-load-btn", "dbs-compare-btn", "dbs-bak-src-btn", "dbs-bak-tgt-btn", "dbs-data-load-btn"]) {
      const btn = document.getElementById(id);
      if (btn) btn.disabled = !st.enabled;
    }
    const execBtn = document.getElementById("dbs-exec-ddl-btn");
    if (execBtn) execBtn.disabled = !(st.enabled && st.allow_write);
    if (!st.enabled) {
      setBanner("Fitur DB Sync nonaktif. Aktifkan db_sync.enabled di config.json atau ENV MJKN_DB_SYNC_ENABLED=true.", "error");
    } else if (!st.allow_write) {
      setBanner("Mode Baca Saja aktif: Anda dapat compare skema, preview data diff, dan download backup .sql. Penulisan DDL/INSERT dinonaktifkan (MJKN_DB_SYNC_ALLOW_WRITE=false).");
    } else {
      setBanner("DB Sync aktif dengan izin tulis. Selalu unduh backup sebelum menjalankan DDL atau sinkron data.", "ok");
    }
  }

  async function refreshStatus() {
    try {
      const st = await apiJson("/api/db-sync/status");
      applyStatusControls(st);
    } catch (err) {
      setBanner(`Gagal memuat status DB Sync: ${err.message}`, "error");
    }
  }

  async function loadDatabases(prefix) {
    const btn = document.getElementById(`dbs-${prefix}-load-btn`);
    const sel = document.getElementById(`dbs-${prefix}-db`);
    if (btn) btn.disabled = true;
    try {
      const res = await apiJson("/api/db-sync/list-databases", readConn(prefix, false));
      const dbsList = [...(res.databases || [])].sort((a, b) => a.localeCompare(b));
      const prev = sel ? sel.value : "";
      if (sel) {
        sel.replaceChildren(el("option", { value: "" }, "-- Pilih Database --"));
        for (const name of dbsList) {
          sel.appendChild(el("option", { value: name }, name));
        }
        if (dbsList.includes(prev)) sel.value = prev;
      }
      setBanner(`${prefix.toUpperCase()}: ${res.message || "Koneksi berhasil."}`, "ok");
    } catch (err) {
      setBanner(`${prefix.toUpperCase()} gagal: ${err.message}`, "error");
    } finally {
      if (btn && dbs.status) btn.disabled = !dbs.status.enabled;
    }
  }

  function openSqlModal(title, summaryText, sqlText) {
    const modal = document.getElementById("dbs-detail-modal");
    const titleEl = document.getElementById("dbs-detail-title");
    const sumEl = document.getElementById("dbs-detail-summary");
    const preEl = document.getElementById("dbs-detail-sql");
    if (!modal || !titleEl || !sumEl || !preEl) return;
    titleEl.textContent = title;
    sumEl.textContent = summaryText;
    preEl.textContent = sqlText || "(tidak ada SQL)";
    modal.classList.remove("hidden");
  }

  function closeSqlModal() {
    document.getElementById("dbs-detail-modal")?.classList.add("hidden");
  }

  function renderCompareSubTab() {
    const res = dbs.compareResult;
    const tbody = document.getElementById("dbs-tbody");
    const thead = document.getElementById("dbs-thead");
    const stmtBox = document.getElementById("dbs-statements-box");
    const dataBox = document.getElementById("dbs-data-box");
    if (!tbody || !thead) return;

    const isStmts = dbs.activeSubTab === "statements";
    const isData = dbs.activeSubTab === "data";
    if (stmtBox) stmtBox.classList.toggle("hidden", !isStmts);
    if (dataBox) dataBox.classList.toggle("hidden", !isData);
    document.getElementById("dbs-main-table-wrap")?.classList.toggle("hidden", isData || isStmts);

    if (isData || isStmts || !res) {
      if (isStmts && res) renderStatementsList();
      return;
    }

    const q = (document.getElementById("dbs-search")?.value || "").trim().toLowerCase();
    const frag = document.createDocumentFragment();
    const setHeaders = (labels) => {
      const tr = el("tr");
      for (const lbl of labels) tr.appendChild(el("th", { scope: "col" }, lbl));
      thead.replaceChildren(tr);
    };

    if (dbs.activeSubTab === "missing") {
      setHeaders(["Tabel (Ada di Source, Belum di Target)", "Kolom", "Engine", "Aksi"]);
      for (const item of (res.detail_only_in_source || []).filter((it) => !q || it.table.toLowerCase().includes(q))) {
        const tr = el("tr");
        tr.appendChild(el("td", { class: "mono" }, item.table));
        tr.appendChild(el("td", { class: "mono" }, String(item.column_count ?? 0)));
        tr.appendChild(el("td", { class: "mono" }, item.engine || "-"));
        const btn = el("button", { type: "button", class: "btn btn-sm" }, "Lihat CREATE SQL");
        btn.addEventListener("click", () => openSqlModal(`CREATE TABLE ${item.table}`, `Engine: ${item.engine || "-"}`, item.create_sql || ""));
        const tdAct = el("td");
        tdAct.appendChild(btn);
        tr.appendChild(tdAct);
        frag.appendChild(tr);
      }
    } else if (dbs.activeSubTab === "only_target") {
      setHeaders(["Tabel (Hanya di Target)", "Kolom", "Engine", "Aksi"]);
      for (const item of (res.detail_only_in_target || []).filter((it) => !q || it.table.toLowerCase().includes(q))) {
        const tr = el("tr");
        tr.appendChild(el("td", { class: "mono" }, item.table));
        tr.appendChild(el("td", { class: "mono" }, String(item.column_count ?? 0)));
        tr.appendChild(el("td", { class: "mono" }, item.engine || "-"));
        const btn = el("button", { type: "button", class: "btn btn-sm" }, "Lihat CREATE SQL");
        btn.addEventListener("click", () => openSqlModal(`CREATE TABLE ${item.table} (Target)`, `Engine: ${item.engine || "-"}`, item.create_sql || ""));
        const tdAct = el("td");
        tdAct.appendChild(btn);
        tr.appendChild(tdAct);
        frag.appendChild(tr);
      }
    } else if (dbs.activeSubTab === "identical") {
      setHeaders(["Tabel Identik", "Status"]);
      for (const name of (res.identical_tables || []).filter((n) => !q || n.toLowerCase().includes(q))) {
        const tr = el("tr");
        tr.appendChild(el("td", { class: "mono" }, name));
        const tdBadge = el("td");
        tdBadge.appendChild(el("span", { class: "badge badge-ok" }, "Identik"));
        tr.appendChild(tdBadge);
        frag.appendChild(tr);
      }
    } else if (dbs.activeSubTab === "views") {
      setHeaders(["View", "Status Perbandingan"]);
      const v = res.views || {};
      const rows = [
        ...(v.only_in_source || []).map((n) => [n, "Hanya di Source", "badge-warn"]),
        ...(v.only_in_target || []).map((n) => [n, "Hanya di Target", "badge-info"]),
        ...(v.changed || []).map((n) => [n, "Definisi Berbeda", "badge-err"]),
        ...(v.common || []).filter((n) => !(v.changed || []).includes(n)).map((n) => [n, "Identik", "badge-ok"]),
      ].filter(([n]) => !q || n.toLowerCase().includes(q));
      for (const [name, statusText, cls] of rows) {
        const tr = el("tr");
        tr.appendChild(el("td", { class: "mono" }, name));
        const td = el("td");
        td.appendChild(el("span", { class: `badge ${cls}` }, statusText));
        tr.appendChild(td);
        frag.appendChild(tr);
      }
    } else {
      setHeaders(["Tabel Berbeda", "Kolom + / - / ~", "Index / FK / Meta", "Aksi"]);
      for (const tdItem of (res.table_diffs || []).filter((it) => !q || it.table.toLowerCase().includes(q))) {
        const d = tdItem.diff || {};
        const idx = tdItem.index_diff || {};
        const fk = tdItem.fk_diff || {};
        const colSummary = `+${(d.only_in_source || []).length} / -${(d.only_in_target || []).length} / ~${(d.modified || []).length}`;
        const otherSummary = `Idx:${(idx.only_in_source || []).length + (idx.modified || []).length} FK:${(fk.only_in_source || []).length} Meta:${(tdItem.meta_diff || []).length}`;
        const tr = el("tr");
        tr.appendChild(el("td", { class: "mono" }, tdItem.table));
        tr.appendChild(el("td", { class: "mono" }, colSummary));
        tr.appendChild(el("td", { class: "mono" }, otherSummary));
        const btn = el("button", { type: "button", class: "btn btn-sm" }, "Lihat SQL Diff");
        btn.addEventListener("click", () => {
          const sqlLines = (tdItem.alter_source_to_target || []).map((s) => s.sql).join("\n");
          openSqlModal(`Diff Tabel: ${tdItem.table}`, `${colSummary} | ${otherSummary}`, sqlLines);
        });
        const tdAct = el("td");
        tdAct.appendChild(btn);
        tr.appendChild(tdAct);
        frag.appendChild(tr);
      }
    }

    tbody.replaceChildren(frag);
    if (typeof window.ScrollTrigger !== "undefined") {
      requestAnimationFrame(() => window.ScrollTrigger.refresh());
    }
  }

  function renderStatementsList() {
    const res = dbs.compareResult;
    const container = document.getElementById("dbs-statements-tbody");
    if (!container) return;
    if (!res) {
      const tr = el("tr");
      tr.appendChild(el("td", { colspan: "4", class: "hint" }, "Klik 'Bandingkan Skema' terlebih dahulu untuk menghasilkan daftar statement DDL."));
      container.replaceChildren(tr);
      return;
    }
    const dir = document.getElementById("dbs-direction-sel")?.value || "source_to_target";
    const list = dir === "target_to_source" ? res.statements_target_to_source || [] : res.statements_source_to_target || [];
    const frag = document.createDocumentFragment();
    for (const item of list) {
      const tr = el("tr");
      const tdChk = el("td");
      const chk = el("input", { type: "checkbox", class: "dbs-stmt-chk", "data-sql": item.sql, "data-table": item.table });
      chk.checked = Boolean(item.checked);
      tdChk.appendChild(chk);
      tr.appendChild(tdChk);
      tr.appendChild(el("td", { class: "mono" }, item.table));
      const tdKind = el("td");
      tdKind.appendChild(el("span", { class: `badge ${item.additive ? "badge-ok" : "badge-warn"}` }, item.kind));
      tr.appendChild(tdKind);
      tr.appendChild(el("td", { class: "mono" }, item.sql));
      frag.appendChild(tr);
    }
    container.replaceChildren(frag);
  }

  async function runCompare() {
    const btn = document.getElementById("dbs-compare-btn");
    if (btn) btn.disabled = true;
    setBanner("Membandingkan skema Source dan Target...");
    try {
      const res = await apiJson("/api/db-sync/compare", {
        source: readConn("src"),
        target: readConn("tgt"),
        include_indexes: true,
        include_fks: true,
      });
      dbs.compareResult = res;
      const s = res.summary || {};
      document.getElementById("dbs-metric-missing").textContent = s.only_in_source_count ?? 0;
      document.getElementById("dbs-metric-diff").textContent = s.tables_with_diff_count ?? 0;
      document.getElementById("dbs-metric-target-only").textContent = s.only_in_target_count ?? 0;
      document.getElementById("dbs-metric-identical").textContent = s.identical_tables ?? 0;
      setBanner(
        `Perbandingan selesai: ${s.only_in_source_count ?? 0} belum di Target, ${s.tables_with_diff_count ?? 0} berbeda, ${s.identical_tables ?? 0} identik.`,
        "ok"
      );
      renderCompareSubTab();
    } catch (err) {
      setBanner(`Gagal compare skema: ${err.message}`, "error");
    } finally {
      if (btn && dbs.status) btn.disabled = !dbs.status.enabled;
    }
  }

  async function executeSelectedDdl() {
    const dir = document.getElementById("dbs-direction-sel")?.value || "source_to_target";
    const targetPrefix = dir === "target_to_source" ? "src" : "tgt";
    const confirmDb = (document.getElementById("dbs-confirm-db")?.value || "").trim();
    const checkedBoxes = [...document.querySelectorAll(".dbs-stmt-chk:checked")].filter((c) => Boolean(c.dataset.sql));
    if (!checkedBoxes.length) {
      setBanner("Pilih minimal satu statement SQL terlebih dahulu.", "error");
      return;
    }
    const btn = document.getElementById("dbs-exec-ddl-btn");
    if (btn) btn.disabled = true;
    const targetConn = readConn(targetPrefix);
    let doneCount = 0;
    try {
      for (let i = 0; i < checkedBoxes.length; i++) {
        const chk = checkedBoxes[i];
        const sqlText = chk.dataset.sql || "";
        const tblName = chk.dataset.table || "-";
        setBanner(`Menjalankan ${i + 1}/${checkedBoxes.length} (${tblName})...`);
        await apiJson("/api/db-sync/execute-one", {
          target: targetConn,
          sql: sqlText,
          safe_mode: Boolean(dbs.status?.safe_mode ?? true),
          confirm_database: confirmDb,
        });
        chk.checked = false;
        doneCount += 1;
      }
      setBanner(`Berhasil menjalankan ${doneCount} statement DDL. Jalankan 'Bandingkan Skema' lagi untuk memverifikasi.`, "ok");
    } catch (err) {
      setBanner(`Berhasil ${doneCount}/${checkedBoxes.length}, berhenti karena gagal: ${err.message}`, "error");
    } finally {
      if (btn && dbs.status) btn.disabled = !(dbs.status.enabled && dbs.status.allow_write);
    }
  }

  async function loadDataOverview() {
    const btn = document.getElementById("dbs-data-load-btn");
    if (btn) btn.disabled = true;
    setBanner("Memuat ringkasan jumlah baris tabel...");
    try {
      const res = await apiJson("/api/db-sync/data-overview", {
        source: readConn("src"),
        target: readConn("tgt"),
        exact: Boolean(document.getElementById("dbs-data-exact-chk")?.checked),
      });
      dbs.dataOverview = res.tables || [];
      renderDataOverview();
      setBanner(`Ringkasan data dimuat (${dbs.dataOverview.length} tabel).`, "ok");
    } catch (err) {
      setBanner(`Gagal memuat data overview: ${err.message}`, "error");
    } finally {
      if (btn && dbs.status) btn.disabled = !dbs.status.enabled;
    }
  }

  function renderDataOverview() {
    const tbody = document.getElementById("dbs-data-tbody");
    if (!tbody) return;
    const q = (document.getElementById("dbs-search")?.value || "").trim().toLowerCase();
    const frag = document.createDocumentFragment();
    for (const item of dbs.dataOverview.filter((it) => !q || it.table.toLowerCase().includes(q))) {
      const tr = el("tr");
      tr.appendChild(el("td", { class: "mono" }, item.table));
      tr.appendChild(el("td", { class: "mono" }, String(item.rows_source ?? "-")));
      tr.appendChild(el("td", { class: "mono" }, String(item.rows_target ?? "-")));
      const tdFlags = el("td");
      if (item.risky) tdFlags.appendChild(el("span", { class: "badge badge-warn" }, "Transaksi Khanza"));
      else if (!item.has_pk) tdFlags.appendChild(el("span", { class: "badge badge-err" }, "Tanpa PK"));
      else tdFlags.appendChild(el("span", { class: "badge badge-ok" }, "Siap"));
      tr.appendChild(tdFlags);

      const tdAct = el("td");
      const prevBtn = el("button", { type: "button", class: "btn btn-sm" }, "Preview Diff");
      prevBtn.disabled = !item.has_pk;
      prevBtn.addEventListener("click", () => {
        void previewTableDiff(item.table);
      });
      tdAct.appendChild(prevBtn);

      const syncBtn = el("button", { type: "button", class: "btn btn-sm btn-primary" }, "Sync INSERT");
      syncBtn.disabled = !(item.has_pk && dbs.status?.enabled && dbs.status?.allow_write);
      syncBtn.addEventListener("click", () => {
        void syncTableData(item.table);
      });
      tdAct.appendChild(syncBtn);
      tr.appendChild(tdAct);
      frag.appendChild(tr);
    }
    tbody.replaceChildren(frag);
    if (typeof window.ScrollTrigger !== "undefined") {
      requestAnimationFrame(() => window.ScrollTrigger.refresh());
    }
  }

  async function previewTableDiff(table) {
    setBanner(`Memeriksa baris yang belum ada di Target untuk tabel ${table}...`);
    try {
      const res = await apiJson("/api/db-sync/data-diff", {
        source: readConn("src"),
        target: readConn("tgt"),
        table,
        max_rows: 200,
      });
      const inserts = (res.inserts || []).join("\n");
      openSqlModal(
        `Preview Data Diff: ${table}`,
        `Ditemukan ${res.missing_count ?? 0} baris hilang (dipindai ${res.scanned_source ?? 0} baris Source).`,
        inserts || "-- Tidak ada baris yang perlu disisipkan."
      );
      setBanner(`Preview ${table}: ${res.missing_count ?? 0} baris belum ada di Target.`, "ok");
    } catch (err) {
      setBanner(`Preview ${table} gagal: ${err.message}`, "error");
    }
  }

  async function syncTableData(table) {
    const confirmDb = (document.getElementById("dbs-data-confirm-db")?.value || "").trim();
    setBanner(`Menjalankan INSERT data untuk tabel ${table}...`);
    try {
      const res = await apiJson("/api/db-sync/data-sync", {
        source: readConn("src"),
        target: readConn("tgt"),
        table,
        max_rows: 500,
        dry_run: false,
        confirm_database: confirmDb,
      });
      const suffix = res.truncated ? " (terpotong di 500 baris — klik Sync INSERT lagi jika masih ada sisa)" : "";
      const summaryMsg = `${res.message || "Sinkron data selesai."}${suffix}`;
      if (res.success_count > 0) {
        await loadDataOverview();
      }
      setBanner(summaryMsg, res.success ? "ok" : "error");
    } catch (err) {
      setBanner(`Data sync ${table} gagal: ${err.message}`, "error");
    }
  }

  async function downloadBackup(prefix) {
    const btn = document.getElementById(`dbs-bak-${prefix}-btn`);
    if (btn) btn.disabled = true;
    setBanner(`Menyiapkan backup SQL untuk ${prefix.toUpperCase()}...`);
    try {
      const structureOnly = Boolean(document.getElementById("dbs-bak-structure-chk")?.checked);
      const res = await fetch("/api/db-sync/backup", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ conn: readConn(prefix), include_data: !structureOnly, structure_only: structureOnly }),
      });
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.detail || `HTTP ${res.status}`);
      }
      const blob = await res.blob();
      const disp = res.headers.get("content-disposition") || "";
      let fname = `backup_${prefix}.sql`;
      const marker = 'filename="';
      const idx = disp.indexOf(marker);
      if (idx >= 0) {
        const end = disp.indexOf('"', idx + marker.length);
        if (end > idx + marker.length) fname = disp.slice(idx + marker.length, end);
      }
      const url = URL.createObjectURL(blob);
      const a = el("a", { href: url, download: fname });
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      const method = res.headers.get("x-backup-method") || "sql";
      setBanner(`Backup ${fname} selesai diunduh (${method}).`, "ok");
    } catch (err) {
      setBanner(`Backup ${prefix.toUpperCase()} gagal: ${err.message}`, "error");
    } finally {
      if (btn && dbs.status) btn.disabled = !dbs.status.enabled;
    }
  }

  function bindEventsOnce() {
    if (dbs.initialized) return;
    dbs.initialized = true;

    document.getElementById("dbs-src-load-btn")?.addEventListener("click", () => { void loadDatabases("src"); });
    document.getElementById("dbs-tgt-load-btn")?.addEventListener("click", () => { void loadDatabases("tgt"); });
    document.getElementById("dbs-compare-btn")?.addEventListener("click", () => { void runCompare(); });
    document.getElementById("dbs-exec-ddl-btn")?.addEventListener("click", () => { void executeSelectedDdl(); });
    document.getElementById("dbs-data-load-btn")?.addEventListener("click", () => { void loadDataOverview(); });
    document.getElementById("dbs-bak-src-btn")?.addEventListener("click", () => { void downloadBackup("src"); });
    document.getElementById("dbs-bak-tgt-btn")?.addEventListener("click", () => { void downloadBackup("tgt"); });
    document.getElementById("dbs-direction-sel")?.addEventListener("change", renderStatementsList);
    document.getElementById("dbs-search")?.addEventListener("input", () => {
      if (dbs.activeSubTab === "data") renderDataOverview();
      else renderCompareSubTab();
    });
    document.getElementById("dbs-detail-close-top")?.addEventListener("click", closeSqlModal);
    document.getElementById("dbs-detail-close-btn")?.addEventListener("click", closeSqlModal);

    document.querySelectorAll(".dbs-subtab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        dbs.activeSubTab = btn.dataset.dbsTab || "diff";
        document.querySelectorAll(".dbs-subtab-btn").forEach((b) => {
          const active = b === btn;
          b.classList.toggle("active", active);
          b.setAttribute("aria-selected", String(active));
        });
        renderCompareSubTab();
      });
    });
  }

  window.initDbSyncPage = async () => {
    bindEventsOnce();
    await refreshStatus();
  };
})();
