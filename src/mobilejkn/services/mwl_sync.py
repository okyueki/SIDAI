"""Orthanc Modality Worklist (MWL) sync engine and pure-Python DICOM Part 10 .wl writer."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
import json
import os
from pathlib import Path
import re
import struct
from typing import Any
import unicodedata
import zlib

from mobilejkn.config import MwlConfig
from mobilejkn.db.connection import DatabaseManager
from mobilejkn.satusehat.repository import fmt_date_key, fmt_time_key
from mobilejkn.services.sync_engine import SyncEvent

_MODALITY_RE = re.compile(r"\(([A-Z]{2,3})\)\s*$")
_SAFE_ORDER_RE = re.compile(r"[^a-zA-Z0-9_-]")
_FOUR_BYTE_LEN_VRS = frozenset({"OB", "OD", "OF", "OL", "OV", "OW", "SQ", "UC", "UN", "UR", "UT"})

_MWL_SQL = (
    "SELECT pr.noorder, pr.no_rawat, r.no_rkm_medis, p.nm_pasien, p.tgl_lahir, p.jk, "
    "jpr.kd_jenis_prw, jpr.nm_perawatan, pr.tgl_permintaan, "
    "IF(pr.jam_permintaan='00:00:00', '', pr.jam_permintaan) AS jam_permintaan, "
    "d.nm_dokter, pol.nm_poli, pr.diagnosa_klinis "
    "FROM permintaan_radiologi pr "
    "INNER JOIN reg_periksa r ON pr.no_rawat = r.no_rawat "
    "INNER JOIN pasien p ON r.no_rkm_medis = p.no_rkm_medis "
    "INNER JOIN permintaan_pemeriksaan_radiologi ppr ON pr.noorder = ppr.noorder "
    "INNER JOIN jns_perawatan_radiologi jpr ON jpr.kd_jenis_prw = ppr.kd_jenis_prw "
    "INNER JOIN dokter d ON pr.dokter_perujuk = d.kd_dokter "
    "INNER JOIN poliklinik pol ON r.kd_poli = pol.kd_poli "
    "WHERE pr.tgl_permintaan >= CURDATE() - INTERVAL %s DAY "
    "AND pr.tgl_sampel <> '0000-00-00' "
    "ORDER BY pr.tgl_permintaan DESC, pr.jam_permintaan DESC"
)


@dataclass
class MwlSyncSummary:
    """Counters and row items for one Modality Worklist cycle."""

    processed: int = 0
    succeeded: int = 0
    skipped: int = 0
    failed: int = 0
    items: list[dict[str, Any]] = field(default_factory=list)


def _to_ascii(raw: Any, *, upper: bool = False, max_len: int = 0) -> str:
    text = unicodedata.normalize("NFKD", str(raw or "").strip())
    cleaned = text.encode("ascii", "ignore").decode("ascii")
    if upper:
        cleaned = cleaned.upper()
    if max_len > 0:
        cleaned = cleaned[:max_len]
    return cleaned


def _fmt_dicom_date(raw: Any) -> str:
    d = fmt_date_key(raw)
    if not d or d.startswith("0000"):
        return ""
    digits = "".join(ch for ch in d if ch.isdigit())
    return digits if len(digits) == 8 else ""


def _fmt_dicom_time(raw: Any) -> str:
    parts = ["".join(ch for ch in p if ch.isdigit()) for p in fmt_time_key(raw).split(":")]
    return "".join(p.zfill(2) for p in (parts + ["00", "00"])[:3])[:6]


def extract_modality(nm_perawatan: Any) -> str:
    """Extract trailing modality code like '(CR)' from procedure name, defaulting to 'OT'."""
    m = _MODALITY_RE.search(str(nm_perawatan or "").strip())
    return m.group(1).upper() if m else "OT"


def load_modality_aet_map(explicit_path: str | Path | None = None) -> dict[str, str]:
    """Load modality -> Station AET mapping from ``modality_aet.json`` if available."""
    candidates: list[Path] = []
    if explicit_path:
        candidates.append(Path(explicit_path))
    candidates.extend([Path("/app/data/modality_aet.json"), Path("data/modality_aet.json")])
    for path in candidates:
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(raw, dict):
            continue
        mapping: dict[str, str] = {}
        for mod, entry in raw.items():
            if isinstance(entry, dict) and entry.get("aet"):
                mapping[str(mod).strip().upper()] = str(entry["aet"]).strip()
            elif isinstance(entry, str) and entry.strip():
                mapping[str(mod).strip().upper()] = entry.strip()
        return mapping
    return {}


def _encode_elem(group: int, elem: int, vr: str, value: bytes | str) -> bytes:
    raw = value.encode("ascii", "ignore") if isinstance(value, str) else value
    if len(raw) % 2 == 1:
        raw += b"\x00" if vr in {"UI", "OB"} else b" "
    vr_bytes = vr.encode("ascii")
    if vr in _FOUR_BYTE_LEN_VRS:
        return struct.pack("<HH2sHI", group, elem, vr_bytes, 0, len(raw)) + raw
    return struct.pack("<HH2sH", group, elem, vr_bytes, len(raw)) + raw


def build_mwl_dicom_bytes(
    row: dict[str, Any],
    *,
    station_aet: str,
    modality: str,
    accession: str,
    today: date | None = None,
) -> bytes:
    """Encode a DICOM Part 10 Modality Worklist (.wl) file in Explicit VR Little Endian."""
    ref_day = (today or date.today()).strftime("%Y%m%d")
    uid_crc = zlib.crc32(accession.encode("ascii", "ignore")) & 0xFFFFFFFF
    study_uid = f"1.2.840.10008.5.1.4.1.1.4.{ref_day}.{uid_crc}"

    jk = str(row.get("jk") or "").strip().upper()
    sex = "M" if jk == "L" else ("F" if jk == "P" else "")
    tgl_lahir = _fmt_dicom_date(row.get("tgl_lahir"))
    tgl_dicom = _fmt_dicom_date(row.get("tgl_permintaan")) or ref_day
    jam_dicom = _fmt_dicom_time(row.get("jam_permintaan"))

    nm_pasien = _to_ascii(row.get("nm_pasien"), upper=True, max_len=64)
    nm_dokter = _to_ascii(row.get("nm_dokter"), upper=True, max_len=64)
    nm_perawatan = _to_ascii(row.get("nm_perawatan"), max_len=64)
    nm_poli = _to_ascii(row.get("nm_poli"), max_len=16)
    diagnosa = _to_ascii(row.get("diagnosa_klinis"), max_len=64)
    mrn = _to_ascii(row.get("no_rkm_medis"), max_len=64)
    aet = _to_ascii(station_aet or "ORTHANC", max_len=16) or "ORTHANC"

    meta_body = b"".join(
        [
            _encode_elem(0x0002, 0x0001, "OB", b"\x00\x01"),
            _encode_elem(0x0002, 0x0002, "UI", "1.2.840.10008.3.1.2.1.1"),
            _encode_elem(0x0002, 0x0003, "UI", study_uid),
            _encode_elem(0x0002, 0x0010, "UI", "1.2.840.10008.1.2.1"),
        ]
    )
    meta_hdr = _encode_elem(0x0002, 0x0000, "UL", struct.pack("<I", len(meta_body)))

    sps_item_body = b"".join(
        [
            _encode_elem(0x0008, 0x0060, "CS", modality),
            _encode_elem(0x0040, 0x0001, "AE", aet),
            _encode_elem(0x0040, 0x0002, "DA", tgl_dicom),
            _encode_elem(0x0040, 0x0003, "TM", jam_dicom),
            _encode_elem(0x0040, 0x0006, "PN", nm_dokter),
            _encode_elem(0x0040, 0x0007, "LO", nm_perawatan),
            _encode_elem(0x0040, 0x0009, "SH", accession),
            _encode_elem(0x0040, 0x0010, "SH", nm_poli),
        ]
    )
    sps_item = struct.pack("<HHI", 0xFFFE, 0xE000, len(sps_item_body)) + sps_item_body

    dataset = b"".join(
        [
            _encode_elem(0x0008, 0x0005, "CS", "ISO_IR 6"),
            _encode_elem(0x0008, 0x0050, "SH", accession),
            _encode_elem(0x0010, 0x0010, "PN", nm_pasien),
            _encode_elem(0x0010, 0x0020, "LO", mrn),
            _encode_elem(0x0010, 0x0030, "DA", tgl_lahir),
            _encode_elem(0x0010, 0x0040, "CS", sex),
            _encode_elem(0x0020, 0x000D, "UI", study_uid),
            _encode_elem(0x0032, 0x1060, "LO", nm_perawatan),
            _encode_elem(0x0040, 0x0100, "SQ", sps_item),
            _encode_elem(0x0040, 0x1001, "SH", accession),
            _encode_elem(0x0040, 0x1002, "LO", diagnosa),
        ]
    )

    return (b"\x00" * 128) + b"DICM" + meta_hdr + meta_body + dataset


def _build_accession(row: dict[str, Any]) -> str:
    raw_acc = f"{str(row.get('noorder') or '').replace('PR', '')}{str(row.get('kd_jenis_prw') or '')}"
    return _SAFE_ORDER_RE.sub("_", raw_acc).strip("_")


def _mwl_item(
    row: dict[str, Any],
    accession: str,
    modality: str,
    station_aet: str,
    status: str,
    pesan: str,
) -> dict[str, Any]:
    return {
        "noorder": accession,
        "no_rawat": str(row.get("no_rawat") or "").strip(),
        "no_rkm_medis": str(row.get("no_rkm_medis") or "").strip(),
        "nm_pasien": str(row.get("nm_pasien") or "").strip(),
        "nm_perawatan": str(row.get("nm_perawatan") or "").strip(),
        "tgl_permintaan": fmt_date_key(row.get("tgl_permintaan")),
        "jam_permintaan": fmt_time_key(row.get("jam_permintaan")),
        "modality": modality,
        "station_aet": station_aet,
        "status": status,
        "pesan": pesan,
    }


class MwlSyncEngine:
    """Generates Orthanc Modality Worklist (.wl) files from Khanza radiology orders."""

    def __init__(self, db: DatabaseManager, config: MwlConfig) -> None:
        self._db = db
        self._config = config

    def _fetch_orders(self) -> list[dict[str, Any]]:
        with self._db.get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(_MWL_SQL, (int(self._config.lookback_days),))
                return list(cursor.fetchall() or [])

    def inspect_status(self) -> MwlSyncSummary:
        """Read-only inspection of current radiology orders vs existing .wl files."""
        summary = MwlSyncSummary()
        wl_dir = Path(self._config.worklist_dir.strip() or "/app/worklists")
        aet_map = load_modality_aet_map(self._config.modality_aet_path.strip() or None)
        for row in self._fetch_orders():
            accession = _build_accession(row)
            if not accession:
                continue
            summary.processed += 1
            modality = extract_modality(row.get("nm_perawatan"))
            station_aet = aet_map.get(modality, self._config.default_aet.strip() or "ORTHANC")
            exists = (wl_dir / f"{accession}.wl").is_file()
            if exists:
                summary.succeeded += 1
                status, pesan = "ok", f"File {accession}.wl siap di {wl_dir}"
            else:
                summary.skipped += 1
                status, pesan = "pending", "Belum dibuat (.wl belum ada)"
            if len(summary.items) < 200:
                summary.items.append(_mwl_item(row, accession, modality, station_aet, status, pesan))
        return summary

    def run_cycle(
        self,
        *,
        force: bool = False,
        on_event: Callable[[SyncEvent], None] | None = None,
    ) -> MwlSyncSummary:
        summary = MwlSyncSummary()
        if not force and not self._config.enabled:
            return summary

        wl_dir = Path(self._config.worklist_dir.strip() or "/app/worklists")
        wl_dir.mkdir(parents=True, exist_ok=True)
        aet_map = load_modality_aet_map(self._config.modality_aet_path.strip() or None)
        rows = self._fetch_orders()

        for row in rows:
            summary.processed += 1
            accession = _build_accession(row)
            if not accession:
                summary.skipped += 1
                continue

            modality = extract_modality(row.get("nm_perawatan"))
            station_aet = aet_map.get(modality, self._config.default_aet.strip() or "ORTHANC")
            wl_path = wl_dir / f"{accession}.wl"
            if wl_path.exists():
                summary.skipped += 1
                if len(summary.items) < 200:
                    summary.items.append(
                        _mwl_item(row, accession, modality, station_aet, "skip", "File .wl sudah ada, dilewati")
                    )
                continue

            tmp_path = wl_dir / f".{accession}.wl.tmp"
            try:
                payload = build_mwl_dicom_bytes(
                    row,
                    station_aet=station_aet,
                    modality=modality,
                    accession=accession,
                )
                tmp_path.write_bytes(payload)
                os.replace(tmp_path, wl_path)
            except Exception as exc:
                tmp_path.unlink(missing_ok=True)
                summary.failed += 1
                if len(summary.items) < 200:
                    summary.items.append(
                        _mwl_item(row, accession, modality, station_aet, "gagal", str(exc))
                    )
                if on_event is not None:
                    on_event(
                        SyncEvent(
                            level="warning",
                            message=f"MWL {accession} gagal: {exc}",
                            timestamp=datetime.now(),
                            category="mwl",
                            no_rawat=str(row.get("no_rawat") or "").strip() or None,
                        )
                    )
            else:
                summary.succeeded += 1
                if len(summary.items) < 200:
                    summary.items.append(
                        _mwl_item(row, accession, modality, station_aet, "ok", f"Modality: {modality} | AET: {station_aet}")
                    )
                if on_event is not None:
                    on_event(
                        SyncEvent(
                            level="success",
                            message=f"MWL {accession}.wl ({modality} | AET: {station_aet})",
                            timestamp=datetime.now(),
                            category="mwl",
                            no_rawat=str(row.get("no_rawat") or "").strip() or None,
                        )
                    )

        if on_event is not None and summary.processed > 0:
            on_event(
                SyncEvent(
                    level="info" if summary.failed == 0 else "warning",
                    message=(
                        f"MWL selesai: {summary.succeeded} dibuat, "
                        f"{summary.skipped} dilewati, {summary.failed} gagal."
                    ),
                    timestamp=datetime.now(),
                    category="mwl",
                )
            )
        return summary
