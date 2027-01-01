# PRD — Integrasi Go Windows Agent (`sidai-service`) ke **SIDAI Docker**

- **Tanggal:** 2026-12-23
- **Status:** Final v0.2 (Terverifikasi terhadap `client.go` & `collector.go`)
- **Proyek:** **SIDAI** (*Siti Fatimah Dashboard IT*) + [`sidai-service`](file:///c:/Project/Python/Service_SIMRS_MJKN-Docker/sidai-service) (`rs-agent` Go)
- **Strategi Migrasi:** Pindah penuh dari Laravel PortalSifast ke **FastAPI receiver di dalam container Docker SIDAI**

### Penamaan (wajib diikuti, termasuk oleh AI coding assistant)

| Nama | Artinya |
|---|---|
| `sidai-service` | Repo / folder kode sumber agent Go |
| `rs-agent.exe` | Binary hasil build dari repo tersebut, dipasang di PC klien |
| SIDAI | Server penerima + dashboard (Python/FastAPI di Docker) |

- `sidai-service` dan `rs-agent.exe` adalah **satu program yang sama**. Jangan membuat proyek agent baru.
- **Jangan mengganti nama** binary (`rs-agent.exe`), Windows service (`PortalSifastAgent`), folder, atau path instalasi di v1.
- Agent berjalan native di Windows, **bukan** di dalam Docker.
- **Zero-change Go agent di v1:** tidak ada modifikasi kode Go untuk integrasi dasar; cukup mengganti URL `server` pada config agent.

---

## 1. Latar Belakang & Tujuan

Go agent (`rs-agent`) sebelumnya mengirim telemetri ke portal Laravel. Dengan pusat kendali IT pindah ke **SIDAI (Docker Compose)**, monitoring server/integrasi dan **~100 PC klien rumah sakit** (poli, kasir, loket, radiologi, farmasi) disatukan dalam **1 dashboard & 1 deployment**.

### Tujuan
1. **Receiver 100% kompatibel dengan agent Go yang ada** (cukup ganti URL `server`).
2. **Inventaris & health PC klien:** CPU, RAM, disk (`disk_percent` tunggal dari `C:\` / `/`), uptime, IP/MAC, OS, motherboard/BIOS, software kritis, USB, sensor suhu, proses mencurigakan.
3. **Remote command bertahap:** v1 hanya `list_processes`. `kill_process` dan `screenshot_capture` ditahan sampai **Auth/RBAC (`admin_it`) + Audit Trail** aktif.
4. **Alert Telegram ringan:** fokus pada **PC kritis offline `> 5 menit`** dalam jam operasional (tanpa spam). **Alert disk dimatikan secara default** di v1 agar ringan dan tidak memerlukan perubahan kode Go (`collector.go`).
5. **Penyimpanan ringan:** SQLite WAL (`data/agents.db`), agregasi 1 menit, histori 7 hari + auto-prune.

### Estimasi Beban (±100 PC)
- Heartbeat: 100 PC ÷ 10 detik = **~10 req/detik** (sangat ringan untuk FastAPI).
- Histori `device_metrics` (agregat 1 menit, 7 hari): `100 × 10.080` = **±1.008.000 baris** (~50–80 MB) — nyaman untuk SQLite WAL.
- Penulisan `device_metrics`: rata-rata **~1,67 insert/detik**.

### Di Luar Scope v1
- `kill_process` dan `screenshot_capture`.
- Alert disk per-drive (`disks_json`) dan perubahan kode `collector.go`.
- Remote desktop interaktif (pakai AnyDesk / RustDesk self-hosted).
- PostgreSQL.

### Kriteria Sukses
- Jumlah PC target: **±100 PC** (rollout bertahap).
- Pilot 1 PC selama 7 hari: tanpa alert palsu, data inventaris sesuai kondisi fisik, tanpa error receiver.
- Alert offline kritis tiba ≤ 7 menit setelah PC mati dalam jam operasional.

---

## 2. Kontrak API Agent (terverifikasi dari `internal/api/client.go`)

| Method | Endpoint | Auth | Fungsi |
|---|---|---|---|
| `POST` | `/api/agent/register` | `enrollment_key` (di body JSON) | Daftarkan perangkat, simpan inventaris, kembalikan `device_id`, `uuid`, `api_key` unik |
| `POST` | `/api/agent/heartbeat` | `Authorization: Bearer <api_key>` | Simpan metrik & inventaris terbaru, update `last_seen_at`, kembalikan `pending_commands` |
| `POST` | `/api/agent/commands/result` | `Authorization: Bearer <api_key>` | Terima hasil command (`command_id` di body JSON, **bukan** di URL) |

### Skema Request & Respons

#### `POST /api/agent/register`
- **Request:**
  ```json
  {
    "enrollment_key": "...",
    "uuid": "...",
    "hostname": "...",
    "computer_name": "...",
    "ip_address": "...",
    "mac_address": "...",
    "agent_version": "...",
    "hardware": {
      "os": "windows",
      "os_version": "...",
      "architecture": "amd64",
      "cpu_model": "...",
      "cpu_cores": 8,
      "ram_total_mb": 16384,
      "disk_total_gb": 512,
      "manufacturer": "...",
      "model": "...",
      "serial_number": "...",
      "motherboard": "...",
      "bios": "...",
      "boot_time": "2026-12-23T01:00:00Z",
      "timezone": "WIB",
      "domain": "...",
      "username": "..."
    },
    "critical_software": [{ "id": "...", "name": "...", "status": "...", "detail": "..." }],
    "usb": {
      "ports_total": 8, "ports_used": 3, "ports_empty": 5,
      "removable_storage_count": 0, "has_removable_storage": false,
      "printer_count": 1, "estimated": true, "note": "...",
      "devices": [{ "name": "...", "kind": "...", "device_id": "..." }]
    },
    "sensors": {
      "supported": false, "note": "...",
      "readings": [{ "name": "...", "temperature_c": 45.0 }]
    },
    "suspicious_processes": [{ "pid": 1234, "exe": "...", "reasons": ["..."], "path": "...", "cpu_percent": 1.2 }]
  }
  ```
- **Response (`200 OK`):**
  ```json
  {
    "success": true,
    "data": {
      "device_id": 1,
      "uuid": "...",
      "api_key": "...",
      "request_id": "req_..."
    }
  }
  ```

#### `POST /api/agent/heartbeat`
- **Header:** `Authorization: Bearer <api_key>`
- **Request:** membawa `cpu_percent`, `ram_percent`, `disk_percent`, `uptime_seconds`, `hostname`, `computer_name`, `ip_address`, `mac_address`, `agent_version`, subset `hardware` (`manufacturer`, `model`, `serial_number`, `motherboard`, `bios`, `domain`, `username`), **`critical_software`, `usb`, `sensors`, `suspicious_processes`**.
- **Response (`200 OK`):**
  ```json
  {
    "success": true,
    "data": {
      "status": "ok",
      "last_seen_at": "2026-12-23T12:30:00Z",
      "request_id": "req_...",
      "pending_commands": [
        { "id": 10, "type": "list_processes", "payload": {} }
      ]
    }
  }
  ```

#### `POST /api/agent/commands/result`
- **Header:** `Authorization: Bearer <api_key>`
- **Request:**
  ```json
  {
    "command_id": 10,
    "status": "completed",
    "result": { "processes": [] }
  }
  ```
  *(Tidak ada field top-level `error_message`; pesan error dikirim di dalam `result`.)*
- **Response (`200 OK`):**
  ```json
  {
    "success": true,
    "data": {
      "command_id": 10,
      "status": "completed",
      "request_id": "req_..."
    }
  }
  ```

#### Format Error (Semua Endpoint)
```json
{
  "success": false,
  "error": {
    "code": "...",
    "message": "...",
    "request_id": "req_..."
  }
}
```

### Pembaruan Inventaris
- Karena `Heartbeat()` di `client.go` **sudah mengirim** `critical_software`, `usb`, `sensors`, dan `suspicious_processes` setiap 10 detik, agent **tidak perlu** loop inventaris terpisah.
- Server membandingkan hash/isi JSON dan hanya memperbarui kolom inventaris + `inventory_updated_at` saat terjadi perubahan (menghemat write I/O SQLite).

### Identitas Perangkat
- Field tersedia dari agent: `uuid`, `serial_number` (fallback `info.HostID`), `motherboard`, `bios`, `mac_address`.
- Sidik jari mesin (`fingerprint`): SHA-256 dari kombinasi `serial_number` + `motherboard` (fallback `uuid` bila keduanya kosong).
- Register ulang perangkat yang sudah ada harus membawa `api_key` lama (`Authorization: Bearer`), atau disetujui admin di dashboard. Enrollment key saja tidak cukup untuk mengambil alih identitas.
- Sidik jari ganda (PC hasil cloning) ditandai `identity_conflict = 1`, tidak saling menimpa.

### Siklus Command
- `pending` → `sent` → `completed` / `failed` (atau `expired`).
- `pending` kedaluwarsa 5 menit sejak dibuat; `sent` kedaluwarsa 5 menit sejak dikirim.
- Endpoint result menolak command milik perangkat lain (`403`/`404`), dan mengabaikan hasil ganda secara idempoten.

### Endpoint Dashboard (`/api/devices/*`, wajib auth)
- `GET /api/devices/overview`: total, online, offline, kritis offline, disk tinggi (`≥ 90%`).
- `GET /api/devices?q=&status=all|online|offline|warn&critical=all|1`
- `GET /api/devices/{device_id}`: detail + inventaris + `inventory_updated_at`.
- `GET /api/devices/{device_id}/metrics?hours=24|168`: maksimal ±500 titik (downsample di server).
- `PATCH /api/devices/{device_id}`: label, ruangan, `is_critical`, `operating_hours_json`.
- `POST /api/devices/{device_id}/commands`: selain `list_processes` ditolak `403`.
- `GET /api/devices/{device_id}/commands`
- `DELETE /api/devices/{device_id}`: cabut akses (soft delete `revoked_at`). Perangkat tidak bisa register ulang tanpa persetujuan admin.

---

## 3. Skema Database (`data/agents.db`, SQLite WAL)

1. **`devices`**: `id`, `uuid UNIQUE`, `fingerprint`, `identity_conflict`, `api_key_hash`, `hostname`, `computer_name`, `display_label`, `room`, `ip_address`, `mac_address`, `agent_version`, `is_critical`, `operating_hours_json`, `hardware_json`, `critical_software_json`, `usb_json`, `sensors_json`, `suspicious_processes_json`, `inventory_hash`, `cpu_percent`, `ram_percent`, `disk_percent`, `uptime_seconds`, `inventory_updated_at`, `last_seen_at`, `revoked_at`, `created_at`, `updated_at`.
2. **`device_metrics`** (agregat **per 1 menit**, retensi 7 hari): `device_id`, `ts`, `cpu_percent`, `ram_percent`, `disk_percent`, `uptime_seconds`. `PRIMARY KEY (device_id, ts)` atau index `(device_id, ts DESC)`.
3. **`device_commands`**: `id`, `device_id`, `type`, `payload_json`, `status`, `result_json`, `error_message`, `created_at`, `sent_at`, `completed_at`. Index `(device_id, status)`.
4. **`device_alerts`**: `device_id`, `alert_type`, `target` (kosong untuk offline), `last_sent_at`, `is_active`, `PRIMARY KEY (device_id, alert_type, target)`.

- Satu koneksi persisten SQLite WAL dengan **`threading.Lock`**; operasi DB tidak boleh memblokir event loop FastAPI (pakai `asyncio.to_thread` atau sync endpoint FastAPI).
- Prune dijalankan bertahap (batch kecil) agar tidak menahan lock lama.
- **Online** jika `now - last_seen_at <= max(45s, 3 × interval)`; default heartbeat 10 detik.

---

## 4. Aturan Alert Telegram (Ringan)

Dicek tiap **60 detik** di `uptime-bot-runner`.

- **PC kritis offline:** `is_critical = 1`, offline `> 5 menit`, dan sedang dalam jam operasional. Kirim **satu alert per insiden**, pengingat opsional tiap 4 jam, dan `RECOVERED` saat online lagi.
- **Alert disk:** **tidak aktif secara default** di v1 (sesuai kebutuhan agar ringan). `disk_percent` tetap ditampilkan sebagai indikator visual (warna kuning/merah `≥ 90%`) di tab **Perangkat PC**.
- **Grace period:** tidak ada alert offline selama 5 menit pertama setelah SIDAI start.
- **Alert massal:** jika `≥ 5 PC` offline pada siklus yang sama, gabungkan menjadi satu pesan (indikasi gangguan jaringan/server).
- **Pemantau runner:** dashboard menampilkan waktu pengecekan terakhir dan memberi peringatan jika `> 3 menit`.

---

## 5. UX Tab **"Perangkat PC"**

Mengikuti tema Dark NOC & Light SIDAI.

- **Sidebar:** grup `Sistem` (atau `Radiologi & Data`), dengan dot status live.
- **4 KPI:** Total PC, Online, Offline (merah jika ada PC kritis), Disk ≥ 90% (indikator visual saja).
- **Filter:** pencarian nama/IP/ruang + tab Semua, Online, Offline, Kritis, Disk ≥ 90%.
- **Layout split:** kiri daftar PC (status, mini-bar, badge `KRITIS`, terakhir terlihat); kanan detail bertab (Ringkasan + grafik SVG, Software & USB, Sensor & Proses, `list_processes`).
- **Tambahan:** penanda konflik identitas (`identity_conflict`), tombol cabut akses, dan waktu `inventory_updated_at`.
- **Beranda & `Ctrl+K`:** ringkasan online/offline PC klien di panel Status Layanan & Infrastruktur.

---

## 6. Keamanan, Privasi & Konfigurasi

### Konfigurasi (`.env` / `config.json`)
- `SIDAI_AGENT_ENABLED=true`
- `SIDAI_AGENT_ENROLLMENT_KEY=<acak, minimal 32 karakter>` (kosong → register ditolak `503`)
- `SIDAI_AGENT_ADMIN_TOKEN=<acak, minimal 32 karakter>` (kosong → `/api/devices/*` ditolak `503`)
- `SIDAI_AGENT_METRICS_RETENTION_DAYS=7`
- `SIDAI_AGENT_OFFLINE_ALERT_MINUTES=5`
- `SIDAI_AGENT_DISK_ALERT_ENABLED=false` *(opsional, default mati di v1)*
- `SIDAI_AGENT_DISK_ALERT_PERCENT=90`

*(Fallback kompatibilitas lama: `MJKN_AGENT_*` tetap dibaca bila `SIDAI_AGENT_*` belum diset.)*

### Hardening Wajib
- **HTTPS** untuk agent dan dashboard; agent memvalidasi sertifikat (CA internal dipasang di PC klien).
- **Auth dashboard:** memakai `MJKN_AGENT_ADMIN_TOKEN` sampai Auth/RBAC SIDAI (`docs/superpowers/specs/2026-12-22-sidai-auth-rbac-prd.md`) selesai diimplementasikan.
- `api_key` disimpan sebagai hash SHA-256, dibandingkan dengan `hmac.compare_digest`.
- Allowlist v1: `frozenset({"list_processes"})` di server.
- Rate limit pada `/api/agent/register`; batas ukuran payload di semua endpoint agent.

### Privasi
- Daftar proses (dan kelak screenshot) dapat memuat data pasien. Batasi akses hanya tim IT, retensi `result_json` 7 hari, selaras dengan UU PDP.

---

## 7. Rencana Implementasi

1. **Fase 1 — Backend:** `src/mobilejkn/services/agent_store.py`, `src/mobilejkn/web/agent_routes.py`, registrasi di `src/mobilejkn/web/app.py` & `src/mobilejkn/config.py`.
2. **Fase 2 — Alert:** hook alert PC kritis offline (dengan grace period, jam operasional, grouping `≥ 5 PC`) di `uptime-bot-runner`.
3. **Fase 3 — UI:** tab **Perangkat PC**, `devices.js`, ringkasan di Beranda & `Ctrl+K`.
4. **Fase 4 — Migrasi (±100 PC):**
   - Tentukan mekanisme distribusi perubahan config URL `server` di PC terpasang (script/GPO).
   - Register ulang `api_key` baru dari SIDAI.
   - Pilot 1 PC selama 7 hari → rollout bertahap per ruangan.
   - Rollback: kembalikan URL `server` ke portal Laravel (tetap hidup sampai rollout selesai).
5. **Fase 5 — Test** (`tests/test_agent_api.py`):
   - Register, enrollment key salah, heartbeat (Bearer + inventaris), polling command.
   - Akses `/api/devices/*` tanpa token.
   - Penolakan `kill_process` / `screenshot_capture`.
   - Register ulang, sidik jari ganda (`identity_conflict`), perangkat dicabut (`revoked_at`).
   - Hasil command milik perangkat lain, command kedaluwarsa, idempoten result ganda.
   - Agregasi 1 menit, retensi, jam operasional, grace period, alert massal.
6. **Fase 6 (pasca RBAC):** `kill_process` & `screenshot_capture` khusus `admin_it`, wajib tercatat di Audit Trail.
