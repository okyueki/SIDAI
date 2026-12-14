"""Custom WA report template renderer with greeting/closing rotation and similarity guard."""

from __future__ import annotations

from datetime import date, datetime
from difflib import SequenceMatcher
import random
from typing import Any

SUPPORTED_PLACEHOLDERS: tuple[dict[str, str], ...] = (
    {"token": "{salam}", "desc": "Salam pembuka otomatis (dirotasi anti-template)"},
    {"token": "{penutup}", "desc": "Kalimat penutup otomatis (dirotasi anti-template)"},
    {"token": "{tanggal}", "desc": "Tanggal laporan (DD/MM/YYYY)"},
    {"token": "{jam}", "desc": "Jam render laporan (HH:MM)"},
    {"token": "{ralan_total}", "desc": "Total pasien Rawat Jalan"},
    {"token": "{ralan_penjamin}", "desc": "Rekap penjamin Rawat Jalan (1 baris)"},
    {"token": "{ralan_penjamin_bullets}", "desc": "Rekap penjamin Rawat Jalan (bullet multiline)"},
    {"token": "{ralan_poli}", "desc": "Rekap pasien per Poliklinik (1 baris)"},
    {"token": "{ralan_detail}", "desc": "Detail per Poliklinik & Dokter + Penjamin (multiline)"},
    {"token": "{ranap_ringkasan}", "desc": "Ringkasan TT, Dirawat, Kosong, BOR, Masuk, Pulang, Lama"},
    {"token": "{ranap_tt}", "desc": "Jumlah Tempat Tidur aktif"},
    {"token": "{ranap_dirawat}", "desc": "Jumlah pasien sedang dirawat"},
    {"token": "{ranap_kosong}", "desc": "Tempat tidur kosong"},
    {"token": "{ranap_bor}", "desc": "Persentase BOR (%)"},
    {"token": "{ranap_masuk}", "desc": "Pasien masuk Rawat Inap hari ini"},
    {"token": "{ranap_pulang}", "desc": "Pasien pulang Rawat Inap hari ini"},
    {"token": "{ranap_lama}", "desc": "Pasien lama masih dirawat"},
    {"token": "{ranap_penjamin}", "desc": "Rekap penjamin Rawat Inap (1 baris)"},
    {"token": "{ranap_penjamin_bullets}", "desc": "Rekap penjamin Rawat Inap (bullet multiline)"},
    {"token": "{ranap_ners}", "desc": "Rekap pasien per Ners Station (1 baris)"},
    {"token": "{ranap_ners_bullets}", "desc": "Rekap pasien per Ners Station (multiline)"},
    {"token": "{ranap_masuk_dokter}", "desc": "Rincian pasien masuk per Dokter (multiline)"},
    {"token": "{igd_total}", "desc": "Total pasien IGD"},
    {"token": "{igd_ralan}", "desc": "Pasien IGD status Ralan"},
    {"token": "{igd_ranap}", "desc": "Pasien IGD status Ranap"},
    {"token": "{igd_shifts}", "desc": "Rekap IGD per shift"},
    {"token": "{igd_zones}", "desc": "Rekap zona triase IGD (1 baris)"},
    {"token": "{igd_zones_detail}", "desc": "Detail zona triase IGD Ralan/Ranap (multiline)"},
    {"token": "{igd_triase_kosong}", "desc": "Jumlah pasien IGD tanpa triase"},
    {"token": "{igd_penjamin}", "desc": "Rekap penjamin IGD (1 baris)"},
    {"token": "{igd_penjamin_bullets}", "desc": "Rekap penjamin IGD (bullet multiline)"},
)


def _format_counts_inline(counts: dict[str, int] | list[dict[str, Any]], *, max_chars: int = 900) -> str:
    parts: list[str] = []
    if isinstance(counts, dict):
        items = [(str(k), int(v)) for k, v in counts.items()]
    else:
        items = [(str(item.get("nama") or "-"), int(item.get("total") or 0)) for item in counts]

    for label, total in items:
        if total <= 0 or not label.strip():
            continue
        parts.append(f"{label.strip()}: {total}")

    if not parts:
        return "-"
    text = " | ".join(parts)
    if len(text) <= max_chars:
        return text

    kept: list[str] = []
    current_len = 0
    for part in parts:
        extra = len(part) + (3 if kept else 0)
        if current_len + extra > max_chars - 4:
            break
        kept.append(part)
        current_len += extra
    return (" | ".join(kept) + " ...") if kept else parts[0][:max_chars]


def _format_bullets(counts: dict[str, int], *, skip_zero: bool = True) -> str:
    lines: list[str] = []
    for label, total in counts.items():
        val = int(total or 0)
        if skip_zero and val <= 0:
            continue
        lines.append(f"• {str(label).strip()}: {val}")
    return "\n".join(lines) if lines else "• -"


def _format_ralan_detail(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "• -"
    blocks: list[str] = []
    for row in rows:
        poli = str(row.get("nama_poliklinik") or "-")
        dokter = str(row.get("nama_dokter") or "-")
        total = int(row.get("total_pasien") or 0)
        pj_lines = [
            f"  • {pj}: {int(cnt)}"
            for pj, cnt in (row.get("per_penjamin") or {}).items()
            if int(cnt or 0) > 0
        ]
        block = [f"🏥 *{poli}*", f"👨‍⚕️ Dokter: {dokter}", f"👥 Pasien: {total}", *pj_lines]
        blocks.append("\n".join(block))
    return "\n──────────────\n".join(blocks)


def _format_ranap_masuk_dokter(masuk_per_dokter: dict[str, dict[str, int]]) -> str:
    if not masuk_per_dokter:
        return "• -"
    lines: list[str] = []
    for dokter, per_pj in masuk_per_dokter.items():
        lines.append(f"👨‍⚕️ *{dokter}*")
        for pj, cnt in (per_pj or {}).items():
            if int(cnt or 0) > 0:
                lines.append(f"• {pj}: {int(cnt)}")
    return "\n".join(lines) if lines else "• -"


def _zone_val(zones: dict[str, Any], key: str) -> tuple[int, int, int]:
    raw = zones.get(key)
    if isinstance(raw, dict):
        return int(raw.get("total") or 0), int(raw.get("ralan") or 0), int(raw.get("ranap") or 0)
    val = int(raw or 0)
    return val, 0, 0


def build_template_context(
    report_date: date,
    now: datetime,
    summaries: dict[str, Any],
    filters: dict[str, Any],
) -> dict[str, str]:
    """Build placeholder dictionary from Khanza daily summaries and custom labels."""
    ralan = summaries.get("ralan") or {}
    ranap = summaries.get("ranap") or {}
    igd = summaries.get("igd") or {}

    labels = {
        "tt": "Tempat Tidur",
        "dirawat": "Dirawat",
        "kosong": "Kosong",
        "bor": "BOR",
        "masuk": "Masuk",
        "pulang": "Pulang",
        "lama": "Lama",
    }
    raw_labels = filters.get("ranap_labels")
    if isinstance(raw_labels, dict):
        for k, v in raw_labels.items():
            cleaned = str(v or "").strip()
            if k in labels and cleaned:
                labels[k] = cleaned

    bor_str = f"{float(ranap.get('bor') or 0.0):.1f}"
    ranap_ringkasan = (
        f"{labels['tt']} {int(ranap.get('tt_aktif') or 0)} | "
        f"{labels['dirawat']} {int(ranap.get('pasien_dirawat') or 0)} | "
        f"{labels['kosong']} {int(ranap.get('tt_kosong') or 0)} | "
        f"{labels['bor']} {bor_str}% | "
        f"{labels['masuk']} {int(ranap.get('masuk') or 0)} | "
        f"{labels['pulang']} {int(ranap.get('pulang') or 0)} | "
        f"{labels['lama']} {int(ranap.get('lama') or 0)}"
    )

    zones = igd.get("zones") or {}
    h_tot, h_ral, h_ran = _zone_val(zones, "hijau")
    k_tot, k_ral, k_ran = _zone_val(zones, "kuning")
    r_tot, _, _ = _zone_val(zones, "resusitasi")
    kr_tot, _, _ = _zone_val(zones, "kritis")
    igd_zones = f"Hijau {h_tot} | Kuning {k_tot} | Resusitasi {r_tot} | Kritis {kr_tot}"
    igd_zones_detail = "\n".join(
        [
            f"🟢 Zona Hijau: {h_tot} | 🏥 Ralan: {h_ral} | 🛏️ Ranap: {h_ran}",
            f"🟡 Zona Kuning: {k_tot} | 🏥 Ralan: {k_ral} | 🛏️ Ranap: {k_ran}",
            f"🔴 Ruang Resusitasi: {r_tot}",
            f"⚠️ Ruang Kritis: {kr_tot}",
        ]
    )
    shifts = [
        {"nama": str(s.get("label") or "-"), "total": int(s.get("total") or 0)}
        for s in (igd.get("shifts") or [])
    ]

    ners_map = ranap.get("ners_stations") or {}
    ranap_ners_bullets = (
        "\n".join(f"• {str(k).strip()}: {int(v or 0)}" for k, v in ners_map.items())
        if ners_map
        else "• Tidak diketahui: 0"
    )

    return {
        "tanggal": report_date.strftime("%d/%m/%Y"),
        "jam": now.strftime("%H:%M"),
        "ralan_total": str(int(ralan.get("total") or 0)),
        "ralan_penjamin": _format_counts_inline(ralan.get("per_penjamin") or {}),
        "ralan_penjamin_bullets": _format_bullets(ralan.get("per_penjamin") or {}),
        "ralan_poli": _format_counts_inline(ralan.get("per_poli") or []),
        "ralan_detail": _format_ralan_detail(ralan.get("rows") or []),
        "ranap_ringkasan": ranap_ringkasan,
        "ranap_tt": str(int(ranap.get("tt_aktif") or 0)),
        "ranap_dirawat": str(int(ranap.get('pasien_dirawat') or 0)),
        "ranap_kosong": str(int(ranap.get("tt_kosong") or 0)),
        "ranap_bor": bor_str,
        "ranap_masuk": str(int(ranap.get("masuk") or 0)),
        "ranap_pulang": str(int(ranap.get("pulang") or 0)),
        "ranap_lama": str(int(ranap.get("lama") or 0)),
        "ranap_penjamin": _format_counts_inline(ranap.get("per_penjamin") or {}),
        "ranap_penjamin_bullets": _format_bullets(ranap.get("per_penjamin") or {}),
        "ranap_ners": _format_counts_inline(ners_map),
        "ranap_ners_bullets": ranap_ners_bullets,
        "ranap_masuk_dokter": _format_ranap_masuk_dokter(ranap.get("masuk_per_dokter") or {}),
        "igd_total": str(int(igd.get("total") or 0)),
        "igd_ralan": str(int(igd.get("ralan") or 0)),
        "igd_ranap": str(int(igd.get("ranap") or 0)),
        "igd_shifts": _format_counts_inline(shifts),
        "igd_zones": igd_zones,
        "igd_zones_detail": igd_zones_detail,
        "igd_triase_kosong": str(int(igd.get("triase_kosong") or 0)),
        "igd_penjamin": _format_counts_inline(igd.get("per_penjamin") or {}),
        "igd_penjamin_bullets": _format_bullets(igd.get("per_penjamin") or {}),
    }


def apply_placeholders(template: str, values: dict[str, str]) -> str:
    """Safely replace known ``{key}`` tokens without failing on literal braces."""
    rendered = template
    for key, val in values.items():
        rendered = rendered.replace("{" + key + "}", val)
    return rendered


def compute_max_similarity(text: str, recent_previews: list[str]) -> float:
    """Return max SequenceMatcher similarity ratio against recent sent messages."""
    if not recent_previews:
        return 0.0
    return max(SequenceMatcher(None, text, prev).ratio() for prev in recent_previews)


def render_with_similarity_guard(
    body_template: str,
    greetings: list[str],
    closings: list[str],
    context: dict[str, str],
    recent_previews: list[str],
    *,
    threshold: float = 0.85,
    rng: random.Random | None = None,
) -> tuple[str, float]:
    """Render template rotating greeting/closing to keep similarity below threshold."""
    rand = rng or random.SystemRandom()
    g_pool = list(dict.fromkeys([g.strip() for g in greetings if g.strip()])) or [""]
    c_pool = list(dict.fromkeys([c.strip() for c in closings if c.strip()])) or [""]

    pairs = [(g, c) for g in g_pool for c in c_pool]
    rand.shuffle(pairs)
    candidates = pairs[:12]

    best_text = ""
    best_score = 1.0
    for greeting, closing in candidates:
        merged = {**context, "salam": greeting, "penutup": closing}
        text = apply_placeholders(body_template, merged).strip()
        score = compute_max_similarity(text, recent_previews)
        if score < best_score:
            best_score = score
            best_text = text
        if score <= threshold:
            return text, round(score, 4)

    return best_text, round(best_score, 4)
