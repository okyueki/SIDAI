(() => {
  "use strict";

  function esc(v) {
    return String(v ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  function toast(msg, kind) {
    if (typeof window.sidaiToast === "function") {
      window.sidaiToast(msg, kind || "info");
    }
  }

  function todayISO() {
    const d = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  }

  function thisMonthISO() {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
  }

  async function testConnection() {
    const box = document.getElementById("tkt-conn-status");
    if (box) box.textContent = "Menguji koneksi ke DB Ticketing...";
    try {
      const r = await fetch("/api/ticketing/test", { method: "POST", credentials: "same-origin" });
      const d = await r.json().catch(() => ({}));
      if (d.ok) {
        const msg = `Terhubung (${d.total_tickets || 0} tiket non-draft) • ${d.message || "OK"}`;
        if (box) box.textContent = msg;
        toast(msg, "success");
      } else {
        const msg = `Gagal: ${d.message || d.detail || "tidak dapat terhubung"}`;
        if (box) box.textContent = msg;
        toast(msg, "error");
      }
    } catch (err) {
      const msg = `Error: ${err.message || err}`;
      if (box) box.textContent = msg;
      toast(msg, "error");
    }
  }

  function renderMonthlyChart(host, rows) {
    if (!host) return;
    if (!rows.length) {
      host.innerHTML = `<span class="hint">Belum ada data bulan ini.</span>`;
      return;
    }
    const maxVal = Math.max(1, ...rows.map((r) => r.created || 0));
    const bars = rows
      .map((r) => {
        const pct = Math.round(((r.created || 0) / maxVal) * 100);
        const title = `${r.date}: ${r.created} dibuat (${r.open} terbuka, ${r.closed} tertutup)`;
        return `<div title="${esc(title)}" style="flex:1;min-width:8px;display:flex;flex-direction:column;align-items:center;gap:4px;">
          <div style="width:100%;height:120px;display:flex;align-items:flex-end;justify-content:center;">
            <div style="width:80%;height:${pct}%;min-height:${r.created > 0 ? 4 : 0}px;background:#29b6f6;border-radius:3px 3px 0 0;"></div>
          </div>
          <span class="hint mono" style="font-size:10px;">${r.day}</span>
        </div>`;
      })
      .join("");
    host.innerHTML = `<div style="display:flex;align-items:flex-end;gap:3px;padding:8px 0;overflow-x:auto;">${bars}</div>`;
  }

  function renderStaffRows(tbody, rows) {
    if (!tbody) return;
    tbody.innerHTML = rows.length
      ? rows
          .map(
            (r) =>
              `<tr>
                <td><strong>${esc(r.petugas)}</strong> <span class="hint mono">${esc(r.role || "")}</span></td>
                <td class="mono">${Number(r.total_tiket_disentuh || 0)}</td>
                <td class="mono">${Number(r.total_komentar || 0)}</td>
                <td class="mono">${Number(r.tiket_masih_terbuka || 0)}</td>
                <td class="mono">${Number(r.tiket_sudah_tertutup || 0)}</td>
                <td class="mono">${Number(r.total_komentar_resolusi || 0)}</td>
              </tr>`
          )
          .join("")
      : `<tr><td colspan="6" class="hint">Tidak ada aktivitas petugas pada periode ini.</td></tr>`;
  }

  async function loadDaily() {
    const dt = document.getElementById("tkt-date")?.value || todayISO();
    const st = document.getElementById("tkt-conn-status");
    const r = await fetch(`/api/ticketing/daily?date=${encodeURIComponent(dt)}`, { credentials: "same-origin" });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) {
      if (st) st.textContent = d.detail || "Gagal memuat laporan harian.";
      return toast(d.detail || "Gagal memuat laporan harian Ticketing.", "error");
    }
    const s = d.summary || {};
    document.getElementById("tkt-d-created").textContent = s.created_today ?? 0;
    document.getElementById("tkt-d-touched").textContent = s.touched_today ?? 0;
    document.getElementById("tkt-d-open").textContent = s.open_touched ?? 0;
    document.getElementById("tkt-d-closed").textContent = s.closed_touched ?? 0;

    const schedNote = document.getElementById("tkt-d-sched-note");
    if (schedNote) {
      schedNote.textContent = d.schedule_note
        ? d.schedule_note
        : `Terjadwal aktif: ${s.it_scheduled_active ?? 0} • Belum ada aktivitas: ${s.it_scheduled_idle ?? 0}`;
    }
    const schedBody = document.getElementById("tkt-d-sched-tbody");
    const sched = d.it_schedule || [];
    if (schedBody) {
      const badgeMap = {
        active: `<span class="pill pill-ok">Aktif</span>`,
        idle: `<span class="pill pill-err">Belum Ada Aktivitas</span>`,
        off_active: `<span class="pill pill-info">Libur (Aktif)</span>`,
        off: `<span class="pill pill-neutral">Libur</span>`,
      };
      schedBody.innerHTML = sched.length
        ? sched
            .map(
              (x) => `<tr>
                <td><strong>${esc(x.nama)}</strong><div class="hint">${esc(x.jbtn || "-")}</div></td>
                <td class="mono">${esc(x.shift)}</td>
                <td>${badgeMap[x.status_kerja] || esc(x.status_kerja)}</td>
                <td class="mono">${Number(x.tiket_disentuh || 0)}</td>
                <td class="mono">${Number(x.total_komentar || 0)}</td>
                <td class="mono">${Number(x.total_aktivitas || 0)}</td>
              </tr>`
            )
            .join("")
        : `<tr><td colspan="6" class="hint">${esc(d.schedule_note || "Tidak ada data pegawai departemen IT aktif.")}</td></tr>`;
    }

    renderStaffRows(document.getElementById("tkt-d-staff-tbody"), d.staff_summary || []);

    const tBody = document.getElementById("tkt-d-tickets-tbody");
    const tickets = d.tickets_active || [];
    if (tBody) {
      tBody.innerHTML = tickets.length
        ? tickets
            .map((t) => {
              const pill = Number(t.is_closed) === 1 ? "pill-ok" : "pill-warn";
              return `<tr>
                <td class="mono"><strong>${esc(t.ticket_number)}</strong></td>
                <td>${esc(t.judul_tiket)}<div class="hint">${esc(t.dep_id || "-")}</div></td>
                <td><span class="pill ${pill}">${esc(t.status_tiket)}</span></td>
                <td>${esc(t.petugas_utama || "-")}${t.kolaborator ? `<div class="hint">+ ${esc(t.kolaborator)}</div>` : ""}</td>
                <td style="white-space:pre-line;font-size:12px;">${esc(t.ringkasan_komentar_hari_ini || "-")}</td>
              </tr>`;
            })
            .join("")
        : `<tr><td colspan="5" class="hint">Tidak ada tiket aktif dikomentari pada ${esc(dt)}.</td></tr>`;
    }

    const aBody = document.getElementById("tkt-d-act-tbody");
    const acts = d.activities || [];
    if (aBody) {
      aBody.innerHTML = acts.length
        ? acts
            .map(
              (a) =>
                `<tr>
                  <td class="mono hint">${esc(a.waktu_aktivitas || "-")}</td>
                  <td class="mono">${esc(a.ticket_number)}</td>
                  <td>${esc(a.pelaku || "-")}</td>
                  <td class="mono">${esc(a.action || "-")}</td>
                  <td>${esc(a.description || "-")}</td>
                </tr>`
            )
            .join("")
        : `<tr><td colspan="5" class="hint">Tidak ada log aktivitas pada ${esc(dt)}.</td></tr>`;
    }
    if (st) st.textContent = `Laporan harian ${dt} dimuat (read-only).`;
  }

  async function loadMonthly() {
    const mv = document.getElementById("tkt-month")?.value || thisMonthISO();
    const [yStr, mStr] = mv.split("-");
    const year = Number(yStr);
    const month = Number(mStr);
    const st = document.getElementById("tkt-conn-status");
    const r = await fetch(`/api/ticketing/monthly?year=${year}&month=${month}`, { credentials: "same-origin" });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) {
      if (st) st.textContent = d.detail || "Gagal memuat laporan bulanan.";
      return toast(d.detail || "Gagal memuat laporan bulanan Ticketing.", "error");
    }
    const s = d.summary || {};
    document.getElementById("tkt-m-total").textContent = s.total_created ?? 0;
    document.getElementById("tkt-m-open").textContent = s.open ?? 0;
    document.getElementById("tkt-m-closed").textContent = s.closed ?? 0;
    document.getElementById("tkt-m-resolved").textContent = s.resolved ?? 0;

    const days = d.daily_breakdown || [];
    renderMonthlyChart(document.getElementById("tkt-m-chart"), days);
    const dBody = document.getElementById("tkt-m-days-tbody");
    if (dBody) {
      dBody.innerHTML = days
        .filter((x) => x.created > 0)
        .map(
          (x) =>
            `<tr>
              <td class="mono">${esc(x.date)}</td>
              <td class="mono"><strong>${x.created}</strong></td>
              <td class="mono">${x.open}</td>
              <td class="mono">${x.closed}</td>
              <td class="mono">${x.resolved}</td>
            </tr>`
        )
        .join("") || `<tr><td colspan="5" class="hint">Tidak ada tiket baru pada bulan ${esc(mv)}.</td></tr>`;
    }
    renderStaffRows(document.getElementById("tkt-m-staff-tbody"), d.staff_summary || []);
    if (st) st.textContent = `Laporan bulanan ${mv} dimuat (read-only).`;
  }

  async function loadWaGroups() {
    const sel = document.getElementById("tkt-wa-group");
    const st = document.getElementById("tkt-conn-status");
    if (st) st.textContent = "Memuat daftar grup dari Evolution WA...";
    try {
      const r = await fetch("/api/ticketing/wa/groups", { credentials: "same-origin" });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) {
        if (st) st.textContent = d.detail || "Gagal memuat grup WA.";
        return toast(d.detail || "Gagal memuat grup WA.", "error");
      }
      if (sel) {
        const groups = d.groups || [];
        sel.innerHTML = `<option value="">-- Pilih Grup (${esc(d.instance || "WA")}) --</option>` +
          groups.map((g) => `<option value="${esc(g.jid)}"${g.jid === d.default_group_jid ? " selected" : ""}>${esc(g.subject)} (${g.size || 0}) — ${esc(g.jid)}</option>`).join("");
        if (sel.value && st) {
          st.textContent = `JID grup terpilih: ${sel.value}`;
        }
      }
      const msg = `${(d.groups || []).length} grup dimuat dari instance ${d.instance || "-"}.`;
      if (st) st.textContent = msg;
      toast(msg, "success");
    } catch (err) {
      toast(`Error: ${err.message || err}`, "error");
    }
  }

  async function sendDailyWa() {
    const dt = document.getElementById("tkt-date")?.value || todayISO();
    const gid = document.getElementById("tkt-wa-group")?.value || "";
    if (!window.confirm(`Kirim laporan harian ticketing tanggal ${dt} ke grup WA?`)) return;
    const r = await fetch("/api/ticketing/wa/send", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({ date: dt, group_jid: gid }),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) return toast(d.detail || "Gagal mengirim laporan WA.", "error");
    toast(`Laporan harian terkirim ke grup via ${d.instance || "WA"}.`, "success");
  }

  function wire() {
    const dtInp = document.getElementById("tkt-date");
    const mInp = document.getElementById("tkt-month");
    if (dtInp && !dtInp.value) dtInp.value = todayISO();
    if (mInp && !mInp.value) mInp.value = thisMonthISO();

    document.getElementById("tkt-test-btn")?.addEventListener("click", testConnection);
    document.getElementById("diag-ticketing-btn")?.addEventListener("click", testConnection);
    document.getElementById("tkt-load-daily-btn")?.addEventListener("click", loadDaily);
    document.getElementById("tkt-load-monthly-btn")?.addEventListener("click", loadMonthly);
    document.getElementById("tkt-wa-groups-btn")?.addEventListener("click", loadWaGroups);
    document.getElementById("tkt-wa-group")?.addEventListener("change", (ev) => {
      const st = document.getElementById("tkt-conn-status");
      if (st && ev.target.value) st.textContent = `JID grup (copy ke config.json → wa_group_jid): ${ev.target.value}`;
    });
    document.getElementById("tkt-wa-send-btn")?.addEventListener("click", sendDailyWa);

    document.querySelectorAll("[data-tkt-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const key = btn.dataset.tktTab;
        document.querySelectorAll("[data-tkt-tab]").forEach((b) => b.classList.toggle("active", b === btn));
        document.querySelectorAll(".tkt-panel").forEach((p) => {
          p.hidden = p.dataset.tktPanel !== key;
        });
        if (key === "monthly") loadMonthly();
        else loadDaily();
      });
    });

    document.querySelector('.nav-btn[data-page="ticketing"]')?.addEventListener("click", () => {
      const isMonthly = document.querySelector('[data-tkt-tab="monthly"]')?.classList.contains("active");
      if (isMonthly) loadMonthly();
      else loadDaily();
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", wire);
  } else {
    wire();
  }
})();
