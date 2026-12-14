# Desain Integrasi Fitur DB Sync & Backup (SinkronKhanza -> Service_SIMRS_MJKN-Docker)

**Tanggal**: 2026-12-14
**Status**: Menunggu review pengguna
**Referensi**: `referensi/sinkronkhanza-main`

## 1. Tujuan & Ruang Lingkup

Menggabungkan empat kapabilitas inti dari **SinkronKhanza** ke dalam service FastAPI `Service_SIMRS_MJKN-Docker` menggunakan arsitektur modular (`Opsi A`), tanpa menambahkan Flask maupun dependensi Python baru:

1. **Compare Skema & Generator SQL Diff** — membandingkan dua database MySQL/MariaDB (tabel, kolom, index, foreign key, `ENGINE`, collation, komentar, `ROW_FORMAT`, definisi view) dan menghasilkan SQL `CREATE TABLE` / `ALTER TABLE`.
2. **Eksekusi DDL Terkendali (`sqlguard`)** — menjalankan statement `CREATE TABLE` / `ALTER TABLE` yang lolos tokenizer + *allowlist*, dengan penegakan **Mode Aman** di server.
3. **Sinkronisasi Data Sederhana (`INSERT`-only)** — pratinjau baris yang belum ada di database tujuan (berdasarkan `PRIMARY KEY`) dan `INSERT` *parameterized* tanpa `UPDATE`/`DELETE`.
4. **Backup Database `.sql`** — unduh backup melalui `mysqldump`/`mariadb-dump` (jika tersedia di PATH) dengan *fallback* streaming Python (`PyMySQL` `SSCursor`).

**Di luar ruang lingkup:**
- Porting shell Flask, HTTP Basic Auth/CSRF bawaan SinkronKhanza, halaman/tombol donasi, maupun animasi pembuka EKG.
- Penyimpanan password database Source/Target ke file konfigurasi atau `localStorage`.
- Sinkronisasi trigger, stored procedure/function, event, `CHECK` constraint, partisi, atau sinkronisasi view otomatis.

---

## 2. Arsitektur Paket & Modul

### 2.1 Backend Paket `src/mobilejkn/dbsync/`

Logika dari `referensi/sinkronkhanza-main/app.py` dan `sqlguard.py` dipecah menjadi modul dengan tanggung jawab tunggal:

| Modul | Tanggung Jawab |
|---|---|
| `src/mobilejkn/dbsync/__init__.py` | Ekspor publik terbatas untuk route handler & pengujian. |
| `src/mobilejkn/dbsync/connector.py` | `DbConnParams`, validasi host/port/user/database (`_HOST_RE`), pengecekan `allowed_db_hosts`, `q(identifier)` backtick escaping, pembukaan koneksi baca (`SET SESSION TRANSACTION READ ONLY`, `local_infile=False`, timeout), dan `list_databases()`. |
| `src/mobilejkn/dbsync/sqlguard.py` | SQL tokenizer (`string`, `ident`, `word`, `number`, `punct`), penolakan komentar eksekutabel (`/*! ... */`, `/*M! ... */`) dan kata terlarang, validasi *allowlist* (`CREATE TABLE`, `ALTER TABLE`, `SET FOREIGN_KEY_CHECKS`), `prepare_script(..., safe_mode)`, dan `classify()`. |
| `src/mobilejkn/dbsync/schema_diff.py` | Pembacaan metadata MySQL/MariaDB (`get_tables`, `get_views`, `get_all_table_status`, `get_table_columns`, `get_table_indexes`, `get_foreign_keys`, `get_view_definitions`, `get_create_table`), normalisasi display-width integer MySQL 8.0.19+, `compare_schemas()`, dan `get_table_detail()`. |
| `src/mobilejkn/dbsync/data_sync.py` | Daftar tabel transaksi berisiko Khanza (`KHANZA_RISKY_TABLES`, `RISKY_PREFIXES`), `data_overview()`, `scan_missing()`, `data_diff()` (*read-only* preview), dan `data_sync()` (*server-side* `SELECT` dari Source + `INSERT` *parameterized* ke Target). |
| `src/mobilejkn/dbsync/backup.py` | Generator nama file aman, eksekusi `mysqldump`/`mariadb-dump` via `MYSQL_PWD` (env) dan file temp mode `0600` yang dihapus otomatis, serta *fallback* streaming generator `python_dump()`. |

### 2.2 Konfigurasi (`src/mobilejkn/config.py`)

Menambah dataclass `DbSyncConfig` ke `AppConfig`:

```python
@dataclass
class DbSyncConfig:
    enabled: bool = False
    allow_write: bool = False
    safe_mode: bool = True
    allowed_db_hosts: str = ""
    backup_timeout_seconds: int = 3600
```

- **Environment overrides**:
  - `MJKN_DB_SYNC_ENABLED` (`bool`)
  - `MJKN_DB_SYNC_ALLOW_WRITE` (`bool`)
  - `MJKN_DB_SYNC_SAFE_MODE` (`bool`)
  - `MJKN_DB_SYNC_ALLOWED_DB_HOSTS` (`str`, dipisah koma)
  - `MJKN_DB_SYNC_BACKUP_TIMEOUT_SECONDS` (`int`, `>= 1`)
- **Validasi**: `backup_timeout_seconds >= 1` ditambahkan ke tabel bounds `validate_config()`.
- **Display**: section `"db_sync"` diekspos di `sanitize_config_for_display()` (seluruh field bersifat non-rahasia).
- **Contoh konfigurasi**: menambahkan section `db_sync` ke `config.example.json` dan `.env.example` dengan default nonaktif (`enabled: false`, `allow_write: false`, `safe_mode: true`).

---

## 3. Keamanan & Kontrol Akses

1. **Gerbang Fitur (`db_sync.enabled`)**:
   - Default `False`. Saat `False`, hanya `GET /api/db-sync/status` yang diizinkan; seluruh endpoint `POST /api/db-sync/*` menolak dengan HTTP `403`.
2. **Gerbang Operasi Tulis (`db_sync.allow_write`)**:
   - Default `False`. Saat `False`, operasi baca (`list-databases`, `compare`, `table-detail`, `data-overview`, `data-diff`, `backup`) tetap berfungsi, sedangkan endpoint tulis (`execute-one`, `data-sync`) ditolak dengan HTTP `403` di server.
3. **Penegakan Mode Aman (`db_sync.safe_mode`)**:
   - Default `True`. Saat `True`, server selalu memaksa `safe_mode=True` pada `sqlguard.prepare_script()` walaupun payload request mengirim `safe_mode=False`.
   - `DROP TABLE` dan `DROP COLUMN` selalu ditolak oleh `sqlguard` baik saat `safe_mode=True` maupun `False`.
4. **Konfirmasi Database Tujuan (`confirm_database`)**:
   - Endpoint tulis (`execute-one` dan `data-sync`) mewajibkan field `confirm_database` sama persis dengan nama database tujuan yang dipilih; jika tidak cocok, server menolak dengan HTTP `400`.
5. **Pembatasan Host Database (`allowed_db_hosts`)**:
   - Jika tidak kosong, host pada koneksi Source maupun Target wajib ada di daftar `allowed_db_hosts` (case-insensitive). Jika tidak, server menolak dengan HTTP `400`.
6. **Koneksi Baca & Tanpa Ekspose Detail Sensitif**:
   - Semua koneksi baca memakai `SET SESSION TRANSACTION READ ONLY` dan `local_infile=False`.
   - Password koneksi Source/Target hanya digunakan dalam memori selama satu request dan tidak pernah disimpan ke disk atau dikembalikan pada respons JSON/error.

---

## 4. API FastAPI (`src/mobilejkn/web/dbsync_routes.py`)

Router baru `router = APIRouter(prefix="/api/db-sync", tags=["db-sync"])` di-include ke `create_app()` di `src/mobilejkn/web/app.py`.

| Method & Path | Gate | Request / Fungsi | Response / Status |
|---|---|---|---|
| `GET /api/db-sync/status` | Selalu terbuka | Status fitur & ketersediaan `mysqldump`/`mariadb-dump` | `{ enabled, allow_write, safe_mode, allowed_db_hosts, has_mysqldump }` |
| `POST /api/db-sync/list-databases` | `enabled` | `{ host, port, user, password }` | `{ databases: list[str] }` |
| `POST /api/db-sync/compare` | `enabled` | `{ source, target }` | Ringkasan + grup diff + SQL tergenerasi per tabel |
| `POST /api/db-sync/table-detail` | `enabled` | `{ source, target, table }` | Detail kolom, index, FK, dan statement per tabel |
| `POST /api/db-sync/data-overview` | `enabled` | `{ source, target, tables? }` | Jumlah baris Source vs Target + flag `risky` |
| `POST /api/db-sync/data-diff` | `enabled` | `{ source, target, table, limit?, offset? }` | Pratinjau kolom, PK, dan baris yang hilang di Target |
| `POST /api/db-sync/backup` | `enabled` | `{ conn, include_data }` | `StreamingResponse` (`application/sql`, `X-Backup-Method`) |
| `POST /api/db-sync/execute-one` | `enabled` + `allow_write` | `{ target_conn, sql, safe_mode, confirm_database }` | `{ ok, message, statements }` |
| `POST /api/db-sync/data-sync` | `enabled` + `allow_write` | `{ source, target, table, confirm_database, keys? }` | `{ ok, inserted, message }` |

- Semua endpoint `POST` didefinisikan sebagai `def` (dijalankan FastAPI di threadpool) agar I/O PyMySQL/subprocess tidak memblokir event loop SSE `/api/events`.
- Mapping error seragam: `DbSyncValidationError` / `SQLGuardError` -> HTTP `400`; fitur/tulis nonaktif -> HTTP `403`; kegagalan koneksi/eksekusi MySQL -> HTTP `502`.

---

## 5. Integrasi UI & Docker

### 5.1 Web Dashboard (`index.html`, `app.js`, `dbsync.js`)
- **Sidebar**: Menambah tombol navigasi `DB Sync` (`data-page="dbsync"`) dan halaman `#page-dbsync` di `src/mobilejkn/web/static/index.html`.
- **Script Terpisah**: `src/mobilejkn/web/static/dbsync.js` dimuat dengan `<script defer src="/dbsync.js?v=0.1.0"></script>`. Saat tab `dbsync` dipilih, `app.js` memanggil `void window.initDbSyncPage?.()`.
- **Komponen UI `#page-dbsync`**:
  - Banner status dari `/api/db-sync/status` (menampilkan indikator Nonaktif / Read-Only / Mode Tulis + Mode Aman).
  - Form input manual koneksi **Source** dan **Target** + tombol *Uji & Muat Database* untuk masing-masing sisi (password tidak pernah di-persist).
  - Tombol aksi: *Bandingkan Skema*, *Backup Source (.sql)*, *Backup Target (.sql)*, serta sub-tab hasil perbandingan skema dan sinkronisasi data.
  - Modal detail tabel & panel eksekusi dengan input konfirmasi nama database tujuan (dinonaktifkan saat `allow_write=false`).
  - Semua `<table>` memiliki `<th>` statis di HTML; manipulasi DOM memakai `textContent`/`createElement` tanpa menyuntikkan data mentah ke `innerHTML`; `.sort()` memakai `localeCompare`; seluruh pemanggilan async ditangani dengan `await` atau `void`.
- **Halaman Diagnostics**: Menambah kartu ringkasan status konfigurasi `DB Sync` di `Diagnostics` (`index.html` + `app.js`).

### 5.2 Docker & Dependensi
- Tidak ada penambahan paket ke `pyproject.toml`, `uv.lock`, atau `requirements.txt`.
- `Dockerfile` tidak perlu diubah (backup berjalan otomatis memakai *fallback* Python `SSCursor` di dalam container, dan otomatis memakai `mysqldump`/`mariadb-dump` jika dijalankan di host yang memilikinya).

---

## 6. Rencana Pengujian (`tests/test_dbsync.py`)

Seluruh pengujian berjalan tanpa memerlukan instance MySQL live (memakai *fake connection/cursor*):
1. **SQLGuard**: lolosnya `CREATE TABLE`, `ALTER TABLE ADD ...`, `SET FOREIGN_KEY_CHECKS`; penolakan `DROP TABLE`, `DROP COLUMN`, komentar eksekutabel `/*! ... */`, dan klausa non-aditif saat `safe_mode=True`.
2. **Schema Diff**: normalisasi tipe integer MySQL 8 (`int(11)` vs `int`), deteksi kolom/index/FK berbeda, generasi `CREATE`/`ALTER`.
3. **Data Sync & Backup Fallback**: penandaan `KHANZA_RISKY_TABLES`, pembentukan `INSERT` *parameterized*, dan output SQL dari `python_dump()`.
4. **Config & API Gates**: validasi `DbSyncConfig` dan env `MJKN_DB_SYNC_*`; uji via FastAPI `TestClient` untuk status `403` saat `enabled=False`, `403` untuk endpoint tulis saat `allow_write=False`, `400` saat `confirm_database` tidak cocok, dan pemaksaan `safe_mode=True`.
