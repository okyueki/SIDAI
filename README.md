# SIDAI — Siti Fatimah Dashboard IT

Pusat kendali operasional, integrasi bridging, dan monitoring layanan **Departemen IT Rumah Sakit** (berbasis **Khanza HMS**) dalam satu container Docker yang ringan.

Antarmuka bergaya **Dark NOC Command Center** lengkap dengan live status dots, navigasi cepat **`Ctrl+K`**, grafik real-time, deteksi anomali streaming (**`drain3` + `river`**), serta isolasi worker multi-thread agar pengiriman **BPJS**, **Satu Sehat**, **DICOM Router**, **Laporan WA**, dan **Uptime Monitor** tidak saling memblokir.

---

## Tampilan Aplikasi

### Beranda — Ringkasan Operasional IT
![SIDAI Beranda](docs/screenshots/beranda.jpg)

### Integrasi Satu Sehat FHIR R4 — Live Log Pengiriman
![SIDAI Satu Sehat](docs/screenshots/satusehat.png)

---

## Fitur Utama

### Overview
- **Beranda:** Beacon status global (`ALL HEALTHY` / `WARNING` / `CRITICAL`), SLA layanan 24 jam, KPI tinted semantik, grafik area 24 jam, kartu anomali, dan *quick actions* (`Sync BPJS`, `Cek Uptime`, `Backup DB`, `Laporan WA`).
- **Task ID MJKN:** Monitoring sinkronisasi antrean & Task ID BPJS Antrean RS v2 secara real-time dengan filter log interaktif.
- **Data Antrean:** Kroscek antrean Check-in, Onsite, Batal, serta status pengiriman Task ID 1–7 & 99.
- **Analisa Log:**
  - *Template Mining* otomatis dengan **`drain3`** + rekomendasi perbaikan per pola error.
  - Deteksi anomali streaming dengan **`river.anomaly.HalfSpaceTrees`** & guardrail **Robust Z-score** per jam.
  - Heatmap jam sibuk gangguan (`00–23`), pola hari (`Sen–Min`), dan kesehatan per layanan.
  - **Analisa Layanan (on-demand dari Khanza):** deteksi anomali layanan tidak tertib (Task ID tidak berurutan), **deteksi kedatangan dokter per poli spesialis** (Task ID 4 vs jadwal), dan **deteksi adopsi pasien Mobile JKN vs Onsite**.

### Integrasi
- **Server BPJS:** Cek status & jadwal dokter HFIS terhadap jadwal Khanza.
- **Aplicares Bed:** Kroscek & sinkronisasi ketersediaan tempat tidur RS ke BPJS Aplicares.
- **Satu Sehat:** Sinkronisasi FHIR R4 (`Encounter`, `ServiceRequest`, `Observation`, dll.) dengan *fast sync*, *batch sync*, trace JSON, dan *live log*.

### Radiologi & Data
- **Modality Worklist (MWL):** Generator otomatis file `.wl` untuk modalitas radiologi.
- **Orthanc & DICOM Router:** Forward study radiologi ke `DICOMROUTER` di **thread terisolasi** agar tidak menghambat Satu Sehat.
- **DB Sync & Backup:** Perbandingan skema/data & backup SQL terkontrol.

### Sistem
- **Uptime & Bot IT:** UI monitoring ala Uptime Kuma (HTTP/TCP probe async, *heartbeat capsules*, timeline insiden) + Bot Telegram Departemen IT (`/uptime`, `/status`, `/cekwa`, `/pasien`, `/bor`, `/igd`).
- **Laporan WA:** Penjadwalan laporan harian otomatis (Rawat Jalan, Rawat Inap/BOR, IGD) via Evolution API.
- **Diagnostik & Config:** Edit pengaturan layanan non-rahasia langsung dari UI & simpan instan (secret tetap aman di `config.json` / `.env`).
- **Command Palette (`Ctrl+K`):** Berpindah ke semua 13 halaman dan jalankan aksi cepat dalam **0 ms**.

---

## Arsitektur Worker Terisolasi

| Jalur | Worker | Koneksi / State |
|---|---|---|
| BPJS MJKN, Aplicares, MWL | `mobilejkn-sync-runner` | MySQL `_db` |
| Satu Sehat FHIR R4 | `satusehat-sync-runner` | MySQL `_ss_db` + `satusehat_state.db` |
| Orthanc & DICOM Router | `dicom-router-runner` | MySQL `_dicom_db` + `satusehat_state.db` |
| Laporan WA | `wa-report-runner` | MySQL `_wa_db` + `wa_report.db` (SQLite WAL) |
| Uptime Monitor & Bot Telegram | `uptime-bot-runner` (`asyncio`) | `aiohttp` (`limit=10`) + `uptime.db` |
| Log Analytics & Anomaly | `log-analytics-worker` | `queue.Queue` + `log_analytics.db` (`drain3` + `river`) |
| Web Dashboard & API | `uvicorn` (FastAPI) | Port internal `5105` (host `5100`) |

---

## Instalasi Menggunakan Docker

### 1. Prasyarat
- Docker Engine + Docker Compose v2
- Akses jaringan dari container ke MySQL Khanza (dan API BPJS / Satu Sehat / Orthanc / Evolution sesuai modul yang diaktifkan)

### 2. Clone Repository
```bash
git clone https://github.com/okyueki/SIDAI.git
cd SIDAI
```

### 3. Siapkan Konfigurasi
```bash
cp config.example.json config.json
cp .env.example .env
```
*(Di PowerShell Windows: gunakan `Copy-Item config.example.json config.json` dan `Copy-Item .env.example .env`.)*

Isi kredensial database Khanza dan integrasi yang digunakan di `config.json` atau `.env`. Pastikan folder persistent `data/` dan `worklists/` tersedia (akan dibuat otomatis jika belum ada).

### 4. Build & Jalankan Container
```bash
docker compose up -d --build
```

### 5. Verifikasi
- Cek status & health container:
  ```bash
  docker ps --filter name=khanza-mobilejkn
  curl http://localhost:5100/health
  ```
- Buka dashboard di browser:
  **`http://localhost:5100`** (atau `http://<ip-server>:5100`).

---

## Cara Update ke Versi Terbaru

Data lokal (`./data/*.db`, `./worklists`, dan `./config.json`) dipasang lewat Docker **volume mount**, sehingga **aman dan tidak hilang** saat rebuild container.

```bash
cd SIDAI
git pull origin main
docker compose up -d --build
```

Setelah container selesai restart, lakukan **hard refresh** di browser (`Ctrl + Shift + R`) agar file CSS/JS terbaru langsung termuat.

> **Tips jika mengganti remote dari nama repo lama:**
> ```bash
> git remote set-url origin https://github.com/okyueki/SIDAI.git
> git remote -v
> ```

---

## Monitoring & Troubleshooting Cepat

```bash
# Cek log aplikasi secara live
docker logs -f khanza-mobilejkn --tail 100

# Pantau penggunaan CPU & RAM container
docker stats --no-stream khanza-mobilejkn

# Pantau jumlah File Descriptor aktif (batas aman: ulimit 65535)
docker exec khanza-mobilejkn sh -c "ls /proc/1/fd | wc -l"

# Restart cepat tanpa rebuild
docker compose restart
```

---

## Menjalankan Pengujian Lokal

```bash
pytest -v
```

---

## Catatan Keamanan

- Jangan pernah meng-commit `config.json`, `.env`, atau folder `data/` ke repository publik.
- Untuk modul Satu Sehat, pastikan user MySQL yang dipakai memiliki hak akses `INSERT` dan `UPDATE` pada tabel `satu_sehat_*` agar hasil pengiriman tersimpan lokal dan tidak dikirim ulang.
- Gunakan `ulimits.nofile` (sudah dikonfigurasi `65535` di `compose.yaml`) untuk menjaga stabilitas koneksi konkuren.
