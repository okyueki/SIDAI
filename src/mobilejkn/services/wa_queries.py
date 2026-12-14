"""Read-only Khanza MySQL queries for daily Ralan, Ranap, and IGD patient summaries."""

from __future__ import annotations

from datetime import date
import re
from typing import Any

from mobilejkn.db.connection import DatabaseManager

_RE_KLINIK_SPESIALIS = re.compile(r"^Klinik\s+Spesialis\s+", re.IGNORECASE)
_RE_KLINIK = re.compile(r"^Klinik\s+", re.IGNORECASE)


def short_poli_name(name: str) -> str:
    """Shorten Khanza polyclinic prefixes for compact WhatsApp summaries."""
    cleaned = _RE_KLINIK_SPESIALIS.sub("", name)
    cleaned = _RE_KLINIK.sub("", cleaned)
    return cleaned.strip() or "-"


def _in_placeholders(values: list[str]) -> str:
    return ", ".join(["%s"] * len(values))


def _set_read_only(cursor: Any) -> None:
    try:
        cursor.execute("SET SESSION TRANSACTION READ ONLY")
    except Exception:
        # Mock cursors in unit tests or restricted drivers may ignore session statements.
        pass


def fetch_ralan_summary(
    db: DatabaseManager,
    report_date: date,
    filters: dict[str, Any],
) -> dict[str, Any]:
    """Fetch daily outpatient (Rawat Jalan) counts grouped in SQL without N+1 queries."""
    excluded_poli = [str(x).strip() for x in filters.get("excluded_poli", []) if str(x).strip()]
    excluded_statuses = [str(x).strip() for x in filters.get("excluded_statuses", []) if str(x).strip()]
    penjamin_labels: dict[str, str] = {
        str(k): str(v) for k, v in (filters.get("penjamin_labels") or {}).items()
    }

    sql = [
        "SELECT rp.kd_poli, COALESCE(p.nm_poli, rp.kd_poli) AS nm_poli,",
        "       rp.kd_dokter, COALESCE(d.nm_dokter, rp.kd_dokter) AS nm_dokter,",
        "       rp.kd_pj, COALESCE(pj.png_jawab, rp.kd_pj) AS png_jawab,",
        "       COUNT(*) AS total_pasien",
        "FROM reg_periksa rp",
        "LEFT JOIN poliklinik p ON rp.kd_poli = p.kd_poli",
        "LEFT JOIN dokter d ON rp.kd_dokter = d.kd_dokter",
        "LEFT JOIN penjab pj ON rp.kd_pj = pj.kd_pj",
        "WHERE rp.tgl_registrasi = %s",
    ]
    params: list[Any] = [report_date.isoformat()]
    if excluded_poli:
        sql.append(f"AND rp.kd_poli NOT IN ({_in_placeholders(excluded_poli)})")
        params.extend(excluded_poli)
    if excluded_statuses:
        sql.append(f"AND rp.stts NOT IN ({_in_placeholders(excluded_statuses)})")
        params.extend(excluded_statuses)
    sql.append("GROUP BY rp.kd_poli, p.nm_poli, rp.kd_dokter, d.nm_dokter, rp.kd_pj, pj.png_jawab")
    sql.append("ORDER BY nm_poli ASC, nm_dokter ASC")

    with db.session_cursor() as cursor:
        _set_read_only(cursor)
        cursor.execute("\n".join(sql), tuple(params))
        rows = cursor.fetchall()

    total = 0
    per_penjamin: dict[str, int] = {}
    per_poli_map: dict[str, int] = {}
    detail_map: dict[tuple[str, str], dict[str, Any]] = {}

    for row in rows:
        cnt = int(row.get("total_pasien") or 0)
        total += cnt
        kd_pj = str(row.get("kd_pj") or "-")
        pj_label = penjamin_labels.get(kd_pj) or str(row.get("png_jawab") or kd_pj)
        per_penjamin[pj_label] = per_penjamin.get(pj_label, 0) + cnt
        raw_poli = str(row.get("nm_poli") or row.get("kd_poli") or "-")
        poli_name = short_poli_name(raw_poli)
        per_poli_map[poli_name] = per_poli_map.get(poli_name, 0) + cnt

        kd_poli = str(row.get("kd_poli") or "-")
        kd_dokter = str(row.get("kd_dokter") or "-")
        nm_dokter = str(row.get("nm_dokter") or kd_dokter)
        d_key = (kd_poli, kd_dokter)
        if d_key not in detail_map:
            detail_map[d_key] = {
                "nama_poliklinik": raw_poli,
                "nama_dokter": nm_dokter,
                "total_pasien": 0,
                "per_penjamin": {},
            }
        detail_map[d_key]["total_pasien"] += cnt
        detail_map[d_key]["per_penjamin"][pj_label] = (
            detail_map[d_key]["per_penjamin"].get(pj_label, 0) + cnt
        )

    per_poli = [
        {"nama": name, "total": count}
        for name, count in sorted(per_poli_map.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    return {
        "total": total,
        "per_penjamin": per_penjamin,
        "per_poli": per_poli,
        "rows": list(detail_map.values()),
    }


def fetch_ranap_summary(
    db: DatabaseManager,
    report_date: date,
    filters: dict[str, Any],
) -> dict[str, Any]:
    """Fetch daily inpatient (Rawat Inap) BOR, bed counts, and Ners Stations via SQL aggregates."""
    date_str = report_date.isoformat()
    status_aktif = str(filters.get("kamar_statusdata_aktif", "1")).strip() or "1"
    tt_source = str(filters.get("ranap_tt_source", "aplicares")).strip().lower()
    pulang_status = [str(x).strip() for x in filters.get("pulang_status", ["Membaik", "Sehat"]) if str(x).strip()]
    excluded_bangsal = [str(x).strip() for x in filters.get("excluded_bangsal_bor", []) if str(x).strip()]
    ners_stations = filters.get("ners_stations") or []
    penjamin_labels: dict[str, str] = {
        str(k): str(v) for k, v in (filters.get("penjamin_labels") or {}).items()
    }

    bangsal_to_station: dict[str, str] = {}
    station_counts: dict[str, int] = {}
    for station in ners_stations:
        if not isinstance(station, dict):
            continue
        label = str(station.get("label") or "").strip()
        if not label:
            continue
        station_counts[label] = 0
        for nm in station.get("bangsal") or []:
            nm_clean = str(nm).strip()
            if nm_clean:
                bangsal_to_station[nm_clean] = label

    with db.session_cursor() as cursor:
        _set_read_only(cursor)

        # 1. Active beds (TT): default from 04 Aplicares Bed mapping, or raw kamar table
        if tt_source == "kamar":
            tt_sql = [
                "SELECT COUNT(k.kd_kamar) AS tt_aktif",
                "FROM kamar k",
                "JOIN bangsal b ON k.kd_bangsal = b.kd_bangsal",
                "WHERE k.statusdata = %s",
            ]
        else:
            tt_sql = [
                "SELECT COUNT(DISTINCT k.kd_kamar) AS tt_aktif",
                "FROM aplicare_ketersediaan_kamar ak",
                "JOIN kamar k ON ak.kd_bangsal = k.kd_bangsal AND ak.kelas = k.kelas",
                "JOIN bangsal b ON ak.kd_bangsal = b.kd_bangsal",
                "WHERE k.statusdata = %s",
            ]
        tt_params: list[Any] = [status_aktif]
        if excluded_bangsal:
            tt_sql.append(f"AND b.nm_bangsal NOT IN ({_in_placeholders(excluded_bangsal)})")
            tt_params.extend(excluded_bangsal)
        cursor.execute("\n".join(tt_sql), tuple(tt_params))
        tt_row = cursor.fetchone() or {}
        tt_aktif = int(tt_row.get("tt_aktif") or 0)

        # 2. Currently admitted patients grouped by bangsal + penjamin + dokter + masuk/lama
        dirawat_sql = [
            "SELECT COALESCE(b.nm_bangsal, '') AS nm_bangsal,",
            "       rp.kd_pj, COALESCE(pj.png_jawab, 'Tidak diketahui') AS png_jawab,",
            "       COALESCE(d.nm_dokter, 'Tidak diketahui') AS nm_dokter,",
            "       COUNT(*) AS total,",
            "       SUM(CASE WHEN DATE(ki.tgl_masuk) = %s THEN 1 ELSE 0 END) AS masuk_cnt,",
            "       SUM(CASE WHEN DATE(ki.tgl_masuk) < %s THEN 1 ELSE 0 END) AS lama_cnt",
            "FROM kamar_inap ki",
            "LEFT JOIN kamar k ON ki.kd_kamar = k.kd_kamar",
            "LEFT JOIN bangsal b ON k.kd_bangsal = b.kd_bangsal",
            "LEFT JOIN reg_periksa rp ON ki.no_rawat = rp.no_rawat",
            "LEFT JOIN dokter d ON rp.kd_dokter = d.kd_dokter",
            "LEFT JOIN penjab pj ON rp.kd_pj = pj.kd_pj",
            "WHERE ki.stts_pulang = '-'",
        ]
        dirawat_params: list[Any] = [date_str, date_str]
        if excluded_bangsal:
            dirawat_sql.append(
                f"AND COALESCE(b.nm_bangsal, '') NOT IN ({_in_placeholders(excluded_bangsal)})"
            )
            dirawat_params.extend(excluded_bangsal)
        dirawat_sql.append("GROUP BY b.nm_bangsal, rp.kd_pj, pj.png_jawab, d.nm_dokter")
        cursor.execute("\n".join(dirawat_sql), tuple(dirawat_params))
        dirawat_rows = cursor.fetchall()

        # 3. Discharged today
        pulang_cnt = 0
        if pulang_status:
            pulang_sql = [
                "SELECT COUNT(*) AS pulang_cnt",
                "FROM kamar_inap ki",
                "LEFT JOIN kamar k ON ki.kd_kamar = k.kd_kamar",
                "LEFT JOIN bangsal b ON k.kd_bangsal = b.kd_bangsal",
                f"WHERE DATE(ki.tgl_keluar) = %s AND ki.stts_pulang IN ({_in_placeholders(pulang_status)})",
            ]
            pulang_params: list[Any] = [date_str, *pulang_status]
            if excluded_bangsal:
                pulang_sql.append(
                    f"AND COALESCE(b.nm_bangsal, '') NOT IN ({_in_placeholders(excluded_bangsal)})"
                )
                pulang_params.extend(excluded_bangsal)
            cursor.execute("\n".join(pulang_sql), tuple(pulang_params))
            pulang_row = cursor.fetchone() or {}
            pulang_cnt = int(pulang_row.get("pulang_cnt") or 0)

    pasien_dirawat = 0
    masuk = 0
    lama = 0
    per_penjamin: dict[str, int] = {}
    masuk_per_dokter: dict[str, dict[str, int]] = {}
    unknown_station = 0

    for row in dirawat_rows:
        cnt = int(row.get("total") or 0)
        masuk_row = int(row.get("masuk_cnt") or 0)
        pasien_dirawat += cnt
        masuk += masuk_row
        lama += int(row.get("lama_cnt") or 0)
        kd_pj = str(row.get("kd_pj") or "")
        pj = penjamin_labels.get(kd_pj) or str(row.get("png_jawab") or "Tidak diketahui")
        per_penjamin[pj] = per_penjamin.get(pj, 0) + cnt
        if masuk_row > 0:
            dokter = str(row.get("nm_dokter") or "Tidak diketahui")
            doc_map = masuk_per_dokter.setdefault(dokter, {})
            doc_map[pj] = doc_map.get(pj, 0) + masuk_row
        nm_bangsal = str(row.get("nm_bangsal") or "").strip()
        station_label = bangsal_to_station.get(nm_bangsal)
        if station_label is not None:
            station_counts[station_label] += cnt
        else:
            unknown_station += cnt

    if unknown_station > 0 or not station_counts:
        station_counts["Tidak diketahui"] = unknown_station

    tt_kosong = max(0, tt_aktif - pasien_dirawat)
    bor = round((pasien_dirawat / tt_aktif) * 100, 2) if tt_aktif > 0 else 0.0

    return {
        "tt_aktif": tt_aktif,
        "pasien_dirawat": pasien_dirawat,
        "tt_kosong": tt_kosong,
        "bor": bor,
        "masuk": masuk,
        "pulang": pulang_cnt,
        "lama": lama,
        "per_penjamin": per_penjamin,
        "ners_stations": station_counts,
        "masuk_per_dokter": masuk_per_dokter,
    }


def fetch_igd_summary(
    db: DatabaseManager,
    report_date: date,
    filters: dict[str, Any],
) -> dict[str, Any]:
    """Fetch daily ER (IGD) counts, shifts, triage zones, and penjamin breakdown."""
    date_str = report_date.isoformat()
    igd_poli = [str(x).strip() for x in filters.get("igd_poli", ["IGDK"]) if str(x).strip()] or ["IGDK"]
    shifts = filters.get("igd_shifts") or []
    penjamin_labels: dict[str, str] = {
        str(k): str(v) for k, v in (filters.get("penjamin_labels") or {}).items()
    }
    poli_ph = _in_placeholders(igd_poli)

    with db.session_cursor() as cursor:
        _set_read_only(cursor)

        # 1. Total + Ralan/Ranap + shifts in a single pass
        select_parts = [
            "COUNT(*) AS total",
            "SUM(CASE WHEN status_lanjut = 'Ralan' THEN 1 ELSE 0 END) AS total_ralan",
            "SUM(CASE WHEN status_lanjut = 'Ranap' THEN 1 ELSE 0 END) AS total_ranap",
        ]
        shift_params: list[Any] = []
        valid_shifts: list[tuple[str, str]] = []
        for idx, sh in enumerate(shifts):
            if not isinstance(sh, dict):
                continue
            start = str(sh.get("start") or "").strip()
            end = str(sh.get("end") or "").strip()
            label = str(sh.get("label") or f"Shift {idx + 1}").strip()
            if not start or not end:
                continue
            alias = f"s{idx}"
            valid_shifts.append((alias, label))
            select_parts.append(
                f"SUM(CASE WHEN TIME(jam_reg) BETWEEN %s AND %s THEN 1 ELSE 0 END) AS {alias}_total"
            )
            shift_params.extend([start, end])

        cursor.execute(
            f"SELECT {', '.join(select_parts)} FROM reg_periksa "
            f"WHERE tgl_registrasi = %s AND kd_poli IN ({poli_ph})",
            tuple([*shift_params, date_str, *igd_poli]),
        )
        base_row = cursor.fetchone() or {}

        # 2. Penjamin breakdown
        cursor.execute(
            f"SELECT rp.kd_pj, COALESCE(pj.png_jawab, rp.kd_pj) AS png_jawab, COUNT(*) AS total "
            f"FROM reg_periksa rp LEFT JOIN penjab pj ON rp.kd_pj = pj.kd_pj "
            f"WHERE rp.tgl_registrasi = %s AND rp.kd_poli IN ({poli_ph}) "
            f"GROUP BY rp.kd_pj, pj.png_jawab",
            tuple([date_str, *igd_poli]),
        )
        pj_rows = cursor.fetchall()

        # 3. Triage zones (sekunder + primer) with Ralan/Ranap split & filled triage count
        zones: dict[str, dict[str, int]] = {
            "hijau": {"total": 0, "ralan": 0, "ranap": 0},
            "kuning": {"total": 0, "ralan": 0, "ranap": 0},
            "resusitasi": {"total": 0, "ralan": 0, "ranap": 0},
            "kritis": {"total": 0, "ralan": 0, "ranap": 0},
        }
        zone_specs = (
            ("hijau", "data_triase_igdsekunder", "Zona Hijau"),
            ("kuning", "data_triase_igdsekunder", "Zona Kuning"),
            ("resusitasi", "data_triase_igdprimer", "Ruang Resusitasi"),
            ("kritis", "data_triase_igdprimer", "Ruang Kritis"),
        )
        for z_key, tbl, plan_name in zone_specs:
            cursor.execute(
                f"SELECT COUNT(DISTINCT rp.no_rawat) AS total, "
                f"COUNT(DISTINCT CASE WHEN rp.status_lanjut = 'Ralan' THEN rp.no_rawat END) AS ralan, "
                f"COUNT(DISTINCT CASE WHEN rp.status_lanjut = 'Ranap' THEN rp.no_rawat END) AS ranap "
                f"FROM reg_periksa rp JOIN {tbl} t ON rp.no_rawat = t.no_rawat "
                f"WHERE rp.tgl_registrasi = %s AND rp.kd_poli IN ({poli_ph}) AND t.plan = %s",
                tuple([date_str, *igd_poli, plan_name]),
            )
            z_row = cursor.fetchone() or {}
            zones[z_key] = {
                "total": int(z_row.get("total") or 0),
                "ralan": int(z_row.get("ralan") or 0),
                "ranap": int(z_row.get("ranap") or 0),
            }

        cursor.execute(
            f"SELECT COUNT(*) AS filled FROM reg_periksa rp "
            f"WHERE rp.tgl_registrasi = %s AND rp.kd_poli IN ({poli_ph}) "
            f"AND (EXISTS (SELECT 1 FROM data_triase_igdsekunder s WHERE s.no_rawat = rp.no_rawat) "
            f"  OR EXISTS (SELECT 1 FROM data_triase_igdprimer p WHERE p.no_rawat = rp.no_rawat))",
            tuple([date_str, *igd_poli]),
        )
        triage_row = cursor.fetchone() or {}

    total = int(base_row.get("total") or 0)
    with_triage = int(triage_row.get("filled") or 0)

    shift_list = [
        {"label": label, "total": int(base_row.get(f"{alias}_total") or 0)}
        for alias, label in valid_shifts
    ]
    per_penjamin: dict[str, int] = {}
    for row in pj_rows:
        kd_pj = str(row.get("kd_pj") or "-")
        label = penjamin_labels.get(kd_pj) or str(row.get("png_jawab") or kd_pj)
        per_penjamin[label] = per_penjamin.get(label, 0) + int(row.get("total") or 0)

    return {
        "total": total,
        "ralan": int(base_row.get("total_ralan") or 0),
        "ranap": int(base_row.get("total_ranap") or 0),
        "shifts": shift_list,
        "zones": zones,
        "triase_kosong": max(0, total - with_triage),
        "per_penjamin": per_penjamin,
    }


def fetch_daily_patient_summary(
    db: DatabaseManager,
    report_date: date,
    filters: dict[str, Any],
) -> dict[str, Any]:
    """Fetch combined Ralan, Ranap, and IGD daily summaries from Khanza (read-only)."""
    return {
        "ralan": fetch_ralan_summary(db, report_date, filters),
        "ranap": fetch_ranap_summary(db, report_date, filters),
        "igd": fetch_igd_summary(db, report_date, filters),
    }
