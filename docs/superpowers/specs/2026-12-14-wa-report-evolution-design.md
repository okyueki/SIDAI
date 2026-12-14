# Desain Sistem Laporan Harian Pasien via WhatsApp (Evolution API + Anti-Ban + Fallback Alert)

**Tanggal**: 2026-12-14
**Status**: Menunggu review pengguna
**Referensi**: `referensi/` (Laravel Laporan Harian), `https://github.com/evolution-foundation/evolution-api.git`

---

## 1. Tujuan & Ruang Lingkup

Memindahkan fitur pengiriman laporan harian jumlah pasien rumah sakit malam hari dari Laravel SIMRS ke `Service_SIMRS_MJKN-Docker` menggunakan **Evolution API v2 (self-hosted)** dengan mekanisme penjadwalan acak, perlindungan *anti-ban* berlapis, pengaturan & template kustom di dashboard web (`port 5105` / host `5100`), serta *fallback alert* ke Telegram IT bila terjadi kegagalan.

**Dalam ruang lingkup (Fase 1):**
1. **Query Pasien Khanza (100% Read-Only)** — mengambil rekap harian **Rawat Jalan (`ralan`)**, **Rawat Inap (`ranap`)**, dan **IGD (`igd`)** langsung dari database MySQL/MariaDB Khanza tanpa pernah membuat tabel baru atau mengubah data di DB Khanza.
2. **State & Konfigurasi Lokal di SQLite (`/app/data/wa_report.db`)** — menyimpan pengaturan UI, mapping filter Khanza, template kustom, jadwal target acak harian, dan histori telemetry pengiriman.
3. **Penjadwalan Malam Acak Persisten** — memilih 1 waktu target acak per hari dalam rentang yang dikonfigurasi, bertahan melewati restart container, dengan *atomic hard-lock* agar tidak pernah terjadi pengiriman ganda otomatis.
4. **Anti-Ban Engine (Smart Adaptive Tahap 1, Siap-ML)** — *Pre-Flight Risk Guard* (cek status koneksi instance, cooldown error/reconnect, validasi kewajaran data), simulasi mengetik (`composing`), variasi pembuka/penutup + *Content Similarity Guard*, serta pencatatan telemetry siap-ML.
5. **Integrasi Evolution API v2 & Fallback Alert Telegram** — komunikasi internal via Docker network `simrs_net`, plus alert otomatis ke Telegram Bot IT jika instance WA putus, gagal kirim, atau data pasien anomali.
6. **Tab Dashboard Web (`Laporan WA`)** — pengaturan jadwal/grup/template, preview pesan + skor kemiripan, daftar grup WA dari Evolution API, kirim manual terkonfirmasi, dan tabel telemetry/riwayat.

**Di luar ruang lingkup (Fase 1):**
- Membuat atau memodifikasi tabel apa pun di database MySQL/MariaDB Khanza.
- Migrasi laporan **Mingguan** & **Bulanan** Telegram dari `referensi/Laporan/Mingguan/` dan `referensi/Laporan/Bulanan/` (ditunda ke fase terpisah setelah laporan WA harian stabil).
- Pelatihan/inferensi model Machine Learning aktif (`scikit-learn`) — Tahap 1 fokus mengumpulkan dataset telemetry bersih di SQLite untuk dipakai pada Tahap 2.
- Blast / japri massal ke banyak nomor pasien atau pegawai.

---

## 2. Arsitektur Topologi & Paket

### 2.1 Topologi Container (`simrs_net`)

```
┌─────────────────────────────────────────────────────────────────────────┐
│ Server RS (Docker Network: simrs_net, IP Internet RS Konsisten)         │
│                                                                         │
│  ┌───────────────────────────────────┐     HTTP internal (simrs_net)    │
│  │ khanza-mobilejkn (Port 5100:5105) │ ───────────────────────────────► │
│  │                                   │                                  │
│  │ - FastAPI + Tab UI "Laporan WA"   │   ┌───────────────────────────┐  │
│  │ - WaReportWorker (Thread khusus)  │   │ evolution-api (v2)        │  │
│  │ - Isolated DatabaseManager (RO)   │   │ (Baileys / WA Web)        │  │
│  │ - SQLite (/app/data/wa_report.db) │   │ + Volume sesi persisten   │  │
│  └───────────────┬───────────────────┘   └─────────────┬─────────────┘  │
│                  │                                     │                │
│                  │ SELECT only                         ▼                │
│                  ├──► MySQL / MariaDB Khanza    Grup WA Internal RS     │
│                  └──► Telegram Bot API (HTTPS) ──► Grup/Chat Alert IT   │
└─────────────────────────────────────────────────────────────────────────┘
```

### 2.2 Struktur Modul Baru

| Modul | Tanggung Jawab |
|---|---|
| `src/mobilejkn/whatsapp/__init__.py` | Ekspor publik terbatas client WhatsApp & alert. |
| `src/mobilejkn/whatsapp/evolution_client.py` | HTTP client `EvolutionClient` (`requests.Session`) untuk `connectionState`, `fetchAllGroups`, `sendPresence`, dan `sendText` dengan header `apikey`. |
| `src/mobilejkn/whatsapp/telegram_alert.py` | HTTP client ringan `TelegramAlertClient` (`sendMessage`) untuk notifikasi kegagalan/anomali ke IT. |
| `src/mobilejkn/services/wa_queries.py` | Query *read-only* `SELECT` ke DB Khanza untuk rekap harian `ralan`, `ranap`, dan `igd` (porting dari `referensi/Laporan/Harian/`). |
| `src/mobilejkn/services/wa_state.py` | Repository SQLite (`wa_report.db`): inisialisasi skema, CRUD settings & templates, *atomic claim* jadwal harian, riwayat & telemetry. |
| `src/mobilejkn/services/wa_scheduler.py` | Fungsi murni penentuan waktu acak (*truncated Gaussian* + anti-kluster antar-hari), evaluasi jatuh tempo, batas telat malam (*catch-up*), dan perhitungan *countdown*. |
| `src/mobilejkn/services/wa_template.py` | Renderer template kustom dengan placeholder terdefinisi, bank variasi salam/penutup profesional, serta *Content Similarity Guard* (`difflib.SequenceMatcher`). |
| `src/mobilejkn/services/wa_report_engine.py` | Orkestrator `WaReportEngine`: pre-flight risk guard, validasi kewajaran data, simulasi typing, pengiriman gabungan/berjeda ke Evolution API, pencatatan telemetry, dan trigger fallback alert. |
| `src/mobilejkn/web/wa_routes.py` | `APIRouter` FastAPI untuk `/api/wa-report/*`. |
| `src/mobilejkn/web/static/wareport.js` | Logika UI tab **Laporan WA** (terhubung ke `index.html`). |

### 2.3 Konfigurasi Infrastruktur (`src/mobilejkn/config.py`)

Kredensial dan endpoint infrastruktur tetap mengikuti pola repo (`config.json` / `.env` `MJKN_*`) dan tidak disimpan di SQLite:

```python
@dataclass
class EvolutionConfig:
    enabled: bool = False
    base_url: str = "http://evolution-api:8080"
    api_key: str = ""
    instance_name: str = ""
    timeout_seconds: int = 20
    verify_ssl: bool = True
    state_db_path: str = ""  # default otomatis /app/data/wa_report.db bila /app/data ada, else ./data/wa_report.db


@dataclass
class WaAlertConfig:
    telegram_enabled: bool = False
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_thread_id: str = ""
    timeout_seconds: int = 10
```

- **Environment overrides**:
  - `MJKN_EVOLUTION_ENABLED`, `MJKN_EVOLUTION_BASE_URL`, `MJKN_EVOLUTION_API_KEY`, `MJKN_EVOLUTION_INSTANCE_NAME`, `MJKN_EVOLUTION_TIMEOUT_SECONDS`, `MJKN_EVOLUTION_VERIFY_SSL`, `MJKN_EVOLUTION_STATE_DB_PATH`
  - `MJKN_WA_ALERT_TELEGRAM_ENABLED`, `MJKN_WA_ALERT_TELEGRAM_BOT_TOKEN`, `MJKN_WA_ALERT_TELEGRAM_CHAT_ID`, `MJKN_WA_ALERT_TELEGRAM_THREAD_ID`, `MJKN_WA_ALERT_TIMEOUT_SECONDS`
- **Sanitasi tampilan (`sanitize_config_for_display()`)**:
  - `evolution.api_key` dan `wa_alert.telegram_bot_token` disamarkan/masked (tidak pernah dikirim mentah ke dashboard atau log).
- **Worker terisolasi di `SyncRunner` (`src/mobilejkn/runner.py`)**:
  - Menambah thread worker terpisah (`_wa_thread`, `_wa_wake_event`, `_wa_lock`) dengan `DatabaseManager` tersendiri agar query atau retry jaringan WA tidak pernah memblokir sinkronisasi Mobile JKN, Aplicares, MWL, maupun SATUSEHAT.
- **Docker Compose (`compose.yaml`)**:
  - Menambahkan dokumentasi/contoh konfigurasi `evolution` pada `compose.yaml` (atau file override terpisah) dalam network `simrs_net` dengan volume persisten sesi Baileys agar tidak perlu *scan QR* ulang saat container restart.

---

## 3. Data Pasien Khanza (100% Read-Only)

Seluruh query menggunakan koneksi `DatabaseManager` dengan parameter SQL terikat (`%s`) dan hanya mengeksekusi statement `SELECT` (ditambah `SET SESSION TRANSACTION READ ONLY` pada scope sesi baca laporan).

### 3.1 Metrik yang Diambil per Tanggal Laporan (`tanggal: date`)

1. **Rawat Jalan (`ralan`)** — sumber `reg_periksa`, `poliklinik`, `dokter`, `penjab`:
   - `total`: jumlah registrasi pada `tgl_registrasi = tanggal` dengan `kd_poli NOT IN excluded_poli` dan `stts NOT IN excluded_statuses`.
   - `per_penjamin`: agregasi jumlah per `kd_pj` (dipetakan ke label dari `penjamin_labels` atau `penjab.png_jawab`).
   - `per_poli`: agregasi per poliklinik (awalan `Klinik Spesialis ` / `Klinik ` diringkas untuk tampilan WA yang ringkas), diurutkan terbesar ke terkecil.
2. **Rawat Inap (`ranap`)** — sumber `kamar`, `bangsal`, `kamar_inap`, `reg_periksa`, `penjab`:
   - `tt_aktif`: jumlah `kamar.kd_kamar` dengan `kamar.statusdata = kamar_statusdata_aktif` (`'1'`) dan `bangsal.nm_bangsal NOT IN excluded_bangsal_bor`.
   - `pasien_dirawat`: jumlah `kamar_inap` dengan `stts_pulang = '-'` (dikecualikan bangsal `excluded_bangsal_bor`).
   - `tt_kosong`: `max(0, tt_aktif - pasien_dirawat)`.
   - `bor`: `round((pasien_dirawat / tt_aktif) * 100, 2)` jika `tt_aktif > 0` else `0.0`.
   - `masuk`: subset `pasien_dirawat` dengan `DATE(tgl_masuk) = tanggal`.
   - `pulang`: jumlah `kamar_inap` dengan `DATE(tgl_keluar) = tanggal` dan `stts_pulang IN pulang_status` (dikecualikan bangsal non-BOR).
   - `lama`: subset `pasien_dirawat` dengan `DATE(tgl_masuk) < tanggal`.
   - `per_penjamin`: agregasi `pasien_dirawat` berdasarkan `penjab.png_jawab`.
   - `ners_stations`: agregasi `pasien_dirawat` berdasarkan mapping `ners_stations` (`[{label, bangsal: [...]}]`) + kategori `Tidak diketahui`.
3. **IGD (`igd`)** — sumber `reg_periksa`, `data_triase_igdsekunder`, `data_triase_igdprimer`, `penjab`:
   - `total`, `ralan` (`status_lanjut = 'Ralan'`), `ranap` (`status_lanjut = 'Ranap'`) untuk `kd_poli IN igd_poli` (default `['IGDK']`) pada `tgl_registrasi = tanggal`.
   - `shifts`: hitungan `total`, `ralan`, `ranap` per rentang `TIME(jam_reg) BETWEEN start AND end` sesuai `igd_shifts`.
   - `zones`: `hijau` (`data_triase_igdsekunder.plan = 'Zona Hijau'`), `kuning` (`data_triase_igdsekunder.plan = 'Zona Kuning'`), `resusitasi` (`data_triase_igdprimer.plan = 'Ruang Resusitasi'`), `kritis` (`data_triase_igdprimer.plan = 'Ruang Kritis'`).
   - `triase_kosong`: `max(0, total - pasien_dengan_triase)`.
   - `per_penjamin`: agregasi per `penjab.png_jawab`.

---

## 4. Skema SQLite Lokal (`wa_report.db`)

Lokasi default: `/app/data/wa_report.db` (di dalam volume persisten `./data`). Mode jurnal `WAL` dengan `busy_timeout = 5000`.

### 4.1 Tabel `wa_report_settings`
Menyimpan satu baris konfigurasi utama (`id = 1`) dalam kolom terstruktur + JSON untuk mapping filter:
- `id INTEGER PRIMARY KEY CHECK (id = 1)`
- `enabled INTEGER NOT NULL DEFAULT 0` (0 = nonaktif/pause, 1 = aktif otomatis)
- `target_group_jid TEXT NOT NULL DEFAULT ''` (mis. `120363xxxx@g.us`)
- `target_group_name TEXT NOT NULL DEFAULT ''`
- `window_start TEXT NOT NULL DEFAULT '20:15'` (`HH:MM`)
- `window_end TEXT NOT NULL DEFAULT '21:45'` (`HH:MM`)
- `catchup_cutoff TEXT NOT NULL DEFAULT '23:30'` (`HH:MM`)
- `active_days_json TEXT NOT NULL` (daftar `date.weekday()` aktif dengan `0=Senin .. 6=Minggu`, default `[0,1,2,3,4,5,6]`)
- `delivery_mode TEXT NOT NULL DEFAULT 'combined'` (`combined` = 1 pesan gabungan, `split` = terpisah berjeda acak `25–60` detik)
- `split_sections_json TEXT NOT NULL` (bagian aktif bila mode `split`, mis. `["ralan","ranap","igd"]`)
- `similarity_threshold REAL NOT NULL DEFAULT 0.85`
- `khanza_filters_json TEXT NOT NULL` (JSON: `excluded_poli`, `excluded_statuses`, `kamar_statusdata_aktif`, `pulang_status`, `excluded_bangsal_bor`, `ners_stations`, `igd_poli`, `igd_shifts`, `penjamin_labels`, `ranap_labels`)
- `updated_at TEXT NOT NULL`

### 4.2 Tabel `wa_report_templates`
Menyimpan template pesan kustom:
- `key TEXT PRIMARY KEY` (`combined`, `ralan`, `ranap`, `igd`)
- `label TEXT NOT NULL`
- `body_template TEXT NOT NULL`
- `greetings_json TEXT NOT NULL` (array variasi `{salam}`, default 7 variasi sopan RS)
- `closings_json TEXT NOT NULL` (array variasi `{penutup}`, default 7 variasi sopan RS)
- `updated_at TEXT NOT NULL`

### 4.3 Tabel `wa_daily_schedule`
Pengunci jadwal harian dan anti *double-send* otomatis:
- `report_date TEXT PRIMARY KEY` (`YYYY-MM-DD`, unik 1 baris per hari)
- `scheduled_at TEXT NOT NULL` (ISO-8601 lokal `Asia/Jakarta`)
- `status TEXT NOT NULL` (`pending` | `sending` | `sent` | `skipped` | `missed` | `failed`)
- `attempt_count INTEGER NOT NULL DEFAULT 0`
- `next_retry_at TEXT` (diisi bila pre-flight menunda pengiriman sementara)
- `last_error TEXT`
- `rendered_hash TEXT` (SHA-256 pesan final)
- `rendered_preview TEXT` (teks pesan yang dikirim, dipakai *Content Similarity Guard* untuk 7–14 hari terakhir)
- `sent_at TEXT`
- `created_at TEXT NOT NULL`
- `updated_at TEXT NOT NULL`

### 4.4 Tabel `wa_delivery_telemetry`
Dataset historis bersih untuk audit operasional dan persiapan ML Tahap 2:
- `id INTEGER PRIMARY KEY AUTOINCREMENT`
- `report_date TEXT NOT NULL`
- `trigger_type TEXT NOT NULL` (`auto` | `manual`)
- `delivery_mode TEXT NOT NULL` (`combined` | `split`)
- `section_key TEXT NOT NULL` (`combined` | `ralan` | `ranap` | `igd`)
- `scheduled_at TEXT`
- `actual_sent_at TEXT NOT NULL`
- `typing_delay_ms INTEGER NOT NULL`
- `inter_message_delay_ms INTEGER NOT NULL DEFAULT 0`
- `similarity_score REAL NOT NULL`
- `connection_state TEXT NOT NULL`
- `http_status INTEGER`
- `status TEXT NOT NULL` (`sent` | `blocked_preflight` | `blocked_data` | `failed`)
- `error_message TEXT`
- `fallback_alert_sent INTEGER NOT NULL DEFAULT 0`
- `metrics_snapshot_json TEXT NOT NULL` (ringkasan angka `ralan_total`, `ranap_dirawat`, `ranap_bor`, `igd_total`, dll. sebagai dataset historis siap-ML)

---

## 5. Penjadwalan Acak, Anti-Ban Engine, & Alur Pengiriman

### 5.1 Penentuan Jadwal Acak Harian (`wa_scheduler.py`)
1. Setiap hari aktif, saat worker mengecek `today` dan baris `report_date = today` belum ada di `wa_daily_schedule`, worker membangkitkan `scheduled_at`:
   - Rentang `[window_start, window_end]` dipecah menjadi detik.
   - Titik acak diambil memakai distribusi *truncated Gaussian* berpusat di tengah rentang (`sigma = rentang / 4`) + detik acak `0..59`.
   - **Anti-kluster antar-hari**: bila rentang jendela `>= 30` menit dan tersedia jadwal hari sebelumnya (`yesterday`), jika jarak waktu-dalam-hari terhadap `yesterday` kurang dari `12` menit, dilakukan *resample* hingga maksimal 5 kali.
2. Jadwal langsung disimpan ke `wa_daily_schedule` dengan status `pending`.
3. **Ketahanan restart & catch-up**:
   - Restart container tidak mengacak ulang jadwal hari yang sama.
   - Jika `now >= scheduled_at` dan `now <= catchup_cutoff` (default `23:30`), worker langsung memproses eksekusi `catch-up` 1 kali.
   - Jika melewati `catchup_cutoff` (atau sudah berganti tanggal), status diubah menjadi `missed`, dicatat ke log & kirim **Fallback Alert** ke IT, dan tidak ditembak keesokan paginya.

### 5.2 Atomic Hard-Lock & Alur Pengiriman (`wa_report_engine.py`)
1. **Klaim Atomik**: Worker menjalankan `UPDATE wa_daily_schedule SET status='sending', attempt_count=attempt_count+1 WHERE report_date=? AND status='pending'` dalam transaksi SQLite `BEGIN IMMEDIATE`. Jika `rowcount == 0`, proses berhenti (mencegah *double-send*).
2. **Pre-Flight Risk Guard**:
   - **Cek cooldown sesi**: jika ada catatan error auth (`401`/`403`) atau *session reset* dalam 15 menit terakhir → tunda & kirim alert IT.
   - **Cek koneksi Evolution API**: panggil `GET /instance/connectionState/{instance}`. Wajib `state == "open"`. Jika bukan `open` (mis. `close`/`connecting`):
     - Bila `attempt_count < 3` dan masih sebelum `catchup_cutoff`: kembalikan status ke `pending` dengan `next_retry_at = now + 5 menit` (maks 3 kali percobaan total).
     - Bila mencapai percobaan ke-3 dan tetap tidak `open`: tandai `failed`, catat telemetry `blocked_preflight`, dan kirim **Fallback Alert Telegram**.
3. **Query & Validasi Kewajaran Data Pasien**:
   - Eksekusi `wa_queries` secara *read-only*.
   - Jika query error/timeout **atau** seluruh metrik bernilai `0` (`ralan.total == 0 and ranap.pasien_dirawat == 0 and igd.total == 0`) padahal rata-rata 7 hari terakhir di telemetry `> 0`: tandai `failed`, catat `blocked_data`, **jangan kirim pesan kosong ke Grup WA**, dan kirim **Fallback Alert Telegram** ke IT.
4. **Render Template + Content Similarity Guard**:
   - Render pesan menggunakan placeholder (antara lain: `{salam}`, `{penutup}`, `{tanggal}`, `{jam}`, `{ralan_total}`, `{ralan_penjamin}`, `{ralan_poli}`, `{ranap_tt}`, `{ranap_dirawat}`, `{ranap_kosong}`, `{ranap_bor}`, `{ranap_masuk}`, `{ranap_pulang}`, `{ranap_lama}`, `{ranap_penjamin}`, `{ranap_ners}`, `{igd_total}`, `{igd_ralan}`, `{igd_ranap}`, `{igd_shifts}`, `{igd_zones}`, `{igd_triase_kosong}`, `{igd_penjamin}`).
   - Ambil maksimal 7 teks terakhir dari `wa_daily_schedule` (`status = 'sent'`).
   - Uji kombinasi `{salam}` dan `{penutup}` terhadap riwayat tersebut menggunakan `difflib.SequenceMatcher(...).ratio()`. Pilih kombinasi dengan kemiripan terendah; jika semua > `similarity_threshold` (`0.85`), tetap pilih yang paling kecil kemiripannya dan catat skor aktualnya di telemetry.
5. **Simulasi Perilaku Manusia & Kirim ke Evolution API**:
   - Hitung durasi mengetik proporsional: `typing_ms = clamp(len(text) * 40, 4000, 14000) + randint(-1000, 1500)` (batas bawah `3000 ms`).
   - Panggil `POST /chat/sendPresence/{instance}` dengan `{"number": target_group_jid, "delay": typing_ms, "presence": "composing"}`, lalu jeda sinkron sesuai durasi (dalam thread worker khusus, tidak memblokir worker lain), baru panggil `POST /message/sendText/{instance}` dengan `linkPreview: false`.
   - *(Kontrak DTO persis `sendText` untuk versi image `evolution-foundation/evolution-api` yang digunakan diverifikasi sebelum implementasi).*
   - Bila `delivery_mode == 'split'` (lebih dari 1 bagian pesan aktif), sisipkan jeda acak `25–60 detik` antar-bagian dan ulangi `sendPresence` untuk setiap pesan.
6. **Finalisasi**:
   - Jika sukses: update `wa_daily_schedule` (`status='sent'`, `sent_at`, `rendered_hash`, `rendered_preview`) dan tulis baris `wa_delivery_telemetry`.
   - Jika Evolution API error (`4xx`/`5xx`/network timeout): tandai `failed` (tidak langsung spam retry saat itu juga), tulis telemetry, dan kirim **Fallback Alert Telegram** ke IT.

### 5.3 Pengiriman Manual dari Dashboard
- Tombol **Kirim Manual Sekarang** mengirim pesan berdasarkan tanggal yang dipilih di UI dengan konfirmasi eksplisit di browser (peringatan ditampilkan jika laporan hari itu sudah berstatus `sent`).
- Pengiriman manual tetap melewati **Pre-Flight Check koneksi** + **Simulasi Typing** + **Content Similarity Guard** dan tercatat di `wa_delivery_telemetry` (`trigger_type='manual'`), namun **tidak menimpa** status `sent` milik jadwal otomatis bila sudah terkirim hari itu (atau bila belum ada jadwal/masih `pending`, pengguna diberi opsi menandai laporan hari ini sudah terpenuhi agar malam harinya tidak terkirim dua kali).

---

## 6. Endpoint REST API & UI Dashboard (`Laporan WA`)

### 6.1 Endpoint API (`src/mobilejkn/web/wa_routes.py`)
| Method & Path | Fungsi |
|---|---|
| `GET /api/wa-report/status` | Status worker WA, status koneksi instance Evolution (`open`/`close`/`disabled`), jadwal target hari ini, countdown, serta statistik ringkas 7 hari terakhir. |
| `GET /api/wa-report/groups` | Memanggil `GET /group/fetchAllGroups/{instance}?getParticipants=false` dari Evolution API untuk dropdown pilih Grup WA RS. |
| `GET /api/wa-report/settings` | Membaca pengaturan UI + filter Khanza dari SQLite. |
| `PUT /api/wa-report/settings` | Validasi (`window_start < window_end <= catchup_cutoff`, format JID `@g.us`, threshold `0.5–0.99`) dan simpan pengaturan + filter Khanza (termasuk label Ranap) ke SQLite; jika jadwal hari ini masih `pending` dan berada di luar jendela waktu baru, `scheduled_at` dihitung ulang. |
| `GET /api/wa-report/templates` | Membaca daftar template kustom beserta daftar placeholder yang didukung. |
| `PUT /api/wa-report/templates` | Menyimpan template kustom serta daftar variasi `{salam}` dan `{penutup}`. |
| `POST /api/wa-report/preview` | Menjalankan query read-only Khanza untuk `tanggal` tertentu, merender template dengan Similarity Guard, dan mengembalikan teks hasil + daftar metrik + skor kemiripan (tanpa mengirim ke WA). |
| `POST /api/wa-report/reroll-schedule` | Mengacak ulang jam kirim hari ini selama status hari ini masih `pending`. |
| `POST /api/wa-report/send-manual` | Mengirim manual ke Evolution API dengan opsi `mark_daily_done` (`bool`) agar tidak dobel dengan jadwal malam. |
| `GET /api/wa-report/history` | Mengambil riwayat jadwal (`wa_daily_schedule`) & telemetry (`wa_delivery_telemetry`). |

### 6.2 Komponen UI Tab `Laporan WA`
Ditambahkan ke navigasi sidebar [`index.html`](file:///c:/Project/Python/Service_SIMRS_MJKN-Docker/src/mobilejkn/web/static/index.html) mengikuti gaya visual yang ada (`Plus Jakarta Sans` + `JetBrains Mono`, dark theme):
1. **Header Status**: Status worker, status instance Evolution (`open`/`close`), target kirim malam ini + countdown, tombol **Cek Koneksi** & **Acak Ulang Jam**.
2. **Pengaturan Pengiriman & Filter**: Toggle aktif/pause, dropdown **Pilih Grup WA** (hasil `fetchAllGroups`) + input manual JID fallback, rentang jam (`window_start`–`window_end`), mode pesan (`Gabungan 1 Pesan` vs `Terpisah Berjeda`), serta pengaturan ringkas filter Khanza (`excluded_poli`, `excluded_bangsal_bor`, `ners_stations`, `penjamin`).
3. **Editor Template & Live Preview**: Textarea template dengan chip placeholder klik-untuk-salin, editor daftar variasi salam & penutup, tombol **Preview Pesan Hari Ini** (menampilkan hasil render + skor kemiripan terhadap riwayat), dan tombol **Kirim Manual**.
4. **Tabel Telemetry & Riwayat**: Menampilkan status harian, jam target vs aktual, durasi typing, skor kemiripan, dan pesan error/alert.

---

## 7. Keamanan & Penanganan Error

1. **Zero Write ke Database Khanza**: Seluruh repository `wa_queries.py` hanya menjalankan `SELECT` dalam sesi *read-only*. Tidak ada DDL maupun DML terhadap MySQL Khanza.
2. **Perlindungan Secret**: `evolution.api_key` dan `wa_alert.telegram_bot_token` hanya dibaca dari `config.json`/`.env`, tidak pernah dikembalikan oleh endpoint `/api/*` maupun dicetak ke log SSE.
3. **Graceful Degradation**:
   - Bila `evolution.enabled = false`, worker tetap nonaktif dan tidak memicu error pada endpoint utama Mobile JKN/SATUSEHAT.
   - Bila Evolution API maupun Telegram Bot API sama-sama unreachable, error dicatat ke log aplikasi dan `wa_delivery_telemetry` tanpa menjatuhkan container FastAPI.

---

## 8. Rencana Pengujian (`pytest`)

1. **`tests/test_wa_scheduler.py`**: distribusi jadwal berada di dalam `[window_start, window_end]`, aturan anti-kluster `>= 12` menit terhadap jadwal kemarin, perilaku *catch-up* sebelum `catchup_cutoff`, dan status `missed` setelah lewat batas.
2. **`tests/test_wa_template.py`**: substitusi seluruh placeholder Ralan/Ranap/IGD, sanitasi nilai kosong, serta *Content Similarity Guard* memilih variasi salam/penutup dengan skor kemiripan terendah dibanding riwayat.
3. **`tests/test_wa_state.py`**: *atomic claim* SQLite (`pending -> sending`) mencegah eksekusi ganda paralel, persistensi settings/template, serta penyimpanan telemetry.
4. **`tests/test_wa_queries.py`**: mock cursor DB Khanza memverifikasi logika agregasi Ralan (filter excluded poli/status), Ranap (TT aktif, BOR, masuk/pulang/lama, Ners Station), dan IGD (shift & zona triase).
5. **`tests/test_wa_report_engine.py`**: mock `EvolutionClient` & `TelegramAlertClient` untuk skenario sukses (verifikasi urutan `connectionState -> sendPresence -> sendText`), instance `close` retry 3x lalu trigger fallback Telegram, data all-zero ditahan + fallback Telegram, serta cooldown pasca-error auth.
6. **`tests/test_wa_routes.py`**: uji endpoint FastAPI `/api/wa-report/*` memakai `TestClient`.
