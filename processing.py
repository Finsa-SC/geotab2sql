"""
processing.py
==============
Migrasi peta GeoTab (.TAB) kabupaten Wonosobo -> PostgreSQL (PostGIS) secara LANGSUNG
(tanpa generate file .sql perantara), untuk tabel: map_kelurahan, map_blok,
map_bidang, map_bangunan, map_jalan, map_sungai.

Pola nama file (hasil observasi ogrinfo):
  - "<10 digit>.TAB"     -> level BIDANG (field: d_nop [18/21 digit], d_luas)
  - "<10 digit>bl.TAB"   -> level BLOK   (field: d_blok [13 digit])
  - "<10 digit>bg.TAB"   -> level BANGUNAN (field: d_nop [21 karakter])
  - "<10 digit>jl.TAB"   -> level JALAN  (field: d_nm_jln, d_lbr_jln, variasi
                            nama field tipe: d_tipe_jln/d_type_jln/d_type/dst)
  - "<10 digit>sg.TAB"   -> level SUNGAI (field: d_nm_sng/d_nm, d_lbr_sng/d_lbr_jln,
                            variasi nama field tipe sama seperti jalan)
  - "<7 digit>.TAB"      -> INDEX NAMA KELURAHAN per kecamatan
                            (field: D_KD_KEL [10 digit], D_NM_KEL [nama asli])
                            Berisi daftar LENGKAP kelurahan dalam 1 kecamatan,
                            termasuk yang tidak punya file bidang/blok sendiri.
  - selain itu (si/tx, dst) -> DI LUAR SCOPE, dilewati.

10 digit di awal nama file = kd_propinsi(2) + kd_dati2(2) + kd_kecamatan(3) + kd_kelurahan(3)

NOP standar 18 digit:
  kd_propinsi(2) + kd_dati2(2) + kd_kecamatan(3) + kd_kelurahan(3)
  + kd_blok(3) + no_urut(4) + kd_jns_op(1)

NOP bangunan 21 karakter = NOP standar 18 digit + 3 digit nomor urut bangunan.

Kode blok 13 digit (field d_blok):
  kd_propinsi(2) + kd_dati2(2) + kd_kecamatan(3) + kd_kelurahan(3) + kd_blok(3)

Batas KELURAHAN tidak punya file sendiri -> dibuat dengan men-dissolve (union)
seluruh geometri BLOK dalam satu file kelurahan (kalau blok tidak ada, fallback
ke union seluruh geometri BIDANG).

CATATAN PENTING SOAL PROYEKSI:
  File .TAB sumber TIDAK semuanya dalam CRS yang sama. Sebagian pakai proyeksi
  TM-3 (Transverse Mercator, central meridian 111 derajat, satuan meter) khas
  peta kadaster BPN, sebagian lagi (minoritas) sudah dalam WGS84 geografis
  (satuan derajat). Kode di bawah SELALU membaca CRS asli dari tiap file
  (layer.GetSpatialRef()) dan men-transform ke EPSG:4326 kalau perlu -
  TIDAK hardcode asumsi "semua sudah 4326".

Requirement:
    pip install psycopg2-binary GDAL python-dotenv --break-system-packages
    (GDAL versi python harus sama dengan versi gdal/ogr2ogr yang terpasang di sistem)

Contoh pemakaian:
    python processing.py \\
        --source ./peta \\
        --dsn "postgresql://miko:PASSWORD@localhost:5432/wonosobo_smartgis" \\
        --user-id 1
"""

from __future__ import annotations

import argparse
import csv
import glob
import logging
import os
import re
from dataclasses import dataclass

import psycopg2
import psycopg2.extras
from osgeo import ogr, osr

ogr.UseExceptions()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("migrasi_wonosobo")

# ---------------------------------------------------------------------------
# Pola nama file
# ---------------------------------------------------------------------------
RE_BIDANG = re.compile(r"^(\d{10})\.TAB$", re.IGNORECASE)
RE_BLOK = re.compile(r"^(\d{10})BL\.TAB$", re.IGNORECASE)
RE_KELURAHAN_INDEX = re.compile(r"^(\d{7})\.TAB$", re.IGNORECASE)
RE_BANGUNAN = re.compile(r"^(\d{10})BG\.TAB$", re.IGNORECASE)
RE_BANGUNAN_ANEH = re.compile(r"^\d+BG\.TAB$", re.IGNORECASE)  # untuk deteksi nama file bg yang jumlah digitnya salah
RE_JALAN = re.compile(r"^(\d{10})JL\.TAB$", re.IGNORECASE)
RE_SUNGAI = re.compile(r"^(\d{10})SG\.TAB$", re.IGNORECASE)

NOP_LEN = 18
KODE_BLOK_LEN = 13
KODE10_LEN = 10

# ---------------------------------------------------------------------------
# CRS target: selalu WGS84 (EPSG:4326), urutan sumbu lon/lat (bukan lat/lon)
# ---------------------------------------------------------------------------
WGS84_SRS = osr.SpatialReference()
WGS84_SRS.ImportFromEPSG(4326)
WGS84_SRS.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)


@dataclass
class KodeWilayah:
    kd_propinsi: str
    kd_dati2: str
    kd_kecamatan: str
    kd_kelurahan: str


def parse_kode_dari_nama_file(kode10: str) -> KodeWilayah:
    """10 digit awal nama file -> PP DD KKK KKK."""
    return KodeWilayah(
        kd_propinsi=kode10[0:2],
        kd_dati2=kode10[2:4],
        kd_kecamatan=kode10[4:7],
        kd_kelurahan=kode10[7:10],
    )


def parse_nop(nop_raw: str | None, kode_wilayah_file: KodeWilayah):
    """
    Parsing NOP dengan aturan bisnis (dikonfirmasi tim lapangan):
      - NOP kosong/tidak ada sama sekali -> SKIP (return None)
      - kd_jns_op (karakter terakhir NOP) berupa strip "-" ASLI dari data -> SKIP
      - SELAIN itu, NOP TETAP DIIKUTSERTAKAN walau formatnya rusak/human error
        (kurang digit, ada huruf nyempil, dll) - selama NOP-nya ada isinya.

    Kalau NOP bisa diparse terstruktur (17 atau 18 digit murni), field-field
    diambil dari situ seperti biasa. Kalau NOP rusak/tidak terstruktur tapi
    tetap ada isinya, kode wilayah (propinsi/dati2/kecamatan/kelurahan)
    diambil dari NAMA FILE (lebih bisa diandalkan daripada NOP yang rusak),
    sedangkan kd_blok/no_urut/kd_jns_op diisi placeholder "-", dan NOP asli
    (apa adanya, termasuk kalau ada huruf) tetap disimpan di kolom nop untuk
    keperluan audit.

    PENTING: placeholder "-" untuk kasus 17-digit (kd_jns_op memang tidak ada
    di sumber) TIDAK dianggap sebagai aturan skip strip - itu beda dari kasus
    strip ASLI yang eksplisit ada di data 18-karakter.
    """
    if not nop_raw:
        return None
    nop = nop_raw.strip()
    if not nop:
        return None

    # Coba parsing terstruktur dulu (NOP normal 18 digit, atau 17 digit
    # kalau kd_jns_op memang tidak diisi di sumber).
    if len(nop) == NOP_LEN:
        bagian_depan, kd_jns_op = nop[:-1], nop[-1]

        if kd_jns_op == "-":
            return None  # aturan bisnis: kd_jns_op strip ASLI dari data -> skip

        if bagian_depan.isdigit():
            return {
                "kd_propinsi": bagian_depan[0:2],
                "kd_dati2": bagian_depan[2:4],
                "kd_kecamatan": bagian_depan[4:7],
                "kd_kelurahan": bagian_depan[7:10],
                "kd_blok": bagian_depan[10:13],
                "no_urut": bagian_depan[13:17],
                "kd_jns_op": kd_jns_op,
                "nop": nop,
            }
        # bagian_depan bukan digit murni (human error) -> lanjut ke fallback

    elif len(nop) == NOP_LEN - 1:
        # kd_jns_op MEMANG TIDAK ADA di sumber (bukan strip, cuma hilang).
        # Placeholder "-" di sini TIDAK dianggap sebagai aturan skip strip,
        # karena ini bukan strip asli dari data, cuma penanda "tidak diisi".
        if nop.isdigit():
            return {
                "kd_propinsi": nop[0:2],
                "kd_dati2": nop[2:4],
                "kd_kecamatan": nop[4:7],
                "kd_kelurahan": nop[7:10],
                "kd_blok": nop[10:13],
                "no_urut": nop[13:17],
                "kd_jns_op": "-",
                "nop": nop,
            }
        # bagian bukan digit murni (human error) -> lanjut ke fallback

    # Fallback: NOP ada isinya tapi tidak bisa diparse terstruktur secara
    # normal. Tetap diikutsertakan sesuai aturan bisnis, kode wilayah pakai
    # data dari nama file, field lain diisi placeholder.
    if nop[-1] == "-":
        return None  # tetap terapkan aturan skip kd_jns_op strip ASLI di fallback

    return {
        "kd_propinsi": kode_wilayah_file.kd_propinsi,
        "kd_dati2": kode_wilayah_file.kd_dati2,
        "kd_kecamatan": kode_wilayah_file.kd_kecamatan,
        "kd_kelurahan": kode_wilayah_file.kd_kelurahan,
        "kd_blok": "-",
        "no_urut": "-",
        "kd_jns_op": "-",
        "nop": nop,
    }


def parse_kode_blok(kode_raw: str | None):
    """Kode blok 13 digit -> PP DD KKK KKK BBB. None kalau tidak valid."""
    if not kode_raw:
        return None
    kode = kode_raw.strip()
    if not kode.isdigit():
        return None
    kode = kode.zfill(KODE_BLOK_LEN)
    if len(kode) != KODE_BLOK_LEN:
        return None
    return {
        "kd_propinsi": kode[0:2],
        "kd_dati2": kode[2:4],
        "kd_kecamatan": kode[4:7],
        "kd_kelurahan": kode[7:10],
        "kd_blok": kode[10:13],
    }


def parse_kode10(kode_raw: str | None):
    """Kode kelurahan 10 digit (D_KD_KEL) -> PP DD KKK KKK. None kalau tidak valid."""
    if not kode_raw:
        return None
    kode = kode_raw.strip()
    if len(kode) != KODE10_LEN or not kode.isdigit():
        return None
    return {
        "kd_propinsi": kode[0:2],
        "kd_dati2": kode[2:4],
        "kd_kecamatan": kode[4:7],
        "kd_kelurahan": kode[7:10],
    }


def parse_nop_bangunan(nop_raw: str | None, kode_wilayah_file: KodeWilayah):
    """
    NOP bangunan 21 karakter = NOP standar 18 digit + 3 digit nomor urut
    bangunan (1 bidang bisa punya beberapa bangunan). Kolom nop di tabel
    map_bangunan cukup varchar, jadi 21 karakter penuh disimpan apa adanya
    di kolom nop, sedangkan field terstruktur (kd_propinsi dst) diambil
    dari 18 digit pertama.

    Aturan bisnis TERBARU: TIDAK ADA yang di-skip lagi (termasuk NOP kosong).
      - NOP kosong -> tetap masuk, kode wilayah dari nama file,
        kd_blok/no_urut/kd_jns_op = "-", nop = "0".
      - NOP ada tapi rusak/bukan 21 digit -> tetap masuk lewat fallback
        (kode wilayah dari nama file, sisanya "-"), nop asli disimpan apa adanya.
      - NOP 21 digit normal -> diparse terstruktur seperti biasa.

    Fungsi ini SELALU mengembalikan dict, tidak pernah None.
    """
    nop = (nop_raw or "").strip()

    if not nop:
        return {
            "kd_propinsi": kode_wilayah_file.kd_propinsi,
            "kd_dati2": kode_wilayah_file.kd_dati2,
            "kd_kecamatan": kode_wilayah_file.kd_kecamatan,
            "kd_kelurahan": kode_wilayah_file.kd_kelurahan,
            "kd_blok": "-",
            "no_urut": "-",
            "kd_jns_op": "-",
            "nop": "0",
        }

    if len(nop) >= NOP_LEN and nop[:NOP_LEN].isdigit():
        depan18 = nop[:NOP_LEN]
        return {
            "kd_propinsi": depan18[0:2],
            "kd_dati2": depan18[2:4],
            "kd_kecamatan": depan18[4:7],
            "kd_kelurahan": depan18[7:10],
            "kd_blok": depan18[10:13],
            "no_urut": depan18[13:17],
            "kd_jns_op": depan18[17:18],
            "nop": nop,
        }

    # Fallback: tidak bisa diparse terstruktur, tapi ada isinya -> tetap masuk
    return {
        "kd_propinsi": kode_wilayah_file.kd_propinsi,
        "kd_dati2": kode_wilayah_file.kd_dati2,
        "kd_kecamatan": kode_wilayah_file.kd_kecamatan,
        "kd_kelurahan": kode_wilayah_file.kd_kelurahan,
        "kd_blok": "-",
        "no_urut": "-",
        "kd_jns_op": "-",
        "nop": nop,
    }


def pecah_jadi_polygon(geom: "ogr.Geometry | None") -> list:
    """
    Paksa geometry jadi list Polygon murni (wajib Polygon, bukan Multi/Line/dll):
      - Polygon      -> [geom]
      - MultiPolygon -> [tiap sub-polygon dipisah jadi baris sendiri]
      - tipe lain    -> [] (dilewati / dianggap tidak valid)
    """
    if geom is None:
        return []
    gtype = ogr.GT_Flatten(geom.GetGeometryType())
    if gtype == ogr.wkbPolygon:
        return [geom]
    if gtype == ogr.wkbMultiPolygon:
        return [geom.GetGeometryRef(i) for i in range(geom.GetGeometryCount())]
    return []


def bersihkan_geometri(geom: "ogr.Geometry | None") -> "ogr.Geometry | None":
    """
    Validasi & bersihkan geometri (perbaiki self-intersection/ring rusak dsb).
    Return None kalau geometri tidak bisa diselamatkan (invalid/kosong).
    """
    if geom is None:
        return None
    if not geom.IsValid():
        geom = geom.Buffer(0)
    if geom is None or geom.IsEmpty():
        return None
    return geom


def pecah_jadi_linestring(geom: "ogr.Geometry | None") -> list:
    """
    Paksa geometry jadi list LineString murni (untuk data jalan/sungai):
      - LineString      -> [geom]
      - MultiLineString -> [tiap sub-garis dipisah jadi baris sendiri]
      - tipe lain       -> [] (dilewati / dianggap tidak valid)
    """
    if geom is None:
        return []
    gtype = ogr.GT_Flatten(geom.GetGeometryType())
    if gtype == ogr.wkbLineString:
        return [geom]
    if gtype == ogr.wkbMultiLineString:
        return [geom.GetGeometryRef(i) for i in range(geom.GetGeometryCount())]
    return []


def bersihkan_geometri_garis(geom: "ogr.Geometry | None") -> "ogr.Geometry | None":
    """
    Validasi geometri garis. Beda dari bersihkan_geometri (polygon): TIDAK
    pakai Buffer(0) karena itu operasi khusus polygon (bisa merusak garis
    jadi bentuk lain). Untuk garis, self-intersection itu wajar/valid secara
    OGC (bukan cuma untuk polygon), jadi cukup cek kosong/None saja.
    """
    if geom is None:
        return None
    if geom.IsEmpty():
        return None
    return geom


def ambil_field_aman(feat: "ogr.Feature", nama_field: str):
    """
    Ambil nilai field dari feature dengan aman. Beberapa file .TAB ternyata
    punya skema field yang tidak konsisten (field yang sama tidak selalu
    ada di semua file sejenis) - GetField() biasa akan raise KeyError kalau
    field-nya tidak ada di skema file itu. Fungsi ini return None saja
    kalau field tidak ditemukan, bukan crash.
    """
    idx = feat.GetFieldIndex(nama_field)
    if idx == -1:
        return None
    return feat.GetField(idx)


# Nilai valid untuk kolom tipe_jalan / tipe (sungai) sesuai CHECK constraint
TIPE_JALAN_VALID = {"arteri", "kolektor", "lokal", "lingkungan", "tol"}
TIPE_SUNGAI_VALID = {"sungai", "saluran_irigasi", "saluran_drainase", "danau"}

# Pola regex untuk MENEMUKAN field apapun yang berkaitan dengan "tipe/type",
# tanpa hardcode nama field spesifik - soalnya penamaan field di sumber data
# ternyata sangat bervariasi antar file (d_tipe_jln, d_type_jln, d_type, dst)
# dan bisa saja ada variasi lain yang belum ketemu.
POLA_FIELD_TIPE = re.compile(r"tipe|type", re.IGNORECASE)


def cari_nilai_tipe_valid(feat: "ogr.Feature", nilai_valid: set[str]) -> str | None:
    """
    Scan SEMUA field yang ada di feature (bukan cek nama tertentu), cari yang
    namanya mengandung 'tipe'/'type' (regex, case-insensitive). Kalau nilainya
    ada isi dan cocok dengan nilai_valid (sesuai CHECK constraint tabel),
    kembalikan nilai itu. Kalau tidak ada field yang cocok / isinya tidak
    valid, return None (fallback ditentukan oleh pemanggil).
    """
    defn = feat.GetDefnRef()
    for i in range(defn.GetFieldCount()):
        nama_field = defn.GetFieldDefn(i).GetNameRef()
        if not POLA_FIELD_TIPE.search(nama_field):
            continue
        nilai = feat.GetField(i)
        if nilai is None:
            continue
        nilai_bersih = str(nilai).strip().lower()
        if nilai_bersih in nilai_valid:
            return nilai_bersih
    return None


def tentukan_tipe_jalan(feat: "ogr.Feature") -> str:
    """
    Tentukan tipe_jalan dengan prioritas:
      1. Field apapun yang namanya mengandung 'tipe'/'type' (regex) - kalau
         ada isinya DAN valid sesuai CHECK constraint -> pakai itu.
      2. Kalau tidak ketemu -> cek d_kd_jln, kalau 0 (atau tidak ada) -> 'lokal'.
      3. Fallback akhir -> 'lokal'.
    """
    nilai = cari_nilai_tipe_valid(feat, TIPE_JALAN_VALID)
    if nilai:
        return nilai

    kode = ambil_field_aman(feat, "d_kd_jln")
    if kode is None or kode == 0:
        return "lokal"

    # Kode selain 0 belum ada mapping-nya - fallback aman ke 'lokal'.
    return "lokal"


def tentukan_tipe_sungai(feat: "ogr.Feature") -> str:
    """
    Tentukan tipe (map_sungai) dengan prioritas:
      1. Field apapun yang namanya mengandung 'tipe'/'type' (regex) - kalau
         ada isinya DAN valid sesuai CHECK constraint -> pakai itu.
      2. Kalau tidak ketemu / kosong -> default 'sungai'.
    """
    nilai = cari_nilai_tipe_valid(feat, TIPE_SUNGAI_VALID)
    if nilai:
        return nilai
    return "sungai"


# Nama field untuk nama & lebar sungai ternyata juga bervariasi antar file
# (d_nm_sng vs d_nm, d_lbr_sng vs d_lbr_jln yang salah ketik) - dicek
# berurutan sesuai prioritas.
FIELD_NAMA_SUNGAI_KANDIDAT = ["d_nm_sng", "d_nm"]
FIELD_LEBAR_SUNGAI_KANDIDAT = ["d_lbr_sng", "d_lbr_jln"]


def ambil_field_kandidat(feat: "ogr.Feature", daftar_nama_field: list[str]):
    """Coba beberapa kemungkinan nama field berurutan, pakai yang pertama ketemu."""
    for nama_field in daftar_nama_field:
        nilai = ambil_field_aman(feat, nama_field)
        if nilai is not None:
            return nilai
    return None


def dapatkan_transformer_ke_wgs84(layer: "ogr.Layer") -> "osr.CoordinateTransformation | None":
    """
    Baca CRS asli dari layer (langsung dari file .TAB, bukan asumsi).
    Return CoordinateTransformation ke WGS84 (4326) kalau sumbernya beda CRS,
    atau None kalau sumbernya sudah WGS84 (tidak perlu transform).
    """
    src_srs = layer.GetSpatialRef()
    if src_srs is None:
        log.warning(
            "Layer tidak punya info SRS sama sekali di file, "
            "geometri diasumsikan sudah WGS84 (TIDAK DIVERIFIKASI - berisiko salah lokasi)"
        )
        return None

    src_srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)

    if src_srs.IsSame(WGS84_SRS):
        return None  # sudah WGS84, tidak perlu transform

    return osr.CoordinateTransformation(src_srs, WGS84_SRS)


class MigrasiWonosobo:
    def __init__(
        self,
        dsn: str,
        source_dir: str,
        default_user_id: int | None = None,
        csv_output: str | None = None,
    ):
        self.source_dir = source_dir
        self.default_user_id = default_user_id
        self.csv_output = csv_output or "hasil_skip.csv"
        self.conn = psycopg2.connect(dsn)
        self.conn.autocommit = False

        self.stat = {
            "bidang_ok": 0, "bidang_skip": 0,
            "blok_ok": 0, "blok_skip": 0,
            "kelurahan_ok": 0, "kelurahan_skip": 0,
            "kelurahan_gagal": 0,
            "nama_kelurahan_update": 0, "nama_kelurahan_tidak_ketemu": 0,
            "bangunan_ok": 0, "bangunan_skip": 0,
            "jalan_ok": 0, "jalan_skip": 0,
            "sungai_ok": 0, "sungai_skip": 0,
        }

        # Menampung detail baris yang di-skip, untuk diekspor ke CSV di akhir
        self.log_skip: list[dict] = []

    def catat_skip(self, kode_kelurahan: str, jenis: str, kode: str, alasan: str):
        """Catat satu baris yang di-skip supaya bisa diekspor ke CSV."""
        self.log_skip.append({
            "kd_kelurahan_file": kode_kelurahan,
            "jenis": jenis,
            "kode": kode,
            "alasan": alasan,
        })

    def ekspor_skip_ke_csv(self, path: str):
        """Tulis semua baris yang di-skip ke file CSV."""
        if not self.log_skip:
            log.info("Tidak ada baris yang di-skip, CSV tidak dibuat.")
            return

        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(
                f, fieldnames=["kd_kelurahan_file", "jenis", "kode", "alasan"]
            )
            writer.writeheader()
            writer.writerows(self.log_skip)

        log.info("Daftar %d baris yang di-skip disimpan ke: %s", len(self.log_skip), path)

    def close(self):
        self.conn.close()

    # ------------------------------------------------------------------
    # ENTRY POINT
    # ------------------------------------------------------------------

    def jalankan(self):
        pola = os.path.join(self.source_dir, "**", "*.[tT][aA][bB]")
        semua_tab = glob.glob(pola, recursive=True)

        file_bidang: dict[str, str] = {}
        file_blok: dict[str, str] = {}
        file_index_kelurahan: list[str] = []
        file_bangunan: dict[str, str] = {}
        file_jalan: dict[str, str] = {}
        file_sungai: dict[str, str] = {}

        for path in semua_tab:
            nama = os.path.basename(path)

            m_blok = RE_BLOK.match(nama)
            if m_blok:
                file_blok[m_blok.group(1)] = path
                continue

            m_bangunan = RE_BANGUNAN.match(nama)
            if m_bangunan:
                file_bangunan[m_bangunan.group(1)] = path
                continue

            if RE_BANGUNAN_ANEH.match(nama) and not m_bangunan:
                log.warning(
                    "File bangunan dengan jumlah digit tidak sesuai (harus 10 digit), dilewati: %s",
                    nama,
                )
                continue

            m_bidang = RE_BIDANG.match(nama)
            if m_bidang:
                file_bidang[m_bidang.group(1)] = path
                continue

            m_jalan = RE_JALAN.match(nama)
            if m_jalan:
                file_jalan[m_jalan.group(1)] = path
                continue

            m_sungai = RE_SUNGAI.match(nama)
            if m_sungai:
                file_sungai[m_sungai.group(1)] = path
                continue

            m_index_kel = RE_KELURAHAN_INDEX.match(nama)
            if m_index_kel:
                file_index_kelurahan.append(path)
                continue
            # selain pola di atas (si/tx, dst) -> di luar scope, dilewati

        semua_kode = sorted(
            set(file_bidang) | set(file_blok) | set(file_bangunan)
            | set(file_jalan) | set(file_sungai)
        )
        log.info(
            "Ditemukan %d kelurahan (bidang: %d, blok: %d, bangunan: %d, jalan: %d, sungai: %d)",
            len(semua_kode), len(file_bidang), len(file_blok),
            len(file_bangunan), len(file_jalan), len(file_sungai),
        )

        for kode in semua_kode:
            log.info("=== Proses kelurahan %s ===", kode)
            try:
                geom_bidang_wkt: list[str] = []
                geom_blok_wkt: list[str] = []

                if kode in file_bidang:
                    geom_bidang_wkt = self.proses_bidang(kode, file_bidang[kode])
                else:
                    log.warning("[%s] tidak ada file bidang", kode)

                if kode in file_blok:
                    geom_blok_wkt = self.proses_blok(kode, file_blok[kode])
                else:
                    log.warning("[%s] tidak ada file blok", kode)

                if kode in file_bangunan:
                    self.proses_bangunan(kode, file_bangunan[kode])
                else:
                    log.warning("[%s] tidak ada file bangunan", kode)

                if kode in file_jalan:
                    self.proses_jalan(kode, file_jalan[kode])
                else:
                    log.warning("[%s] tidak ada file jalan", kode)

                if kode in file_sungai:
                    self.proses_sungai(kode, file_sungai[kode])
                else:
                    log.warning("[%s] tidak ada file sungai", kode)

                # Prioritaskan dissolve dari BLOK (lebih sedikit poligon -> lebih ringan
                # & sudah representasi batas administratif), fallback ke BIDANG.
                sumber_dissolve = geom_blok_wkt or geom_bidang_wkt
                self.proses_kelurahan(kode, sumber_dissolve)

                self.conn.commit()
            except Exception:
                self.conn.rollback()
                self.stat["kelurahan_gagal"] += 1
                log.exception("[%s] GAGAL diproses, transaksi di-rollback, lanjut ke kelurahan berikutnya", kode)

        # Isi nama kelurahan dari file index (dijalankan terpisah dari transaksi
        # per-kelurahan di atas, karena ini UPDATE lintas kelurahan/kecamatan)
        self.proses_nama_kelurahan(file_index_kelurahan)

        self.cetak_ringkasan()
        self.ekspor_skip_ke_csv(self.csv_output)

    # ------------------------------------------------------------------
    # BIDANG
    # ------------------------------------------------------------------

    def proses_bidang(self, kode_kelurahan: str, path: str) -> list[str]:
        ds = ogr.Open(path)
        if ds is None:
            log.error("[%s] gagal buka file bidang: %s", kode_kelurahan, path)
            return []
        layer = ds.GetLayer(0)
        transformer = dapatkan_transformer_ke_wgs84(layer)
        kode_wilayah_file = parse_kode_dari_nama_file(kode_kelurahan)

        rows = []
        semua_wkt: list[str] = []

        for feat in layer:
            nop_raw = feat.GetField("d_nop")
            parsed = parse_nop(nop_raw, kode_wilayah_file)
            if not parsed:
                self.stat["bidang_skip"] += 1
                nop_bersih = (nop_raw or "").strip()
                if not nop_bersih:
                    alasan = "NOP kosong/tidak ada"
                else:
                    alasan = "kd_jns_op berupa strip (-)"
                log.warning("[%s] NOP dilewati (%s): %r", kode_kelurahan, alasan, nop_raw)
                self.catat_skip(kode_kelurahan, "bidang", repr(nop_raw), alasan)
                continue

            polys = pecah_jadi_polygon(feat.GetGeometryRef())
            if not polys:
                self.stat["bidang_skip"] += 1
                log.warning(
                    "[%s] NOP %s geometrinya bukan Polygon/MultiPolygon, dilewati",
                    kode_kelurahan, parsed["nop"],
                )
                self.catat_skip(kode_kelurahan, "bidang", parsed["nop"], "geometri bukan Polygon/MultiPolygon")
                continue

            for poly in polys:
                poly = bersihkan_geometri(poly)
                if poly is None:
                    self.stat["bidang_skip"] += 1
                    log.warning(
                        "[%s] NOP %s geometrinya invalid/kosong setelah dibersihkan, dilewati",
                        kode_kelurahan, parsed["nop"],
                    )
                    self.catat_skip(kode_kelurahan, "bidang", parsed["nop"], "geometri invalid/kosong setelah dibersihkan")
                    continue

                if transformer is not None:
                    poly.Transform(transformer)

                wkt = poly.ExportToWkt()
                semua_wkt.append(wkt)
                rows.append((
                    parsed["kd_propinsi"], parsed["kd_dati2"],
                    parsed["kd_kecamatan"], parsed["kd_kelurahan"],
                    parsed["kd_blok"], parsed["no_urut"], parsed["kd_jns_op"],
                    parsed["nop"], wkt, self.default_user_id,
                ))

        ds = None

        if rows:
            sql = """
                INSERT INTO map_bidang
                    (kd_propinsi, kd_dati2, kd_kecamatan, kd_kelurahan,
                     kd_blok, no_urut, kd_jns_op, nop, geom,
                     created_by, created_at, updated_at)
                VALUES %s
            """
            template = (
                "(%s,%s,%s,%s,%s,%s,%s,%s,"
                "ST_SetSRID(ST_GeomFromText(%s),4326),%s,NOW(),NOW())"
            )
            with self.conn.cursor() as cur:
                psycopg2.extras.execute_values(cur, sql, rows, template=template, page_size=500)

        self.stat["bidang_ok"] += len(rows)
        log.info("[%s] bidang: %d baris masuk", kode_kelurahan, len(rows))
        return semua_wkt

    # ------------------------------------------------------------------
    # BLOK
    # ------------------------------------------------------------------

    def proses_blok(self, kode_kelurahan: str, path: str) -> list[str]:
        ds = ogr.Open(path)
        if ds is None:
            log.error("[%s] gagal buka file blok: %s", kode_kelurahan, path)
            return []
        layer = ds.GetLayer(0)
        transformer = dapatkan_transformer_ke_wgs84(layer)

        rows = []
        semua_wkt: list[str] = []

        for feat in layer:
            kode_raw = feat.GetField("d_blok")
            parsed = parse_kode_blok(kode_raw)
            if not parsed:
                self.stat["blok_skip"] += 1
                log.warning("[%s] kode blok tidak valid: %r, feature dilewati", kode_kelurahan, kode_raw)
                self.catat_skip(kode_kelurahan, "blok", repr(kode_raw), "kode blok tidak valid")
                continue

            polys = pecah_jadi_polygon(feat.GetGeometryRef())
            if not polys:
                self.stat["blok_skip"] += 1
                log.warning(
                    "[%s] blok %s geometrinya bukan Polygon/MultiPolygon, dilewati",
                    kode_kelurahan, kode_raw,
                )
                self.catat_skip(kode_kelurahan, "blok", kode_raw, "geometri bukan Polygon/MultiPolygon")
                continue

            # Satu blok wajib jadi SATU baris/polygon -> union kalau sumbernya MultiPolygon
            if len(polys) > 1:
                gabung = polys[0]
                for p in polys[1:]:
                    gabung = gabung.Union(p)
            else:
                gabung = polys[0]

            gabung = bersihkan_geometri(gabung)
            if gabung is None:
                self.stat["blok_skip"] += 1
                log.warning(
                    "[%s] blok %s hasil union geometrinya invalid/kosong setelah dibersihkan, dilewati",
                    kode_kelurahan, kode_raw,
                )
                self.catat_skip(kode_kelurahan, "blok", kode_raw, "geometri hasil union invalid/kosong setelah dibersihkan")
                continue

            if transformer is not None:
                gabung.Transform(transformer)

            wkt = gabung.ExportToWkt()
            semua_wkt.append(wkt)
            nama_blok = f"Blok {parsed['kd_blok']}"
            rows.append((
                parsed["kd_propinsi"], parsed["kd_dati2"],
                parsed["kd_kecamatan"], parsed["kd_kelurahan"],
                parsed["kd_blok"], nama_blok, wkt,
            ))
        ds = None

        if rows:
            sql = """
                INSERT INTO map_blok
                    (kd_propinsi, kd_dati2, kd_kecamatan, kd_kelurahan,
                     kd_blok, name, geom, created_at, updated_at)
                VALUES %s
            """
            template = (
                "(%s,%s,%s,%s,%s,%s,"
                "ST_SetSRID(ST_GeomFromText(%s),4326),NOW(),NOW())"
            )
            with self.conn.cursor() as cur:
                psycopg2.extras.execute_values(cur, sql, rows, template=template, page_size=500)

        self.stat["blok_ok"] += len(rows)
        log.info("[%s] blok: %d baris masuk", kode_kelurahan, len(rows))
        return semua_wkt

    # ------------------------------------------------------------------
    # BANGUNAN
    # ------------------------------------------------------------------

    def proses_bangunan(self, kode_kelurahan: str, path: str):
        """
        Proses file bangunan (pola nama: <10 digit>bg.TAB, field: d_nop 21 karakter).
        Aturan bisnis TERBARU: SEMUA fitur dimasukkan, termasuk NOP kosong
        (kode wilayah dari nama file, nop='0'). Yang masih bisa di-skip cuma
        soal geometri (bukan polygon / invalid setelah dibersihkan).
        """
        ds = ogr.Open(path)
        if ds is None:
            log.error("[%s] gagal buka file bangunan: %s", kode_kelurahan, path)
            return
        layer = ds.GetLayer(0)
        transformer = dapatkan_transformer_ke_wgs84(layer)
        kode_wilayah_file = parse_kode_dari_nama_file(kode_kelurahan)

        rows = []

        for feat in layer:
            nop_raw = feat.GetField("d_nop")
            parsed = parse_nop_bangunan(nop_raw, kode_wilayah_file)

            polys = pecah_jadi_polygon(feat.GetGeometryRef())
            if not polys:
                self.stat["bangunan_skip"] += 1
                log.warning(
                    "[%s] bangunan NOP %s geometrinya bukan Polygon/MultiPolygon, dilewati",
                    kode_kelurahan, parsed["nop"],
                )
                self.catat_skip(kode_kelurahan, "bangunan", parsed["nop"], "geometri bukan Polygon/MultiPolygon")
                continue

            for poly in polys:
                poly = bersihkan_geometri(poly)
                if poly is None:
                    self.stat["bangunan_skip"] += 1
                    log.warning(
                        "[%s] bangunan NOP %s geometrinya invalid/kosong setelah dibersihkan, dilewati",
                        kode_kelurahan, parsed["nop"],
                    )
                    self.catat_skip(kode_kelurahan, "bangunan", parsed["nop"], "geometri invalid/kosong setelah dibersihkan")
                    continue

                if transformer is not None:
                    poly.Transform(transformer)

                wkt = poly.ExportToWkt()
                rows.append((
                    parsed["kd_propinsi"], parsed["kd_dati2"],
                    parsed["kd_kecamatan"], parsed["kd_kelurahan"],
                    parsed["kd_blok"], parsed["no_urut"], parsed["kd_jns_op"],
                    parsed["nop"], wkt, self.default_user_id,
                ))

        ds = None

        if rows:
            sql = """
                INSERT INTO map_bangunan
                    (kd_propinsi, kd_dati2, kd_kecamatan, kd_kelurahan,
                     kd_blok, no_urut, kd_jns_op, nop, geom,
                     created_by, created_at, updated_at)
                VALUES %s
            """
            template = (
                "(%s,%s,%s,%s,%s,%s,%s,%s,"
                "ST_SetSRID(ST_GeomFromText(%s),4326),%s,NOW(),NOW())"
            )
            with self.conn.cursor() as cur:
                psycopg2.extras.execute_values(cur, sql, rows, template=template, page_size=500)

        self.stat["bangunan_ok"] += len(rows)
        log.info("[%s] bangunan: %d baris masuk", kode_kelurahan, len(rows))

    # ------------------------------------------------------------------
    # JALAN
    # ------------------------------------------------------------------

    def proses_jalan(self, kode_kelurahan: str, path: str):
        """
        Proses file jalan (pola nama: <10 digit>jl.TAB, field: d_nm_jln, d_lbr_jln).

        Aturan bisnis:
          - nama_jalan kosong -> 'Tanpa Nama'
          - tipe_jalan: cari field apapun yang namanya mengandung tipe/type
            (regex), kalau ada & valid pakai itu; kalau tidak -> 'lokal'
          - kd_kecamatan/kd_kelurahan: dari nama file
          - panjang: diisi dari field d_lbr_jln (lebar) sesuai arahan tim -
            NOL tetap disimpan sebagai 0, bukan NULL. String kosong/None yang
            jadi NULL.
          - created_by & updated_by: KHUSUS map_jalan, keduanya diisi 1
            (bukan default_user_id dari .env, sesuai arahan tim).
        """
        ds = ogr.Open(path)
        if ds is None:
            log.error("[%s] gagal buka file jalan: %s", kode_kelurahan, path)
            return
        layer = ds.GetLayer(0)
        transformer = dapatkan_transformer_ke_wgs84(layer)
        kode_wilayah_file = parse_kode_dari_nama_file(kode_kelurahan)

        rows = []

        for feat in layer:
            nama_raw = ambil_field_aman(feat, "d_nm_jln")
            nama_jalan = (nama_raw or "").strip()
            if not nama_jalan:
                nama_jalan = "Tanpa Nama"

            # d_lbr_jln -> kolom panjang (sesuai arahan tim). 0 tetap 0, cuma
            # None/kosong yang jadi NULL. Beberapa file ternyata mendefinisikan
            # field ini sebagai String (bukan Integer) sehingga bisa muncul
            # string kosong "" - itu juga harus dianggap NULL, bukan dikirim
            # mentah ke kolom numeric (bisa error invalid input syntax).
            panjang_raw = ambil_field_aman(feat, "d_lbr_jln")
            if panjang_raw is None:
                panjang = None
            elif isinstance(panjang_raw, str):
                panjang_raw = panjang_raw.strip()
                panjang = panjang_raw if panjang_raw else None
            else:
                panjang = panjang_raw

            tipe = tentukan_tipe_jalan(feat)

            garis_list = pecah_jadi_linestring(feat.GetGeometryRef())
            if not garis_list:
                self.stat["jalan_skip"] += 1
                log.warning(
                    "[%s] jalan '%s' geometrinya bukan LineString/MultiLineString, dilewati",
                    kode_kelurahan, nama_jalan,
                )
                self.catat_skip(kode_kelurahan, "jalan", nama_jalan, "geometri bukan LineString/MultiLineString")
                continue

            for garis in garis_list:
                garis = bersihkan_geometri_garis(garis)
                if garis is None:
                    self.stat["jalan_skip"] += 1
                    log.warning(
                        "[%s] jalan '%s' geometrinya kosong/invalid, dilewati",
                        kode_kelurahan, nama_jalan,
                    )
                    self.catat_skip(kode_kelurahan, "jalan", nama_jalan, "geometri kosong/invalid")
                    continue

                if transformer is not None:
                    garis.Transform(transformer)

                wkt = garis.ExportToWkt()
                rows.append((
                    nama_jalan, tipe,
                    kode_wilayah_file.kd_kecamatan, kode_wilayah_file.kd_kelurahan,
                    panjang, wkt,
                ))

        ds = None

        if rows:
            # created_by & updated_by khusus map_jalan diisi 1 (bukan
            # default_user_id), sesuai arahan tim - dihardcode di template.
            sql = """
                INSERT INTO map_jalan
                    (nama_jalan, tipe_jalan, kd_kecamatan, kd_kelurahan, panjang, geom,
                     created_by, updated_by, created_at, updated_at)
                VALUES %s
            """
            template = (
                "(%s,%s,%s,%s,%s,"
                "ST_SetSRID(ST_GeomFromText(%s),4326),1,1,NOW(),NOW())"
            )
            with self.conn.cursor() as cur:
                psycopg2.extras.execute_values(cur, sql, rows, template=template, page_size=500)

        self.stat["jalan_ok"] += len(rows)
        log.info("[%s] jalan: %d baris masuk", kode_kelurahan, len(rows))

    # ------------------------------------------------------------------
    # SUNGAI
    # ------------------------------------------------------------------

    def proses_sungai(self, kode_kelurahan: str, path: str):
        """
        Proses file sungai (pola nama: <10 digit>sg.TAB).
        Nama field ternyata bervariasi antar file (d_nm_sng vs d_nm,
        d_lbr_sng vs d_lbr_jln yang salah ketik) - pakai ambil_field_kandidat
        buat coba beberapa kemungkinan berurutan.

        Aturan bisnis:
          - nama_sungai kosong -> 'Tanpa Nama'
          - tipe kosong -> 'sungai' (cari dulu field apapun yang namanya
            mengandung tipe/type via regex, kalau ada & valid pakai itu)
          - kd_kecamatan/kd_kelurahan: dari nama file
          - panjang: dari field lebar (sesuai pola sama seperti jalan),
            0 tetap 0, string kosong/None jadi NULL
        """
        ds = ogr.Open(path)
        if ds is None:
            log.error("[%s] gagal buka file sungai: %s", kode_kelurahan, path)
            return
        layer = ds.GetLayer(0)
        transformer = dapatkan_transformer_ke_wgs84(layer)
        kode_wilayah_file = parse_kode_dari_nama_file(kode_kelurahan)

        rows = []

        for feat in layer:
            nama_raw = ambil_field_kandidat(feat, FIELD_NAMA_SUNGAI_KANDIDAT)
            nama_sungai = (nama_raw or "").strip()
            if not nama_sungai:
                nama_sungai = "Tanpa Nama"

            panjang_raw = ambil_field_kandidat(feat, FIELD_LEBAR_SUNGAI_KANDIDAT)
            if panjang_raw is None:
                panjang = None
            elif isinstance(panjang_raw, str):
                panjang_raw = panjang_raw.strip()
                panjang = panjang_raw if panjang_raw else None
            else:
                panjang = panjang_raw

            tipe = tentukan_tipe_sungai(feat)

            garis_list = pecah_jadi_linestring(feat.GetGeometryRef())
            if not garis_list:
                self.stat["sungai_skip"] += 1
                log.warning(
                    "[%s] sungai '%s' geometrinya bukan LineString/MultiLineString, dilewati",
                    kode_kelurahan, nama_sungai,
                )
                self.catat_skip(kode_kelurahan, "sungai", nama_sungai, "geometri bukan LineString/MultiLineString")
                continue

            for garis in garis_list:
                garis = bersihkan_geometri_garis(garis)
                if garis is None:
                    self.stat["sungai_skip"] += 1
                    log.warning(
                        "[%s] sungai '%s' geometrinya kosong/invalid, dilewati",
                        kode_kelurahan, nama_sungai,
                    )
                    self.catat_skip(kode_kelurahan, "sungai", nama_sungai, "geometri kosong/invalid")
                    continue

                if transformer is not None:
                    garis.Transform(transformer)

                wkt = garis.ExportToWkt()
                rows.append((
                    nama_sungai, tipe,
                    kode_wilayah_file.kd_kecamatan, kode_wilayah_file.kd_kelurahan,
                    panjang, wkt, self.default_user_id,
                ))

        ds = None

        if rows:
            sql = """
                INSERT INTO map_sungai
                    (nama_sungai, tipe, kd_kecamatan, kd_kelurahan, panjang, geom,
                     created_by, created_at, updated_at)
                VALUES %s
            """
            template = (
                "(%s,%s,%s,%s,%s,"
                "ST_SetSRID(ST_GeomFromText(%s),4326),%s,NOW(),NOW())"
            )
            with self.conn.cursor() as cur:
                psycopg2.extras.execute_values(cur, sql, rows, template=template, page_size=500)

        self.stat["sungai_ok"] += len(rows)
        log.info("[%s] sungai: %d baris masuk", kode_kelurahan, len(rows))

    # ------------------------------------------------------------------
    # KELURAHAN (dissolve)
    # ------------------------------------------------------------------

    def proses_kelurahan(self, kode_kelurahan: str, wkt_list: list[str]):
        if not wkt_list:
            self.stat["kelurahan_skip"] += 1
            log.warning("[%s] tidak ada geometri untuk dissolve batas kelurahan, dilewati", kode_kelurahan)
            return

        kode = parse_kode_dari_nama_file(kode_kelurahan)

        # NOTE: wkt_list di sini sudah dalam WGS84 (sudah ditransform di
        # proses_bidang/proses_blok sebelum dikembalikan), jadi cukup
        # ST_SetSRID biasa, tidak perlu transform lagi di sini.
        sql = """
            INSERT INTO map_kelurahan
                (kd_propinsi, kd_dati2, kd_kecamatan, kd_kelurahan, name, geom, created_at, updated_at)
            VALUES (
                %s, %s, %s, %s, NULL,
                ST_UnaryUnion(ST_Collect(
                    ARRAY(
                        SELECT ST_MakeValid(ST_SetSRID(ST_GeomFromText(g), 4326))
                        FROM unnest(%s::text[]) AS g
                    )
                )),
                NOW(), NOW()
            )
        """
        with self.conn.cursor() as cur:
            cur.execute(sql, (
                kode.kd_propinsi, kode.kd_dati2, kode.kd_kecamatan, kode.kd_kelurahan,
                wkt_list,
            ))

        self.stat["kelurahan_ok"] += 1
        log.info(
            "[%s] batas kelurahan (dissolve dari %d polygon) masuk",
            kode_kelurahan, len(wkt_list),
        )

    # ------------------------------------------------------------------
    # NAMA KELURAHAN (dari file index <7 digit>.TAB)
    # ------------------------------------------------------------------

    def proses_nama_kelurahan(self, file_index_kelurahan: list[str]):
        """
        Isi map_kelurahan.name dari file index kecamatan (field D_KD_KEL +
        D_NM_KEL). File ini berisi daftar LENGKAP kelurahan per kecamatan,
        termasuk yang tidak punya file bidang/blok sendiri - jadi wajar
        kalau sebagian kode dari sini tidak ketemu pasangannya di
        map_kelurahan (rowcount 0, bukan error).
        """
        if not file_index_kelurahan:
            log.info("Tidak ada file index nama kelurahan ditemukan, name tetap NULL.")
            return

        log.info("Ditemukan %d file index nama kelurahan", len(file_index_kelurahan))

        for path in file_index_kelurahan:
            ds = ogr.Open(path)
            if ds is None:
                log.error("Gagal buka file index kelurahan: %s", path)
                continue
            layer = ds.GetLayer(0)

            for feat in layer:
                kd_kel_raw = feat.GetField("D_KD_KEL")
                nama_kel = feat.GetField("D_NM_KEL")

                parsed = parse_kode10(kd_kel_raw)
                if not parsed:
                    log.warning(
                        "[%s] kode kelurahan index tidak valid: %r",
                        os.path.basename(path), kd_kel_raw,
                    )
                    continue
                if not nama_kel or not nama_kel.strip():
                    continue

                with self.conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE map_kelurahan
                        SET name = %s
                        WHERE kd_propinsi = %s AND kd_dati2 = %s
                          AND kd_kecamatan = %s AND kd_kelurahan = %s
                        """,
                        (
                            nama_kel.strip(),
                            parsed["kd_propinsi"], parsed["kd_dati2"],
                            parsed["kd_kecamatan"], parsed["kd_kelurahan"],
                        ),
                    )
                    if cur.rowcount == 0:
                        self.stat["nama_kelurahan_tidak_ketemu"] += 1
                    else:
                        self.stat["nama_kelurahan_update"] += cur.rowcount

            ds = None
            self.conn.commit()

    # ------------------------------------------------------------------

    def cetak_ringkasan(self):
        log.info("=" * 55)
        log.info("RINGKASAN MIGRASI")
        log.info("Bidang     : %d masuk, %d dilewati", self.stat["bidang_ok"], self.stat["bidang_skip"])
        log.info("Blok       : %d masuk, %d dilewati", self.stat["blok_ok"], self.stat["blok_skip"])
        log.info("Bangunan   : %d masuk, %d dilewati", self.stat["bangunan_ok"], self.stat["bangunan_skip"])
        log.info("Jalan      : %d masuk, %d dilewati", self.stat["jalan_ok"], self.stat["jalan_skip"])
        log.info("Sungai     : %d masuk, %d dilewati", self.stat["sungai_ok"], self.stat["sungai_skip"])
        log.info(
            "Kelurahan  : %d masuk, %d dilewati, %d gagal (rollback)",
            self.stat["kelurahan_ok"], self.stat["kelurahan_skip"], self.stat["kelurahan_gagal"],
        )
        log.info(
            "Nama Kel.  : %d berhasil diupdate, %d kode tidak ketemu di map_kelurahan",
            self.stat["nama_kelurahan_update"], self.stat["nama_kelurahan_tidak_ketemu"],
        )
        log.info("=" * 55)


def main():
    parser = argparse.ArgumentParser(
        description="Migrasi peta GeoTab Wonosobo (kelurahan/blok/bidang/bangunan/jalan/sungai) langsung ke PostgreSQL"
    )
    parser.add_argument(
        "--source", required=True,
        help="Folder hasil extract peta.zip (dicari file .TAB secara rekursif)",
    )
    parser.add_argument(
        "--dsn", default=os.environ.get("DATABASE_URL"),
        help=(
            "Connection string PostgreSQL, contoh: "
            "postgresql://miko:PASSWORD@localhost:5432/wonosobo_smartgis "
            "(bisa juga diisi lewat env DATABASE_URL)"
        ),
    )
    parser.add_argument(
        "--user-id", type=int, default=None,
        help="ID user (kolom users.id) untuk diisikan ke created_by tabel-tabel lain, opsional",
    )
    parser.add_argument(
        "--csv-output", default="hasil_skip.csv",
        help="Path file CSV untuk menyimpan daftar baris yang di-skip (default: hasil_skip.csv)",
    )
    args = parser.parse_args()

    if not args.dsn:
        parser.error("--dsn wajib diisi (atau set environment variable DATABASE_URL)")

    migrasi = MigrasiWonosobo(
        dsn=args.dsn,
        source_dir=args.source,
        default_user_id=args.user_id,
        csv_output=args.csv_output,
    )
    try:
        migrasi.jalankan()
    finally:
        migrasi.close()


if __name__ == "__main__":
    main()