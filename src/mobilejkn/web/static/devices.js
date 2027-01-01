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
        const hostNote = d.display_label && d.hostname && d.display_label !== d.hostname
          ? ` &bull; ${esc(d.hostname)}`
          : "";
        return `
          <button type="button" class="dev-row ${isSel ? "active" : ""}" data-dev-id="${d.id}">
            <div class="dev-row-top">
              <span class="dev-dot ${d.online ? "is-on" : "is-off"}"></span>
              <strong class="dev-row-name">${esc(d.display_label)}</strong>
              ${critBadge} ${conflictBadge}
            </div>
            <div class="dev-row-meta mono">${esc(d.room || "-")}${hostNote}</div>
            <div class="dev-row-meta mono">${esc(d.ip_address || "-")} &bull; ${esc(d.mac_address || "-")}</div>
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

  function fmtShortTime(iso) {
    if (!iso) return "";
    const s = String(iso);
    return s.length >= 16 ? s.slice(11, 16) : s;
  }

  function renderLineChartSvg(hostId, points, series, opts) {
    const host = document.getElementById(hostId);
    if (!host) return;
    if (!points || !points.length) {
      host.innerHTML = `<p class="hint" style="padding:14px;text-align:center;margin:0;">Menunggu sampel metrik...</p>`;
      return;
    }
    const W = 620;
    const H = opts && opts.height ? opts.height : 125;
    const padL = 36;
    const padR = 10;
    const padT = 10;
    const padB = 20;
    const iw = W - padL - padR;
    const ih = H - padT - padB;
    let maxVal = opts && opts.fixedMax ? opts.fixedMax : 0;
    if (!maxVal) {
      for (const s of series) {
        for (const p of points) {
          const v = Number(p[s.key]) || 0;
          if (v > maxVal) maxVal = v;
        }
      }
      maxVal = maxVal <= 0 ? 1 : maxVal * 1.18;
    }
    const xAt = (i) => (points.length === 1 ? padL + iw / 2 : padL + (i / (points.length - 1)) * iw);
    const yAt = (v) => padT + ih - (Math.max(0, Math.min(maxVal, Number(v) || 0)) / maxVal) * ih;
    const grid = [0, 0.5, 1]
      .map((frac) => {
        const val = maxVal * frac;
        const y = yAt(val).toFixed(1);
        const lbl = val >= 10 ? val.toFixed(0) : val.toFixed(1);
        return `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" class="dev-svg-grid"/><text x="${padL - 5}" y="${Number(y) + 3}" class="dev-svg-lbl" text-anchor="end">${lbl}</text>`;
      })
      .join("");
    const xFirst = `<text x="${padL}" y="${H - 4}" class="dev-svg-lbl" text-anchor="start">${esc(fmtShortTime(points[0].ts))}</text>`;
    const xLast = points.length > 1
      ? `<text x="${W - padR}" y="${H - 4}" class="dev-svg-lbl" text-anchor="end">${esc(fmtShortTime(points[points.length - 1].ts))}</text>`
      : "";
    const defs = series
      .map((s, idx) => `<linearGradient id="${esc(hostId)}-g${idx}" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="${s.color}" stop-opacity="0.26"/><stop offset="100%" stop-color="${s.color}" stop-opacity="0.01"/></linearGradient>`)
      .join("");
    const paths = series
      .map((s, idx) => {
        const dLine = points.map((p, i) => `${i === 0 ? "M" : "L"}${xAt(i).toFixed(1)},${yAt(p[s.key]).toFixed(1)}`).join(" ");
        const dash = s.dash ? ` stroke-dasharray="${s.dash}"` : "";
        const baseY = (padT + ih).toFixed(1);
        const area = points.length > 1 && !s.dash
          ? `<path d="${dLine} L${xAt(points.length - 1).toFixed(1)},${baseY} L${xAt(0).toFixed(1)},${baseY} Z" fill="url(#${esc(hostId)}-g${idx})"/>`
          : "";
        const lastX = xAt(points.length - 1).toFixed(1);
        const lastY = yAt(points[points.length - 1][s.key]).toFixed(1);
        return `${area}<path d="${dLine}" fill="none" stroke="${s.color}" stroke-width="2"${dash}/><circle cx="${lastX}" cy="${lastY}" r="2.8" fill="${s.color}"/>`;
      })
      .join("");
    const legend = series
      .map((s) => `<span><i style="background:${s.color}"></i>${esc(s.label)}</span>`)
      .join("");
    host.innerHTML = `<svg viewBox="0 0 ${W} ${H}" class="dev-svg" style="height:${H}px"><defs>${defs}</defs>${grid}${xFirst}${xLast}${paths}</svg><div class="dev-chart-legend">${legend}</div>`;
  }

  function renderGauge(label, value, unit, maxVal, color) {
    const num = Math.max(0, Number(value) || 0);
    const pct = Math.max(0, Math.min(1, num / maxVal));
    const r = 30;
    const c = 2 * Math.PI * r;
    const off = c * (1 - pct);
    const disp = unit === "%" ? num.toFixed(0) : num.toFixed(1);
    return `
      <div class="dev-gauge">
        <span class="dev-gauge-lbl">${esc(label)}</span>
        <svg viewBox="0 0 80 80" width="82" height="82" aria-label="${esc(label)} ${disp}${esc(unit)}">
          <circle cx="40" cy="40" r="${r}" fill="none" stroke="rgba(148,163,184,0.18)" stroke-width="7"/>
          <circle cx="40" cy="40" r="${r}" fill="none" stroke="${color}" stroke-width="7" stroke-linecap="round"
            stroke-dasharray="${c.toFixed(1)}" stroke-dashoffset="${off.toFixed(1)}" transform="rotate(-90 40 40)"/>
          <text x="40" y="42" text-anchor="middle" class="dev-gauge-val">${disp}</text>
          <text x="40" y="54" text-anchor="middle" class="dev-gauge-unit">${esc(unit)}</text>
        </svg>
      </div>
    `;
  }

  function renderOrvisMetrics(d, points) {
    const kpiHost = document.getElementById("dev-orv-kpis");
    if (kpiHost) {
      const kpis = [
        ["CPU USAGE", d.cpu_percent, "%", "is-ok"],
        ["MEMORY USAGE", d.ram_percent, "%", "is-purple"],
        ["TRAFFIC IN", d.net_in_mbps || 0, "Mbps", "is-info"],
        ["LATENCY", d.latency_ms || 0, "ms", "is-ok"],
        ["JITTER", d.jitter_ms || 0, "ms", "is-warn"],
        ["PACKET LOSS", d.packet_loss_percent || 0, "%", (d.packet_loss_percent || 0) > 0 ? "is-err" : "is-ok"],
        ["UPTIME", Math.floor((d.uptime_seconds || 0) / 3600), "j", "is-info"],
        ["ERROR RATE", d.net_err_rate || 0, "/s", (d.net_err_rate || 0) > 0 ? "is-err" : "is-ok"],
      ];
      kpiHost.innerHTML = kpis
        .map(([lbl, val, unit, cls]) => `<div class="dev-okpi ${cls}"><span>${esc(lbl)}</span><strong class="mono">${esc(val)} <small>${esc(unit)}</small></strong></div>`)
        .join("");
    }
    renderLineChartSvg("dev-chart-cpumem", points, [
      { key: "cpu_percent", label: "CPU %", color: "#29b6f6" },
      { key: "ram_percent", label: "Memory %", color: "#a78bfa" },
    ], { fixedMax: 100 });
    renderLineChartSvg("dev-chart-net", points, [
      { key: "net_in_mbps", label: "Inbound (Mbps)", color: "#22c55e" },
      { key: "net_out_mbps", label: "Outbound (Mbps)", color: "#f59e0b" },
    ], {});
    renderLineChartSvg("dev-chart-diskswap", points, [
      { key: "disk_percent", label: "Disk %", color: "#f59e0b" },
      { key: "swap_percent", label: "Swap %", color: "#38bdf8", dash: "4 3" },
    ], { fixedMax: 100, height: 110 });
    renderLineChartSvg("dev-chart-latency", points, [
      { key: "latency_ms", label: "Latency (ms)", color: "#29b6f6" },
    ], { height: 110 });
    renderLineChartSvg("dev-chart-jitter", points, [
      { key: "jitter_ms", label: "Jitter (ms)", color: "#f59e0b" },
    ], { height: 110 });
    renderLineChartSvg("dev-chart-loss", points, [
      { key: "packet_loss_percent", label: "Packet Loss %", color: "#ff5c5c" },
    ], { fixedMax: 100, height: 110 });

    const gHost = document.getElementById("dev-gauges");
    if (gHost) {
      const lat = d.latency_ms || 0;
      const latColor = lat > 100 ? "#ff5c5c" : lat > 50 ? "#f59e0b" : "#29b6f6";
      gHost.innerHTML = [
        renderGauge("CPU", d.cpu_percent, "%", 100, d.cpu_percent >= 85 ? "#ff5c5c" : "#22c55e"),
        renderGauge("MEMORY", d.ram_percent, "%", 100, "#a78bfa"),
        renderGauge("DISK", d.disk_percent, "%", 100, d.disk_percent >= 90 ? "#ff5c5c" : "#f59e0b"),
        renderGauge("LATENCY", lat, "ms", Math.max(50, lat * 1.5), latColor),
      ].join("");
    }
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

    const sensorsObj = d.sensors || {};
    const sensors = sensorsObj.readings || [];
    const srcMap = { lhm: "LHM", ohm: "OHM", acpi: "ACPI" };
    const srcBadge = sensorsObj.source
      ? `<div class="hint" style="margin-bottom:6px;">Sumber sensor: <span class="pill ${sensorsObj.source === "acpi" ? "pill-warn" : "pill-ok"}">${esc(srcMap[sensorsObj.source] || sensorsObj.source.toUpperCase())}</span></div>`
      : "";
    document.getElementById("dev-sensor-list").innerHTML = sensors.length
      ? srcBadge + sensors.map((r) => {
          if (r.kind === "fan") {
            const rpm = Number(r.rpm || 0);
            const warn = rpm === 0 ? ` <span class="pill pill-err">FAN MATI</span>` : "";
            return `<div class="dev-kv"><strong>${esc(r.name)}</strong> <span class="mono">${rpm} RPM</span>${warn}</div>`;
          }
          const temp = Number(r.temperature_c || 0);
          const hot = temp >= 85 ? ` <span class="pill pill-err">PANAS</span>` : temp >= 75 ? ` <span class="pill pill-warn">HANGAT</span>` : "";
          return `<div class="dev-kv"><strong>${esc(r.name)}</strong> <span class="mono">${temp} &deg;C</span>${hot}</div>`;
        }).join("")
      : `<span class="hint">${esc(sensorsObj.note || "Sensor suhu tidak didukung / kosong.")}</span>`;

    const susp = d.suspicious_processes || [];
    const canKill = !window.SIDAI_USER || window.SIDAI_USER.role === "admin_it";
    document.getElementById("dev-susp-list").innerHTML = susp.length
      ? susp
          .map((p) => {
            const killBtn = canKill
              ? `<button class="btn btn-sm dev-kill-btn" type="button" data-kill-pid="${Number(p.pid)}" data-kill-exe="${esc(p.exe || "")}">Kill</button>`
              : "";
            return `<div class="dev-kv" style="justify-content:space-between;"><div><strong class="mono">${esc(p.exe)} (PID ${Number(p.pid)})</strong> <span class="hint">${esc((p.reasons || []).join(", "))}</span></div>${killBtn}</div>`;
          })
          .join("")
      : `<span class="hint">Tidak ada proses mencurigakan terdeteksi.</span>`;

    document.getElementById("dev-susp-list").querySelectorAll("[data-kill-pid]").forEach((btn) => {
      btn.addEventListener("click", () => killProcess(Number(btn.dataset.killPid), btn.dataset.killExe || ""));
    });

    if (mResp.ok) {
      const mData = await mResp.json();
      renderOrvisMetrics(d, mData.metrics || []);
    }

    if (cResp.ok) {
      const cData = await cResp.json();
      const cmds = cData.commands || [];
      const cmdHost = document.getElementById("dev-cmd-list");
      cmdHost.innerHTML = cmds.length
        ? cmds
            .map((c) => {
              const stClass = c.status === "completed" ? "pill-ok" : c.status === "failed" || c.status === "expired" ? "pill-err" : "pill-warn";
              let preview = "";
              if (c.result && c.type === "capture_desktop" && c.result.width) {
                preview = `<div class="hint mono">Snapshot JPEG ${c.result.width}&times;${c.result.height} (${Math.round((c.result.size_bytes || 0) / 1024)} KB)</div>`;
              } else if (c.result && c.type === "list_processes" && Array.isArray(c.result.processes)) {
                const procs = c.result.processes;
                const rows = procs.map((p) => {
                  const killBtn = canKill
                    ? `<button class="btn btn-sm dev-kill-btn" type="button" data-kill-pid="${Number(p.pid)}" data-kill-exe="${esc(p.exe || "")}">Kill</button>`
                    : "";
                  const cpuTxt = p.cpu_percent ? `${Number(p.cpu_percent).toFixed(1)}%` : "-";
                  const memTxt = p.memory_mb ? `${Number(p.memory_mb).toFixed(1)} MB` : "-";
                  const hay = `${p.pid} ${p.exe || ""} ${p.user || ""}`.toLowerCase();
                  return `<tr data-proc-hay="${esc(hay)}"><td class="mono">${Number(p.pid)}</td><td class="mono"><strong>${esc(p.exe || "-")}</strong></td><td class="mono hint">${cpuTxt}</td><td class="mono hint">${memTxt}</td><td class="hint">${esc(p.user || "-")}</td><td>${killBtn}</td></tr>`;
                }).join("");
                preview = `<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:8px;flex-wrap:wrap;"><input type="text" class="dev-proc-filter" placeholder="Cari proses (nama exe, PID, user)..." aria-label="Filter daftar proses" style="flex:1;min-width:180px;"><span class="hint mono">${procs.length} proses</span></div><div class="table-wrap small-table" style="margin-top:6px;max-height:380px;overflow:auto;"><table><thead><tr><th scope="col">PID</th><th scope="col">Nama Exe</th><th scope="col">CPU</th><th scope="col">RAM</th><th scope="col">User</th><th scope="col">Aksi</th></tr></thead><tbody>${rows}</tbody></table></div>`;
              } else if (c.result) {
                preview = `<pre class="dev-cmd-pre">${esc(JSON.stringify(c.result, null, 2).slice(0, 1200))}</pre>`;
              }
              return `<div class="dev-cmd-item"><div style="display:flex;justify-content:space-between;gap:8px;"><strong class="mono">#${c.id} ${esc(c.type)}</strong><span class="pill ${stClass}">${esc(c.status)}</span></div><div class="hint mono">${esc(fmtTime(c.created_at))} ${c.error_message ? " • " + esc(c.error_message) : ""}</div>${preview}</div>`;
            })
            .join("")
        : `<span class="hint">Belum ada riwayat command.</span>`;
      cmdHost.querySelectorAll("[data-kill-pid]").forEach((btn) => {
        btn.addEventListener("click", () => killProcess(Number(btn.dataset.killPid), btn.dataset.killExe || ""));
      });
      cmdHost.querySelectorAll(".dev-proc-filter").forEach((inp) => {
        inp.addEventListener("input", () => {
          const q = inp.value.trim().toLowerCase();
          const tbl = inp.closest(".dev-cmd-item")?.querySelector("tbody");
          if (!tbl) return;
          tbl.querySelectorAll("tr").forEach((tr) => {
            tr.hidden = Boolean(q && !(tr.dataset.procHay || "").includes(q));
          });
        });
      });
    }
  }

  async function killProcess(pid, exe) {
    if (!selectedId || !pid || pid <= 0) return;
    const label = exe ? `${exe} (PID ${pid})` : `PID ${pid}`;
    if (!window.confirm(`Hentikan paksa proses ${label}?\nAksi ini tercatat di Audit Trail.`)) return;
    const r = await fetch(`/api/devices/${selectedId}/commands`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ type: "kill_pid", payload: { pid, exe } }),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) return toast(data.detail || "Gagal mengirim command kill_pid.", "error");
    toast(`Perintah kill_pid dikirim untuk ${label}.`, "success");
    loadDetail(selectedId, true);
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

    document.getElementById("dev-restart-btn")?.addEventListener("click", async () => {
      if (!selectedId) return;
      const dev = devices.find((d) => d.id === selectedId);
      const name = dev ? dev.display_label || dev.hostname : `PC #${selectedId}`;
      if (!window.confirm(`Restart jarak jauh ${name} sekarang?\nKomputer akan restart dalam 10 detik. Aksi ini tercatat di Audit Trail.`)) return;
      const r = await fetch(`/api/devices/${selectedId}/commands`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ type: "restart_pc", payload: {} }),
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) return toast(data.detail || "Gagal mengirim perintah restart_pc.", "error");
      toast(`Perintah restart dikirim ke ${name} (countdown 10 detik).`, "success");
      loadDetail(selectedId, true);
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

    // Zero-disk MJPEG live screen stream (ala Radmin): 0% CPU when modal is closed.
    const scrModal = document.getElementById("dev-screen-modal");
    const scrImg = document.getElementById("dev-screen-img");
    const scrStatus = document.getElementById("dev-screen-status");
    const scrMeta = document.getElementById("dev-screen-meta");
    const scrLive = document.getElementById("dev-screen-live");
    const scrDl = document.getElementById("dev-screen-dl");

    const closeScreen = () => {
      if (scrImg) {
        scrImg.src = "";
        scrImg.hidden = true;
      }
      scrModal?.classList.add("hidden");
    };
    const openScreenStream = () => {
      if (!selectedId || scrModal?.classList.contains("hidden")) return;
      scrStatus.hidden = false;
      scrStatus.textContent = "Menghubungkan stream langsung ke layar PC (tanpa simpan di server)...";
      scrImg.hidden = true;
      if (scrDl) scrDl.hidden = true;
      scrMeta.textContent = "Menunggu frame pertama dari agent (maks. 10 detik)...";
      scrImg.onload = () => {
        scrStatus.hidden = true;
        scrImg.hidden = false;
        scrMeta.textContent = `Live MJPEG • ${scrImg.naturalWidth || "-"}x${scrImg.naturalHeight || "-"} • RAM only`;
      };
      scrImg.onerror = () => {
        scrMeta.textContent = "Stream terputus atau gagal memuat.";
      };
      scrImg.src = `/api/devices/${selectedId}/screen.mjpeg?t=${Date.now()}`;
    };

    document.getElementById("dev-screen-btn")?.addEventListener("click", () => {
      if (!selectedId) return;
      const dev = devices.find((d) => d.id === selectedId);
      document.getElementById("dev-screen-title").textContent = `Lihat Layar — ${dev ? dev.display_label : selectedId}`;
      if (scrLive) scrLive.checked = true;
      scrModal?.classList.remove("hidden");
      openScreenStream();
    });
    document.getElementById("dev-screen-snap-btn")?.addEventListener("click", openScreenStream);
    scrLive?.addEventListener("change", () => {
      if (scrLive.checked) openScreenStream();
      else if (scrImg) scrImg.src = "";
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
