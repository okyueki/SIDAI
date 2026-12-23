/* SIDAI Auth, RBAC View Guard, User Management & Audit Trail UI */
(function () {
  "use strict";

  let currentUser = null;
  let authEnabled = true;
  const auditDiffs = new Map();

  function esc(val) {
    return String(val == null ? "" : val)
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function toast(msg, kind) {
    if (typeof window.sidaiToast === "function") {
      window.sidaiToast(msg, kind || "info");
    }
  }

  // Intercept 401 responses globally to bounce expired sessions back to /login.
  const origFetch = window.fetch.bind(window);
  window.fetch = async function (input, init) {
    const resp = await origFetch(input, init);
    const urlStr = typeof input === "string" ? input : (input && input.url) || "";
    if (
      resp.status === 401 &&
      authEnabled &&
      !urlStr.includes("/api/auth/login") &&
      !urlStr.includes("/api/auth/setup") &&
      !urlStr.includes("/api/auth/state")
    ) {
      window.location.replace("/login");
    } else if (resp.status === 403 && authEnabled) {
      resp
        .clone()
        .json()
        .then((d) => toast(d.detail || "Akses ditolak — khusus Tim IT (admin_it).", "error"))
        .catch(() => toast("Akses ditolak — khusus Tim IT (admin_it).", "error"));
    }
    return resp;
  };

  function applyRoleRestrictions(user) {
    const isAdmin = !authEnabled || (user && user.role === "admin_it");
    document.body.dataset.authRole = user ? user.role : "";
    if (!isAdmin) {
      document.querySelectorAll('.nav-btn[data-page="dbsync"], .nav-btn[data-page="diagnostics"]').forEach((el) => {
        el.hidden = true;
      });
      document.querySelectorAll(".auth-admin-only").forEach((el) => {
        el.hidden = true;
      });
    }
  }

  function renderHeaderUser(user) {
    const pills = document.querySelector("#app-header .pills");
    if (!pills) return;
    let wrap = document.getElementById("sidai-user-menu");
    if (!wrap) {
      wrap = document.createElement("div");
      wrap.id = "sidai-user-menu";
      wrap.className = "sidai-user-menu";
      pills.appendChild(wrap);
    }
    if (!authEnabled) {
      wrap.innerHTML = `<span class="pill pill-neutral" title="Autentikasi dimatikan (MJKN_AUTH_ENABLED=false)">Auth: Off</span>`;
      return;
    }
    if (!user) return;
    const roleLabel = user.role === "admin_it" ? "Admin IT" : "Viewer";
    wrap.innerHTML = `
      <button id="sidai-pw-open-btn" class="sidai-user-pill" type="button" title="Ubah Password (${esc(user.username)})">
        <span class="sidai-user-name">${esc(user.display_name || user.username)}</span>
        <span class="sidai-user-role ${user.role === "admin_it" ? "is-admin" : "is-viewer"}">${roleLabel}</span>
      </button>
      <button id="sidai-logout-btn" class="btn btn-sm sidai-logout-btn" type="button" title="Keluar dari SIDAI">Keluar</button>
    `;
    document.getElementById("sidai-logout-btn").addEventListener("click", async () => {
      try {
        await fetch("/api/auth/logout", { method: "POST", credentials: "same-origin" });
      } finally {
        window.location.replace("/login");
      }
    });
    document.getElementById("sidai-pw-open-btn").addEventListener("click", () => {
      const modal = document.getElementById("auth-pw-modal");
      if (modal) modal.classList.remove("hidden");
    });
  }

  async function loadUsers() {
    const tbody = document.getElementById("auth-users-tbody");
    if (!tbody) return;
    const resp = await fetch("/api/auth/users", { credentials: "same-origin" });
    if (!resp.ok) {
      tbody.innerHTML = `<tr><td colspan="6" class="hint">Tidak dapat memuat daftar user.</td></tr>`;
      return;
    }
    const data = await resp.json();
    const users = data.users || [];
    if (!users.length) {
      tbody.innerHTML = `<tr><td colspan="6" class="hint">Belum ada user.</td></tr>`;
      return;
    }
    tbody.innerHTML = users
      .map((u) => {
        const activePill = u.is_active
          ? `<span class="pill pill-ok">Aktif</span>`
          : `<span class="pill pill-warn">Pending / Nonaktif</span>`;
        const rolePill =
          u.role === "admin_it"
            ? `<span class="pill pill-info">admin_it</span>`
            : `<span class="pill pill-neutral">viewer</span>`;
        const mfaText = u.totp_enabled ? "Aktif" : "Belum Aktif";
        const lastLogin = u.last_login_at ? u.last_login_at.replace("T", " ").replace("Z", "") : "-";
        const isSelf = currentUser && currentUser.id === u.id;
        return `
          <tr>
            <td class="mono"><strong>${esc(u.username)}</strong><div class="hint">${esc(u.display_name)}</div></td>
            <td>${rolePill}</td>
            <td>${activePill}</td>
            <td class="hint">${mfaText}</td>
            <td class="mono hint">${esc(lastLogin)}</td>
            <td>
              <div style="display:flex;gap:6px;flex-wrap:wrap;">
                <button class="btn btn-sm" type="button" data-auth-toggle="${u.id}" data-active="${u.is_active ? "1" : "0"}" ${isSelf ? "disabled" : ""}>${u.is_active ? "Nonaktifkan" : "Setujui / Aktifkan"}</button>
                <button class="btn btn-sm" type="button" data-auth-reset="${u.id}" data-username="${esc(u.username)}">Reset PW</button>
                <button class="btn btn-sm" type="button" data-auth-del="${u.id}" data-username="${esc(u.username)}" ${isSelf ? "disabled" : ""}>Hapus</button>
              </div>
            </td>
          </tr>
        `;
      })
      .join("");

    tbody.querySelectorAll("[data-auth-toggle]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const uid = btn.dataset.authToggle;
        const nextActive = btn.dataset.active !== "1";
        const r = await fetch(`/api/auth/users/${uid}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ is_active: nextActive }),
        });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) return toast(d.detail || "Gagal mengubah status user.", "error");
        toast("Status user diperbarui.", "success");
        loadUsers();
        loadAudit();
      });
    });

    tbody.querySelectorAll("[data-auth-reset]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const newPw = window.prompt(`Password baru untuk '${btn.dataset.username}' (minimal 8 karakter):`);
        if (!newPw) return;
        const r = await fetch(`/api/auth/users/${btn.dataset.authReset}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ password: newPw }),
        });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) return toast(d.detail || "Gagal reset password.", "error");
        toast(`Password '${btn.dataset.username}' berhasil direset.`, "success");
        loadAudit();
      });
    });

    tbody.querySelectorAll("[data-auth-del]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!window.confirm(`Hapus user '${btn.dataset.username}'?`)) return;
        const r = await fetch(`/api/auth/users/${btn.dataset.authDel}`, { method: "DELETE" });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) return toast(d.detail || "Gagal menghapus user.", "error");
        toast(`User '${btn.dataset.username}' dihapus.`, "success");
        loadUsers();
        loadAudit();
      });
    });
  }

  async function loadAudit() {
    const tbody = document.getElementById("auth-audit-tbody");
    if (!tbody) return;
    const q = (document.getElementById("auth-audit-q")?.value || "").trim();
    const status = (document.getElementById("auth-audit-status")?.value || "").trim();
    const params = new URLSearchParams({ limit: "100" });
    if (q) params.set("q", q);
    if (status) params.set("status", status);
    const resp = await fetch(`/api/auth/audit?${params.toString()}`, { credentials: "same-origin" });
    if (!resp.ok) {
      tbody.innerHTML = `<tr><td colspan="6" class="hint">Tidak dapat memuat audit trail.</td></tr>`;
      return;
    }
    const data = await resp.json();
    const items = data.items || [];
    if (!items.length) {
      tbody.innerHTML = `<tr><td colspan="6" class="hint">Belum ada catatan audit.</td></tr>`;
      return;
    }
    auditDiffs.clear();
    tbody.innerHTML = items
      .map((row) => {
        const ts = (row.ts || "").replace("T", " ").replace("Z", "");
        const stPill =
          row.status === "ok"
            ? `<span class="pill pill-ok">ok</span>`
            : row.status === "failed"
              ? `<span class="pill pill-err">failed</span>`
              : `<span class="pill pill-warn">${esc(row.status)}</span>`;
        const hasDiff = Boolean(row.before_json || row.after_json);
        if (hasDiff) {
          auditDiffs.set(String(row.id), {
            action: row.action,
            before: row.before_json,
            after: row.after_json,
          });
        }
        const diffBtn = hasDiff
          ? `<button class="btn btn-sm" type="button" data-audit-diff-id="${row.id}">Diff</button>`
          : "";
        return `
          <tr>
            <td class="mono hint" style="white-space:nowrap;">${esc(ts)}</td>
            <td><strong>${esc(row.username || "-")}</strong><div class="hint">${esc(row.role || "-")}</div></td>
            <td class="mono">${esc(row.action)}</td>
            <td>${esc(row.target || "-")}<div class="hint">${esc(row.detail || "")}</div></td>
            <td class="mono hint">${esc(row.ip_address || "-")}</td>
            <td>${stPill} ${diffBtn}</td>
          </tr>
        `;
      })
      .join("");

    tbody.querySelectorAll("[data-audit-diff-id]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const payload = auditDiffs.get(btn.dataset.auditDiffId || "");
        if (!payload) return;
        const detail = `BEFORE:\n${payload.before || "(kosong)"}\n\nAFTER:\n${payload.after || "(kosong)"}`;
        window.alert(`Diff Audit: ${payload.action}\n\n${detail}`);
      });
    });
  }

  function wirePanelEvents() {
    const createForm = document.getElementById("auth-create-user-form");
    if (createForm) {
      createForm.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const username = document.getElementById("auth-new-username").value.trim();
        const displayName = document.getElementById("auth-new-display").value.trim();
        const role = document.getElementById("auth-new-role").value;
        const password = document.getElementById("auth-new-password").value;
        const r = await fetch("/api/auth/users", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ username, display_name: displayName, role, password }),
        });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) return toast(d.detail || "Gagal menambah user.", "error");
        createForm.reset();
        toast(`User '${username}' berhasil ditambahkan.`, "success");
        loadUsers();
        loadAudit();
      });
    }

    document.getElementById("auth-audit-refresh-btn")?.addEventListener("click", loadAudit);
    document.getElementById("auth-audit-q")?.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") loadAudit();
    });
    document.getElementById("auth-audit-status")?.addEventListener("change", loadAudit);
    document.getElementById("auth-audit-export-btn")?.addEventListener("click", () => {
      const q = (document.getElementById("auth-audit-q")?.value || "").trim();
      const status = (document.getElementById("auth-audit-status")?.value || "").trim();
      const params = new URLSearchParams({ format: "csv" });
      if (q) params.set("q", q);
      if (status) params.set("status", status);
      window.open(`/api/auth/audit/export?${params.toString()}`, "_blank", "noopener,noreferrer");
    });

    const pwModal = document.getElementById("auth-pw-modal");
    const closePw = () => pwModal && pwModal.classList.add("hidden");
    document.getElementById("auth-pw-close-top")?.addEventListener("click", closePw);
    document.getElementById("auth-pw-close-btn")?.addEventListener("click", closePw);
    document.getElementById("auth-pw-form")?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const oldPassword = document.getElementById("auth-old-pw").value;
      const newPassword = document.getElementById("auth-new-pw").value;
      const r = await fetch("/api/auth/password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ old_password: oldPassword, new_password: newPassword }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) return toast(d.detail || "Gagal mengubah password.", "error");
      document.getElementById("auth-pw-form").reset();
      closePw();
      toast("Password berhasil diperbarui.", "success");
    });

    // Lazy-load Users & Audit Trail when opening Diagnostik & Config.
    document.querySelector('.nav-btn[data-page="diagnostics"]')?.addEventListener("click", () => {
      if (currentUser && currentUser.role === "admin_it") {
        loadUsers();
        loadAudit();
      }
    });
  }

  async function init() {
    wirePanelEvents();
    try {
      const resp = await origFetch("/api/auth/state", { credentials: "same-origin" });
      if (!resp.ok) return;
      const state = await resp.json();
      authEnabled = state.auth_enabled !== false;
      if (authEnabled && state.needs_setup) {
        window.location.replace("/setup");
        return;
      }
      if (authEnabled && !state.authenticated) {
        window.location.replace("/login");
        return;
      }
      currentUser = state.user || null;
      window.SIDAI_USER = currentUser;
      applyRoleRestrictions(currentUser);
      renderHeaderUser(currentUser);
      if (currentUser && currentUser.role === "admin_it" && document.getElementById("page-diagnostics")?.classList.contains("active")) {
        loadUsers();
        loadAudit();
      }
    } catch (_e) {}
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
