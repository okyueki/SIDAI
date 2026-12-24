# PRD — Authentication, RBAC & Audit Log (**SIDAI**)

- **Tanggal:** 2026-12-22
- **Status:** Draft untuk Review
- **Proyek:** **SIDAI** (*Siti Fatimah Dashboard IT*)
- **Penyimpanan:** SQLite WAL (`data/auth.db` / `/app/data/auth.db`) — **0 dependency eksternal baru**
- **Kesiapan Masa Depan:** Siap *drop-in* **Google Authenticator / TOTP 2FA (RFC 6238)** tanpa migrasi ulang arsitektur

---

## 1. Latar Belakang & Tujuan

Seiring bertambahnya modul sensitif di **SIDAI** (**DB Sync & Backup**, **Diagnostik & Config**, **Sync Manual**, **Uptime Monitor**, **Laporan WA**, dan **Analisa Log**), akses dashboard pada port `:5100` tidak boleh lagi hanya mengandalkan keamanan jaringan LAN.

### Tujuan (Goals)
1. **Autentikasi wajib** untuk seluruh halaman & endpoint API (kecuali `/health`, `/login`, `/setup`, dan aset statis login).
2. **RBAC sederhana & jelas** dengan **2 role**: `admin_it` dan `viewer`.
3. **Bootstrap aman tanpa *default hardcoded password*:** Setup Wizard di browser saat belum ada user (dengan fallback opsional env `MJKN_ADMIN_USER` / `MJKN_ADMIN_PASSWORD`).
4. **Siap Google Authenticator (TOTP 2FA) jangka panjang:** skema `users`, `sessions`, dan `mfa_recovery_codes` disiapkan sejak hari pertama agar fase 2 tinggal mengaktifkan verifikasi kode 6 digit offline (100% jalan di LAN tanpa internet).
5. **Jejak Audit (`audit_log`):** mencatat aktivitas penting (login, gagal login, ubah config, DB sync/backup, kelola user, trigger sync manual).

### Non-Tujuan (Out of Scope v1)
- Belum mengaktifkan QR enrollment / verifikasi TOTP 6 digit di v1 (disiapkan di skema & alur, diaktifkan di Fase 2).
- Tidak menggunakan OAuth eksternal (Google Sign-In cloud / SSO) agar tetap 100% mandiri di jaringan lokal RS.
- Tidak pindah ke PostgreSQL (SQLite WAL sangat cukup untuk 5–100 user IT & manajemen).

---

## 2. Role & Matriks Hak Akses (2 Role)

| Fitur / Endpoint | Publik | `viewer` (Manajemen) | `admin_it` (Tim IT) |
|---|:---:|:---:|:---:|
| `GET /health` (Docker healthcheck) | Ya | Ya | Ya |
| `GET /login`, `POST /api/auth/login` | Ya | Ya | Ya |
| `GET /setup`, `POST /api/auth/setup` *(hanya jika 0 user)* | Ya | — | — |
| `GET` Beranda, Analisa Log, Uptime, Data Antrean, Satu Sehat, Status | — | Ya | Ya |
| `GET /api/events` (SSE live log) | — | Ya | Ya |
| `POST /api/sync/trigger`, `PUT /api/config/services`, `POST/PUT/DELETE` Uptime | — | **403** | Ya |
| **DB Sync & Backup** (tulis/backup), **Laporan WA** (kirim), **Feedback Analisa Log** | — | **403** | Ya |
| Manajemen User & Audit Log (`/api/auth/users`, `/api/auth/audit`) | — | **403** | Ya |

---

## 3. Keamanan Kredensial, Sesi & Anti Brute-Force

1. **Password Hashing (`stdlib` — 0 dependency):**
   - `hashlib.scrypt` dengan random salt 16 byte per user (`n=2**14, r=8, p=1`), disimpan sebagai string berformat `scrypt$<salt_b64>$<hash_b64>`.
   - Verifikasi wajib memakai `hmac.compare_digest` (tahan *timing attack*).
   - Minimal panjang password: **8 karakter**.
2. **Server-Side Opaque Session:**
   - Token sesi dibuat dari `secrets.token_urlsafe(32)`; **hanya hash SHA-256** token yang disimpan di tabel `sessions` (jika file DB bocor, sesi aktif tidak bisa dipakai ulang).
   - Disimpan di cookie **`sidai_session`**: `HttpOnly`, `SameSite=Lax`, `Path=/`, dan `Secure` otomatis jika request memakai HTTPS / header `X-Forwarded-Proto: https`.
3. **Masa Berlaku & Idle Timeout:**
   - **Absolute TTL:** **24 jam** sejak login.
   - **Idle timeout:** **4 jam** tanpa aktivitas (`last_seen_at` diperbarui maksimal tiap 60 detik agar tidak sering menulis ke SQLite).
4. **Rate Limiting Brute-Force:**
   - Maksimal **5 kali gagal login dalam 60 detik** per kombinasi `(ip, username)` → return `HTTP 429` dengan pesan jelas & jeda cooldown.
5. **Kesiapan 2FA Google Authenticator (Fase 2 Drop-in):**
   - Kolom `totp_enabled` (`0/1`) dan `totp_secret_enc` sudah ada di tabel `users`.
   - Kolom `mfa_verified` (`0/1`) sudah ada di tabel `sessions`.
   - Saat v2 diaktifkan: jika `totp_enabled = 1`, `POST /api/auth/login` membuat sesi sementara dengan `mfa_verified = 0`, lalu UI meminta kode 6 digit ke `POST /api/auth/mfa/verify` sebelum menaikkan `mfa_verified = 1`.
   - Tidak ada satu pun endpoint yang harus ditulis ulang.

---

## 4. Skema Database (`data/auth.db`, SQLite WAL)

```sql
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL CHECK (role IN ('admin_it', 'viewer')),
    password_hash TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    totp_enabled INTEGER NOT NULL DEFAULT 0,
    totp_secret_enc TEXT NOT NULL DEFAULT '',
    last_login_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    mfa_verified INTEGER NOT NULL DEFAULT 1,
    ip_address TEXT NOT NULL DEFAULT '',
    user_agent TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_exp ON sessions(expires_at);

CREATE TABLE IF NOT EXISTS mfa_recovery_codes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    code_hash TEXT NOT NULL,
    used_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    user_id INTEGER,
    username TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    ip_address TEXT NOT NULL DEFAULT '',
    user_agent TEXT NOT NULL DEFAULT '',
    before_json TEXT NOT NULL DEFAULT '',
    after_json TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'ok'
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts DESC);
CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_log(action, ts DESC);
CREATE INDEX IF NOT EXISTS idx_audit_user ON audit_log(username, ts DESC);
```

- **Auto-prune:** sesi expired dibersihkan berkala; `audit_log` disimpan **180 hari** (tanpa endpoint edit/hapus — *append-only* agar tidak bisa dimanipulasi).
- **Redaksi Secret Otomatis:** field sensitif (`password`, `secret`, `token`, `api_key`, `user_key`, `cons_id`, `totp_secret`) selalu diganti `"***REDACTED***"` sebelum masuk `before_json` / `after_json`.
- **Event Wajib Masuk Audit Trail:**
  - `auth.setup`, `auth.login`, `auth.login_failed`, `auth.logout`, `auth.password_change`
  - `user.create`, `user.update`, `user.delete`, `user.reset_password`
  - `config.update` *(lengkap dengan diff before/after non-secret)*
  - `sync.manual_trigger`, `satusehat.manual_sync`, `orthanc.action`
  - `dbsync.write`, `dbsync.backup`
  - `uptime.create`, `uptime.update`, `uptime.delete`, `uptime.check_now`
  - `wareport.manual_send`, `wareport.settings_update`
  - `analytics.feedback`
- **1 koneksi SQLite persisten** (pola sama dengan `UptimeStateStore`, `WaStateStore`, dan `LogAnalyticsService`).

---

## 5. Kontrak API (`/api/auth/*`)

| Method | Endpoint | Akses | Fungsi |
|---|---|---|---|
| `GET` | `/api/auth/state` | Publik | `{ needs_setup: bool, authenticated: bool, user: {username, display_name, role} \| null }` |
| `POST` | `/api/auth/setup` | Publik *(hanya jika 0 user)* | Buat akun `admin_it` pertama & langsung login |
| `POST` | `/api/auth/login` | Publik *(rate limited)* | Verifikasi username/password, set cookie `sidai_session` (`mfa_required` reserved untuk v2) |
| `POST` | `/api/auth/logout` | Authenticated | Hapus sesi dari DB & clear cookie |
| `GET` | `/api/auth/me` | Authenticated | Profil user aktif |
| `POST` | `/api/auth/password` | Authenticated | Ubah password sendiri (wajib password lama) |
| `GET` | `/api/auth/users` | `admin_it` | Daftar semua user |
| `POST` | `/api/auth/users` | `admin_it` | Tambah user baru (`admin_it` / `viewer`) |
| `PATCH` | `/api/auth/users/{id}` | `admin_it` | Ubah role, `is_active`, atau reset password *(cegah menonaktifkan `admin_it` terakhir)* |
| `DELETE` | `/api/auth/users/{id}` | `admin_it` | Hapus user *(cegah hapus diri sendiri & `admin_it` terakhir)* |
| `GET` | `/api/auth/audit?user=&action=&status=&q=&limit=100` | `admin_it` | Pencarian & filter riwayat audit trail terbaru |
| `GET` | `/api/auth/audit/export?format=csv` | `admin_it` | Ekspor audit trail ke CSV untuk kebutuhan akreditasi/inspeksi RS |

---

## 6. Alur UX & Antarmuka (Selaras Tema Dark NOC & Light **SIDAI**)

1. **Halaman `/login` & `/setup` (First-Run):**
   - Tampil terpusat minimalis dengan logo mark **SIDAI**, sub-brand *Siti Fatimah Dashboard IT*, mendukung Dark NOC & Light Theme (`localStorage("sidai-theme")`).
   - Pesan error inline yang jelas (*"Username atau password salah"*, *"Terlalu banyak percobaan — coba lagi dalam 45 detik"*).
2. **Header Dashboard:**
   - Menampilkan badge user aktif (`nama · role`) + tombol **Logout** ringkas (dan opsi *Ganti Password*).
3. **Untuk `viewer`:**
   - Tombol aksi tulis/mutasi disembunyikan atau dinonaktifkan secara rapi, dan menu `Diagnostik & Config` / `DB Sync & Backup` disembunyikan dari sidebar (server tetap wajib menolak request mutasi dengan `403`).
4. **Manajemen User & Audit Trail (di dalam `Diagnostik & Config`):**
   - Tabel daftar user (`username`, `role`, `status`, `2FA: Belum Aktif`, `last_login`, aksi).
   - Modal tambah/edit user & panel **Audit Trail** dengan filter `user`, `action`, `status`, pencarian teks, modal lihat **diff before/after** (`config.update`), dan tombol **Ekspor CSV**.

---

## 7. Konfigurasi Opsional (`.env` / `config.json`)

- `MJKN_AUTH_ENABLED=true` (default `true`; bisa diset `false` sementara untuk debugging darurat lokal).
- `MJKN_ADMIN_USER` & `MJKN_ADMIN_PASSWORD` (opsional: otomatis membuat `admin_it` pertama jika tabel `users` masih kosong).
- `MJKN_AUTH_DB_PATH` (default `/app/data/auth.db` di Docker, `data/auth.db` lokal).

---

## 8. Rencana Implementasi Bertahap

1. **Fase 1 — Core Auth Store & Middleware:** `src/mobilejkn/auth/store.py` (`auth.db` WAL, `scrypt`, `sessions`, `audit_log`, rate limiter), `src/mobilejkn/web/auth_routes.py`, dan proteksi middleware global di `web/app.py` (dengan whitelist `/health`, `/login`, `/setup`).
2. **Fase 2 — UI Login / Setup Wizard & RBAC View:** halaman auth selaras tema Dark/Light **SIDAI**, badge user + logout di header, pembatasan tampilan `viewer`, serta panel Manajemen User & Audit Log.
3. **Fase 3 — Pengujian & Hardening:** unit & integration test lengkap (`pytest`) untuk setup wizard, login, logout, rate limit 429, idle/TTL expiry, RBAC 403 (`viewer` vs `admin_it`), dan pencegahan hapus admin terakhir.
4. **Fase 4 (Jangka Panjang — Google Authenticator / TOTP 2FA):** tambah `pyotp` + QR code SVG lokal, aktifkan endpoint `/api/auth/mfa/enroll` & `/api/auth/mfa/verify` di atas kolom `totp_enabled` / `mfa_verified` yang sudah tersedia.

---

## 9. Kriteria Keberhasilan

- Container baru tanpa user otomatis mengarahkan ke **Setup Wizard**, dan `/health` tetap merespons `200 OK` untuk Docker.
- Request tanpa login ke `/api/*` selalu ditolak `401 Unauthorized`.
- User `viewer` bisa memantau seluruh dashboard & SSE, tetapi semua aksi mutasi ditolak `403 Forbidden`.
- 5× gagal login beruntun memicu `429 Too Many Requests`.
- Skema database siap menerima Google Authenticator (TOTP) di masa depan tanpa perubahan breaking.
