/* SIDAI Perangkat PC (Go Windows Agent / sidai-service) UI */
(function () {
  "use strict";

  let devices = [];
  let selectedId = null;
  let activeFilter = "all";
  let refreshTimer = null;

  function esc(val) {
    return String(val == null ? "" : val)
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  async function copyText(text, okMsg) {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        return toast(okMsg, "success");
      }
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
      toast(okMsg, "success");
    } catch (_err) {
      toast("Gagal menyalin otomatis — silakan salin manual.", "error");
    }
  }

  function toast(msg, kind) {
    if (typeof window.sidaiToast === "function") {
      window.sidaiToast(msg, kind || "info");
    }
  }

  function fmtUptime(sec) {
    const s = Math.max(0, Number(sec) || 0);
    const d = Math.floor(s / 86400);
    const h = Math.floor((s % 86400) / 3600);
    const m = Math.floor((s % 3600) / 60);
    if (d > 0) return `${d}h ${h}j ${m}m`;
    if (h > 0) return `${h}j ${m}m`;
    return `${m}m`;
  }

  function fmtTime(iso) {
    if (!iso) return "-";
    return String(iso).replace("T", " ").replace("Z", "");
  }

  function barClass(pct) {
    const n = Number(pct) || 0;
    if (n >= 90) return "is-err";
    if (n >= 75) return "is-warn";
    return "is-ok";
  }

  function isPageActive() {
    const sec = document.getElementById("page-devices");
    return Boolean(sec && sec.classList.contains("active"));
  }

  async function loadOverviewAndList() {
    const q = (document.getElementById("dev-search")?.value || "").trim();
    const params = new URLSearchParams();
    if (q) params.set("q", q);
    if (activeFilter === "critical") {
      params.set("critical", "1");
    } else if (activeFilter !== "all") {
      params.set("status", activeFilter);
    }

    const [ovResp, listResp] = await Promise.all([
      fetch("/api/devices/overview", { credentials: "same-origin" }),
      fetch(`/api/devices?${params.toString()}`, { credentials: "same-origin" }),
    ]);

    if (ovResp.ok) {
      const ov = await ovResp.json();
      const set = (id, v) => {
        const el = document.getElementById(id);
        if (el) el.textContent = v;
      };
      set("dev-kpi-total", String(ov.total || 0));
      set("dev-kpi-online", String(ov.online || 0));
      set("dev-kpi-offline", String(ov.offline || 0));
      set("dev-kpi-offline-sub", `${ov.critical_offline || 0} kritis`);
      set("dev-kpi-disk", String(ov.disk_warn || 0));
      set("dev-revoked-cnt", ov.revoked ? `(${ov.revoked})` : "");
      const dot = document.querySelector('[data-nav-dot="devices"]');
      if (dot) {
        dot.classList.toggle("is-err", (ov.critical_offline || 0) > 0);
        dot.classList.toggle("is-ok", (ov.total || 0) > 0 && (ov.critical_offline || 0) === 0);
      }
    }

    if (listResp.ok) {
      const data = await listResp.json();
      devices = data.devices || [];
      renderList();
      if (selectedId && devices.some((d) => d.id === selectedId)) {
        // Keep current detail panel refreshed silently when polling.
        loadDetail(selectedId, true);
      }
    }
  }

  function renderList() {
    const wrap = document.getElementById("dev-list");
    if (!wrap) return;
    if (!devices.length) {
      wrap.innerHTML = `<p class="hint" style="padding:14px;">Tidak ada perangkat sesuai filter. Arahkan <code>sidai-service.exe</code> ke <code>/api/agent/register</code>.</p>`;
      return;
    }
    wrap.innerHTML = devices
      .map((d) => {
        const isSel = d.id === selectedId;
        const critBadge = d.is_critical ? `<span class="pill pill-err" style="font-size:10px;">KRITIS</span>` : "";
        const conflictBadge = d.identity_conflict ? `<span class="pill pill-warn" style="font-size:10px;">KONFLIK</span>` : "";
        return `
          <button type="button" class="dev-row ${isSel ? "active" : ""}" data-dev-id="${d.id}">
            <div class="dev-row-top">
              <span class="dev-dot ${d.online ? "is-on" : "is-off"}"></span>
              <strong class="dev-row-name">${esc(d.display_label)}</strong>
              ${critBadge} ${conflictBadge}
            </div>
            <div class="dev-row-meta mono">${esc(d.room || "-")} &bull; ${esc(d.ip_address || "-")}</div>
            <div class="dev-bars">
              <span title="CPU ${d.cpu_percent}%">CPU <i class="dev-bar"><b class="${barClass(d.cpu_percent)}" style="width:${Math.min(100, d.cpu_percent)}%"></b></i></span>
              <span title="RAM ${d.ram_percent}%">RAM <i class="dev-bar"><b class="${barClass(d.ram_percent)}" style="width:${Math.min(100, d.ram_percent)}%"></b></i></span>
              <span title="Disk ${d.disk_percent}%">DSK <i class="dev-bar"><b class="${barClass(d.disk_percent)}" style="width:${Math.min(100, d.disk_percent)}%"></b></i></span>
            </div>
            <div class="dev-row-seen mono">Terlihat: ${esc(fmtTime(d.last_seen_at))}</div>
          </button>
        `;
      })
      .join("");

    wrap.querySelectorAll("[data-dev-id]").forEach((btn) => {
      btn.addEventListener("click", () => {
        selectedId = Number(btn.dataset.devId);
        renderList();
        loadDetail(selectedId, false);
      });
    });
  }

  function renderMetricsSvg(points) {
    const host = document.getElementById("dev-metrics-chart");
    if (!host) return;
    if (!points || !points.length) {
      host.innerHTML = `<p class="hint" style="padding:18px;text-align:center;">Belum ada histori metrik untuk rentang ini.</p>`;
      return;
    }
    const W = 640;
    const H = 160;
    const padL = 32;
    const padR = 10;
    const padT = 12;
    const padB = 22;
    const iw = W - padL - padR;
    const ih = H - padT - padB;
    const xAt = (i) => (points.length === 1 ? padL + iw / 2 : padL + (i / (points.length - 1)) * iw);
    const yAt = (v) => padT + ih - (Math.max(0, Math.min(100, Number(v) || 0)) / 100) * ih;
    const linePath = (key) => points.map((p, i) => `${i === 0 ? "M" : "L"}${xAt(i).toFixed(1)},${yAt(p[key]).toFixed(1)}`).join(" ");
    const grid = [0, 50, 100]
      .map((val) => {
        const y = yAt(val).toFixed(1);
        return `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" class="dev-svg-grid"/><text x="${padL - 5}" y="${Number(y) + 3}" class="dev-svg-lbl" text-anchor="end">${val}</text>`;
      })
      .join("");
    host.innerHTML = `
      <svg viewBox="0 0 ${W} ${H}" class="dev-svg" role="img" aria-label="Grafik CPU, RAM, Disk">
        ${grid}
        <path d="${linePath("cpu_percent")}" fill="none" stroke="#29b6f6" stroke-width="2"/>
        <path d="${linePath("ram_percent")}" fill="none" stroke="#a78bfa" stroke-width="2"/>
        <path d="${linePath("disk_percent")}" fill="none" stroke="#f59e0b" stroke-width="1.8" stroke-dasharray="4 3"/>
      </svg>
      <div class="dev-chart-legend">
        <span><i style="background:#29b6f6"></i>CPU</span>
        <span><i style="background:#a78bfa"></i>RAM</span>
        <span><i style="background:#f59e0b"></i>Disk</span>
      </div>
    `;
  }

  async function loadDetail(id, silent) {
    const emptyEl = document.getElementById("dev-detail-empty");
    const bodyEl = document.getElementById("dev-detail-body");
    const hours = Number(document.getElementById("dev-metrics-hours")?.value || 24);
    const [dResp, mResp, cResp] = await Promise.all([
      fetch(`/api/devices/${id}`, { credentials: "same-origin" }),
      fetch(`/api/devices/${id}/metrics?hours=${hours}`, { credentials: "same-origin" }),
      fetch(`/api/devices/${id}/commands?limit=15`, { credentials: "same-origin" }),
    ]);
    if (!dResp.ok) return;
    const d = (await dResp.json()).device;
    if (!d) return;
    if (emptyEl) emptyEl.hidden = true;
    if (bodyEl) bodyEl.hidden = false;

    document.getElementById("dev-detail-title").textContent = d.display_label || d.hostname;
    document.getElementById("dev-detail-sub").textContent = `${d.hostname || "-"} • ${d.ip_address || "-"} • ${d.mac_address || "-"} • Inventaris: ${fmtTime(d.inventory_updated_at)}`;

    const badges = [];
    if (d.revoked_at) badges.push(`<span class="pill pill-err">Dicabut</span>`);
    else badges.push(`<span class="pill ${d.online ? "pill-ok" : "pill-err"}">${d.online ? "Online" : "Offline"}</span>`);
    if (d.is_critical) badges.push(`<span class="pill pill-err">KRITIS</span>`);
    if (d.identity_conflict) badges.push(`<span class="pill pill-warn">Konflik Identitas</span>`);
    document.getElementById("dev-detail-badges").innerHTML = badges.join(" ");
    const revokeBtn = document.getElementById("dev-revoke-btn");
    const restoreBtn = document.getElementById("dev-restore-btn");
    if (revokeBtn) revokeBtn.hidden = Boolean(d.revoked_at);
    if (restoreBtn) restoreBtn.hidden = !d.revoked_at;

    const hw = d.hardware || {};
    document.getElementById("dev-hw-grid").innerHTML = [
      ["OS", `${hw.os || "-"} ${hw.os_version || ""}`],
      ["CPU / Core", `${hw.cpu_model || "-"} (${hw.cpu_cores || "-"})`],
      ["RAM Total", hw.ram_total_mb ? `${(hw.ram_total_mb / 1024).toFixed(1)} GB` : "-"],
      ["Disk", `${d.disk_percent}% (${hw.disk_total_gb || "-"} GB)`],
      ["Uptime", fmtUptime(d.uptime_seconds)],
      ["Motherboard / BIOS", `${hw.motherboard || "-"} / ${hw.bios || "-"}`],
      ["Serial", hw.serial_number || "-"],
      ["User / Agent", `${hw.username || "-"} • v${d.agent_version || "-"}`],
    ]
      .map(([k, v]) => `<div class="dev-info-item"><span>${esc(k)}</span><strong class="mono">${esc(v)}</strong></div>`)
      .join("");

    if (!silent) {
      document.getElementById("dev-edit-label").value = d.display_label || "";
      document.getElementById("dev-edit-room").value = d.room || "";
      document.getElementById("dev-edit-critical").checked = Boolean(d.is_critical);
    }

    const sw = d.critical_software || [];
    document.getElementById("dev-sw-list").innerHTML = sw.length
      ? sw.map((s) => `<div class="dev-kv"><strong>${esc(s.name || s.id)}</strong> <span class="pill ${s.status === "ok" || s.status === "running" ? "pill-ok" : "pill-warn"}">${esc(s.status || "-")}</span> <span class="hint">${esc(s.detail || "")}</span></div>`).join("")
      : `<span class="hint">Tidak ada data software kritis.</span>`;

    const usb = d.usb || {};
    const usbDevs = usb.devices || [];
    document.getElementById("dev-usb-list").innerHTML = `
      <div class="hint" style="margin-bottom:6px;">Port terpakai: <strong>${usb.ports_used || 0}/${usb.ports_total || 0}</strong> &bull; Printer: <strong>${usb.printer_count || 0}</strong> &bull; Removable: <strong>${usb.removable_storage_count || 0}</strong></div>
      ${usbDevs.map((u) => `<div class="dev-kv"><strong>${esc(u.name)}</strong> <span class="hint mono">${esc(u.kind || "-")}</span></div>`).join("") || `<span class="hint">Tidak ada perangkat USB tercatat.</span>`}
    `;

    const sensors = (d.sensors || {}).readings || [];
    document.getElementById("dev-sensor-list").innerHTML = sensors.length
      ? sensors.map((r) => `<div class="dev-kv"><strong>${esc(r.name)}</strong> <span class="mono">${r.temperature_c} &deg;C</span></div>`).join("")
      : `<span class="hint">${esc((d.sensors || {}).note || "Sensor suhu tidak didukung / kosong.")}</span>`;

    const susp = d.suspicious_processes || [];
    document.getElementById("dev-susp-list").innerHTML = susp.length
      ? susp.map((p) => `<div class="dev-kv"><strong class="mono">${esc(p.exe)} (PID ${p.pid})</strong> <span class="hint">${esc((p.reasons || []).join(", "))}</span></div>`).join("")
      : `<span class="hint">Tidak ada proses mencurigakan terdeteksi.</span>`;

    if (mResp.ok) {
      const mData = await mResp.json();
      renderMetricsSvg(mData.metrics || []);
    }

    if (cResp.ok) {
      const cData = await cResp.json();
      const cmds = cData.commands || [];
      document.getElementById("dev-cmd-list").innerHTML = cmds.length
        ? cmds
            .map((c) => {
              const stClass = c.status === "completed" ? "pill-ok" : c.status === "failed" || c.status === "expired" ? "pill-err" : "pill-warn";
              const preview = c.result && c.type !== "capture_desktop"
                ? `<pre class="dev-cmd-pre">${esc(JSON.stringify(c.result, null, 2).slice(0, 1200))}</pre>`
                : c.result && c.type === "capture_desktop" && c.result.width
                  ? `<div class="hint mono">Snapshot JPEG ${c.result.width}&times;${c.result.height} (${Math.round((c.result.size_bytes || 0) / 1024)} KB)</div>`
                  : "";
              return `<div class="dev-cmd-item"><div style="display:flex;justify-content:space-between;gap:8px;"><strong class="mono">#${c.id} ${esc(c.type)}</strong><span class="pill ${stClass}">${esc(c.status)}</span></div><div class="hint mono">${esc(fmtTime(c.created_at))} ${c.error_message ? " • " + esc(c.error_message) : ""}</div>${preview}</div>`;
            })
            .join("")
        : `<span class="hint">Belum ada riwayat command.</span>`;
    }
  }

  function wireEvents() {
    document.querySelectorAll("[data-dev-filter]").forEach((btn) => {
      btn.addEventListener("click", () => {
        activeFilter = btn.dataset.devFilter || "all";
        document.querySelectorAll("[data-dev-filter]").forEach((b) => b.classList.toggle("active", b === btn));
        loadOverviewAndList();
      });
    });

    document.querySelectorAll("[data-dev-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const key = btn.dataset.devTab;
        document.querySelectorAll("[data-dev-tab]").forEach((b) => b.classList.toggle("active", b === btn));
        document.querySelectorAll(".dev-tab-panel").forEach((p) => {
          p.hidden = p.dataset.devPanel !== key;
        });
      });
    });

    document.getElementById("dev-search")?.addEventListener("input", () => {
      loadOverviewAndList();
    });
    document.getElementById("dev-refresh-btn")?.addEventListener("click", () => loadOverviewAndList());
    document.getElementById("dev-metrics-hours")?.addEventListener("change", () => {
      if (selectedId) loadDetail(selectedId, true);
    });

    const obModal = document.getElementById("dev-onboard-modal");
    const closeOb = () => obModal && obModal.classList.add("hidden");
    const fillOb = (d) => {
      document.getElementById("dev-ob-server").value = d.server_url || "";
      document.getElementById("dev-ob-key").value = d.enrollment_key || "";
      document.getElementById("dev-ob-ps").value = d.ps_command || "";
      document.getElementById("dev-ob-source").textContent = d.source === "env" ? "(env)" : "(auto)";
      document.getElementById("dev-ob-rotate-key").disabled = d.source === "env";
      const binEl = document.getElementById("dev-ob-bin-status");
      if (binEl) {
        binEl.textContent = d.binary_available ? "• binary siap (SHA-256 aktif)" : "• binary belum ada di data/agent/";
      }
    };
    document.getElementById("dev-onboard-btn")?.addEventListener("click", async () => {
      const r = await fetch("/api/devices/onboarding", { credentials: "same-origin" });
      if (!r.ok) return toast("Tidak dapat memuat info onboarding (khusus Admin IT).", "error");
      fillOb(await r.json());
      obModal?.classList.remove("hidden");
    });
    document.getElementById("dev-onboard-close-top")?.addEventListener("click", closeOb);
    document.getElementById("dev-onboard-close-btn")?.addEventListener("click", closeOb);
    document.getElementById("dev-ob-toggle-key")?.addEventListener("click", (ev) => {
      const inp = document.getElementById("dev-ob-key");
      const show = inp.type === "password";
      inp.type = show ? "text" : "password";
      ev.currentTarget.textContent = show ? "Sembunyi" : "Lihat";
    });
    document.getElementById("dev-ob-copy-key")?.addEventListener("click", () => {
      copyText(document.getElementById("dev-ob-key").value || "", "Enrollment key disalin.");
    });
    document.getElementById("dev-ob-copy-ps")?.addEventListener("click", () => {
      copyText(document.getElementById("dev-ob-ps").value || "", "Perintah PowerShell disalin.");
    });
    document.getElementById("dev-ob-rotate-key")?.addEventListener("click", async () => {
      if (!window.confirm("Rotasi enrollment key? PC baru wajib memakai key yang baru (PC lama tetap aman).")) return;
      const r = await fetch("/api/devices/onboarding/rotate", { method: "POST", credentials: "same-origin" });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) return toast(d.detail || "Gagal merotasi key.", "error");
      document.getElementById("dev-ob-key").value = d.enrollment_key || "";
      const srv = document.getElementById("dev-ob-server").value || "";
      const safeUrl = `${srv}/agent/install.ps1?key=${d.enrollment_key || ""}`.replaceAll("'", "''");
      document.getElementById("dev-ob-ps").value = `irm '${safeUrl}' | iex`;
      toast("Enrollment key berhasil dirotasi.", "success");
    });

    document.getElementById("dev-edit-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (!selectedId) return;
      const r = await fetch(`/api/devices/${selectedId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          display_label: document.getElementById("dev-edit-label").value.trim(),
          room: document.getElementById("dev-edit-room").value.trim(),
          is_critical: document.getElementById("dev-edit-critical").checked,
        }),
      });
      if (!r.ok) return toast("Gagal menyimpan pengaturan perangkat.", "error");
      toast("Perangkat berhasil diperbarui.", "success");
      loadOverviewAndList();
    });

    document.getElementById("dev-revoke-btn")?.addEventListener("click", async () => {
      if (!selectedId) return;
      if (!window.confirm("Cabut akses perangkat ini? Agent tidak akan bisa mengirim heartbeat lagi (bisa dipulihkan di tab Dicabut).")) return;
      const r = await fetch(`/api/devices/${selectedId}`, { method: "DELETE" });
      if (!r.ok) return toast("Gagal mencabut akses perangkat.", "error");
      selectedId = null;
      document.getElementById("dev-detail-body").hidden = true;
      document.getElementById("dev-detail-empty").hidden = false;
      toast("Akses perangkat dicabut.", "success");
      loadOverviewAndList();
    });

    document.getElementById("dev-restore-btn")?.addEventListener("click", async () => {
      if (!selectedId) return;
      const r = await fetch(`/api/devices/${selectedId}/restore`, { method: "POST" });
      if (!r.ok) return toast("Gagal memulihkan perangkat.", "error");
      toast("Perangkat dipulihkan. Agent akan kembali Online pada heartbeat berikutnya.", "success");
      loadOverviewAndList();
    });

    document.getElementById("dev-hard-del-btn")?.addEventListener("click", async () => {
      if (!selectedId) return;
      if (!window.confirm("Hapus PERMANEN perangkat ini beserta seluruh riwayat metrik & command?")) return;
      const r = await fetch(`/api/devices/${selectedId}?hard=true`, { method: "DELETE" });
      if (!r.ok) return toast("Gagal menghapus permanen perangkat.", "error");
      selectedId = null;
      document.getElementById("dev-detail-body").hidden = true;
      document.getElementById("dev-detail-empty").hidden = false;
      toast("Perangkat dihapus permanen.", "success");
      loadOverviewAndList();
    });

    document.getElementById("dev-run-procs-btn")?.addEventListener("click", async () => {
      if (!selectedId) return;
      const r = await fetch(`/api/devices/${selectedId}/commands`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ type: "list_processes", payload: {} }),
      });
      if (!r.ok) return toast("Gagal menjadwalkan list_processes.", "error");
      toast("Command list_processes dikirim ke antrean agent.", "success");
      loadDetail(selectedId, true);
    });

    // On-demand lightweight desktop snapshot / live view (0% CPU when modal closed).
    const scrModal = document.getElementById("dev-screen-modal");
    const scrImg = document.getElementById("dev-screen-img");
    const scrStatus = document.getElementById("dev-screen-status");
    const scrMeta = document.getElementById("dev-screen-meta");
    const scrLive = document.getElementById("dev-screen-live");
    const scrDl = document.getElementById("dev-screen-dl");
    let scrPollTimer = null;
    let scrLiveTimer = null;
    let scrBusy = false;

    const stopScreenTimers = () => {
      if (scrPollTimer) { clearInterval(scrPollTimer); scrPollTimer = null; }
      if (scrLiveTimer) { clearTimeout(scrLiveTimer); scrLiveTimer = null; }
      scrBusy = false;
    };
    const closeScreen = () => {
      stopScreenTimers();
      if (scrLive) scrLive.checked = false;
      scrModal?.classList.add("hidden");
    };
    const requestScreenCapture = async () => {
      if (!selectedId || scrBusy || scrModal?.classList.contains("hidden")) return;
      scrBusy = true;
      scrMeta.textContent = "Mengirim permintaan capture_desktop ke agent...";
      const r = await fetch(`/api/devices/${selectedId}/commands`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ type: "capture_desktop", payload: {} }),
      });
      if (!r.ok) {
        scrBusy = false;
        scrMeta.textContent = "Gagal mengirim permintaan capture_desktop.";
        return;
      }
      const cmdId = (await r.json()).command.id;
      let tries = 0;
      if (scrPollTimer) clearInterval(scrPollTimer);
      scrPollTimer = setInterval(async () => {
        tries += 1;
        if (scrModal?.classList.contains("hidden") || tries > 22) {
          stopScreenTimers();
          if (tries > 22) scrMeta.textContent = "Timeout menunggu snapshot dari agent (>44 detik).";
          return;
        }
        const cr = await fetch(`/api/devices/${selectedId}/commands?limit=10`, { credentials: "same-origin" });
        if (!cr.ok) return;
        const found = ((await cr.json()).commands || []).find((c) => c.id === cmdId);
        if (!found) return;
        if (found.status === "completed" && found.result && found.result.image_base64) {
          clearInterval(scrPollTimer);
          scrPollTimer = null;
          scrBusy = false;
          const src = `data:image/jpeg;base64,${found.result.image_base64}`;
          scrImg.src = src;
          scrImg.hidden = false;
          scrStatus.hidden = true;
          scrDl.href = src;
          scrDl.download = `screen-pc-${selectedId}.jpg`;
          scrDl.hidden = false;
          const kb = Math.round((found.result.size_bytes || 0) / 1024);
          scrMeta.textContent = `${found.result.width || "-"}x${found.result.height || "-"} • ${kb} KB • ${fmtTime(found.completed_at)}`;
          if (scrLive?.checked && !scrModal?.classList.contains("hidden")) {
            scrLiveTimer = setTimeout(requestScreenCapture, 3000);
          }
        } else if (found.status === "failed" || found.status === "expired") {
          stopScreenTimers();
          scrMeta.textContent = `Gagal: ${found.error_message || found.status}`;
        }
      }, 2000);
    };

    document.getElementById("dev-screen-btn")?.addEventListener("click", () => {
      if (!selectedId) return;
      const dev = devices.find((d) => d.id === selectedId);
      document.getElementById("dev-screen-title").textContent = `Lihat Layar — ${dev ? dev.display_label : selectedId}`;
      scrImg.hidden = true;
      scrStatus.hidden = false;
      scrDl.hidden = true;
      scrModal?.classList.remove("hidden");
      requestScreenCapture();
    });
    document.getElementById("dev-screen-snap-btn")?.addEventListener("click", requestScreenCapture);
    scrLive?.addEventListener("change", () => {
      if (scrLive.checked && !scrBusy) requestScreenCapture();
      else if (!scrLive.checked && scrLiveTimer) { clearTimeout(scrLiveTimer); scrLiveTimer = null; }
    });
    document.getElementById("dev-screen-close-top")?.addEventListener("click", closeScreen);
    document.getElementById("dev-screen-close-btn")?.addEventListener("click", closeScreen);

    document.querySelector('.nav-btn[data-page="devices"]')?.addEventListener("click", () => {
      loadOverviewAndList();
      if (!refreshTimer) {
        refreshTimer = setInterval(() => {
          if (isPageActive()) loadOverviewAndList();
        }, 15000);
      }
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", wireEvents);
  } else {
    wireEvents();
  }
})();
