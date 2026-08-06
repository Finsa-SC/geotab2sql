"""
export_csv.py
==============
Export data hasil migrasi (map_kelurahan, map_blok, map_bidang, map_bangunan,
map_jalan, map_sungai) dari PostgreSQL menjadi file CSV terpisah per
KECAMATAN per TABEL, mengikuti pola penamaan:

    <Jenis>_<NamaKecamatan>_<KodeKecamatan>.csv

Contoh:
    Blok_Watumalang_100.csv
    Bidang_Watumalang_100.csv
    Kelurahan_Watumalang_100.csv
    Bangunan_Watumalang_100.csv
    Jalan_Watumalang_100.csv
    Sungai_Watumalang_100.csv

Kolom geometri diekspor sebagai HEX WKB (encode(ST_AsEWKB(geom),'hex')).

Semua konfigurasi dibaca dari .env (sama seperti main.py), TIDAK perlu argumen:
    uv run export_csv.py

Variabel .env yang dipakai:
    DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD  (wajib, sama seperti main.py)
    CSV_EXPORT_DIR       -> folder tujuan hasil CSV (default: ./hasil_csv)
    KECAMATAN_FILTER     -> opsional, daftar NAMA kecamatan dipisah koma,
                            kalau diisi cuma kecamatan itu yang diekspor.
                            Contoh: KECAMATAN_FILTER=KALIWIRO,LEKSONO,SELOMERTO,KALIKAJAR
                            Kalau dikosongkan/tidak diisi -> semua kecamatan diekspor.

Requirement:
    pip install psycopg2-binary python-dotenv --break-system-packages
"""

from __future__ import annotations

import logging
import os

import dotenv
import psycopg2
import psycopg2.sql as sql

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("export_csv")

# ---------------------------------------------------------------------------
# Definisi kolom yang diekspor per tabel (urutan sesuai skema, geom di-hex-kan)
# ---------------------------------------------------------------------------
KOLOM_PER_TABEL = {
    "map_kelurahan": [
        "kd_propinsi", "kd_dati2", "kd_kecamatan", "kd_kelurahan",
        "name", "geom_hex", "created_at", "updated_at",
    ],
    "map_blok": [
        "kd_propinsi", "kd_dati2", "kd_kecamatan", "kd_kelurahan", "kd_blok",
        "name", "geom_hex", "created_at", "updated_at",
    ],
    "map_bidang": [
        "kd_propinsi", "kd_dati2", "kd_kecamatan", "kd_kelurahan", "kd_blok",
        "no_urut", "kd_jns_op", "nop", "geom_hex",
        "created_by", "created_at", "updated_at",
    ],
    "map_bangunan": [
        "kd_propinsi", "kd_dati2", "kd_kecamatan", "kd_kelurahan", "kd_blok",
        "no_urut", "kd_jns_op", "nop", "geom_hex",
        "created_by", "created_at", "updated_at",
    ],
    "map_jalan": [
        "nama_jalan", "tipe_jalan", "kd_kecamatan", "kd_kelurahan",
        "panjang", "geom_hex", "created_by", "created_at", "updated_at",
    ],
    "map_sungai": [
        "nama_sungai", "tipe", "kd_kecamatan", "kd_kelurahan",
        "panjang", "geom_hex", "created_by", "created_at", "updated_at",
    ],
}

# Nama tabel -> nama "Jenis" yang dipakai di penamaan file
JENIS_PER_TABEL = {
    "map_kelurahan": "Kelurahan",
    "map_blok": "Blok",
    "map_bidang": "Bidang",
    "map_bangunan": "Bangunan",
    "map_jalan": "Jalan",
    "map_sungai": "Sungai",
}


def bangun_dsn() -> str:
    """Susun connection string PostgreSQL dari variabel DB_* di .env (sama seperti main.py)."""
    host = os.environ.get("DB_HOST", "127.0.0.1")
    port = os.environ.get("DB_PORT", "5432")
    name = os.environ.get("DB_NAME")
    user = os.environ.get("DB_USER")
    password = os.environ.get("DB_PASSWORD", "")

    if not name or not user:
        raise SystemExit("DB_NAME dan DB_USER wajib diisi di .env")

    return f"postgresql://{user}:{password}@{host}:{port}/{name}"


def ambil_daftar_kecamatan(conn, filter_nama: set[str] | None) -> list[dict]:
    """
    Ambil daftar kd_kecamatan yang benar-benar dipakai di data (union dari
    keenam tabel), dilengkapi nama dari map_kecamatan kalau ada.
    """
    sql_kecamatan = """
        SELECT DISTINCT kd_kecamatan FROM (
            SELECT kd_kecamatan FROM map_kelurahan
            UNION
            SELECT kd_kecamatan FROM map_blok
            UNION
            SELECT kd_kecamatan FROM map_bidang
            UNION
            SELECT kd_kecamatan FROM map_bangunan
            UNION
            SELECT kd_kecamatan FROM map_jalan
            UNION
            SELECT kd_kecamatan FROM map_sungai
        ) x
        ORDER BY kd_kecamatan
    """
    with conn.cursor() as cur:
        cur.execute(sql_kecamatan)
        kode_list = [row[0] for row in cur.fetchall()]

        nama_map: dict[str, str] = {}
        try:
            cur.execute("SELECT kd_kecamatan, name FROM map_kecamatan")
            for kode, nama in cur.fetchall():
                if nama:
                    nama_map[kode] = nama
        except Exception:
            log.warning("Tabel map_kecamatan tidak bisa dibaca / tidak ada kolom name, pakai fallback kode.")
            conn.rollback()

    hasil = []
    for kode in kode_list:
        nama = nama_map.get(kode)
        if nama:
            nama_file = nama.strip().title().replace(" ", "")
        else:
            nama_file = kode
            log.warning("[%s] tidak ada nama kecamatan di map_kecamatan, pakai kode sebagai fallback", kode)

        if filter_nama is not None:
            if not nama or nama.strip().upper() not in filter_nama:
                continue

        hasil.append({"kode": kode, "nama_file": nama_file})

    return hasil


def ekspor_satu_tabel_kecamatan(conn, nama_tabel: str, kd_kecamatan: str, path_output: str):
    """Export 1 tabel untuk 1 kecamatan ke 1 file CSV pakai COPY ... TO STDOUT."""
    kolom = KOLOM_PER_TABEL[nama_tabel]

    select_parts = []
    for k in kolom:
        if k == "geom_hex":
            select_parts.append(sql.SQL("encode(ST_AsEWKB(geom), 'hex') AS geom"))
        else:
            select_parts.append(sql.Identifier(k))

    query = sql.SQL("COPY (SELECT {cols} FROM {tabel} WHERE kd_kecamatan = {kode}) TO STDOUT WITH CSV HEADER").format(
        cols=sql.SQL(", ").join(select_parts),
        tabel=sql.Identifier(nama_tabel),
        kode=sql.Literal(kd_kecamatan),
    )

    with conn.cursor() as cur:
        with open(path_output, "wb") as f:
            cur.copy_expert(query.as_string(conn), f)


def main():
    dotenv.load_dotenv()

    dsn = bangun_dsn()
    output_dir = os.environ.get("CSV_EXPORT_DIR", "./hasil_csv")

    filter_raw = os.environ.get("KECAMATAN_FILTER", "").strip()
    filter_nama = None
    if filter_raw:
        filter_nama = {nama.strip().upper() for nama in filter_raw.split(",") if nama.strip()}
        log.info("Filter kecamatan aktif: %s", ", ".join(sorted(filter_nama)))
    else:
        log.info("Tidak ada filter kecamatan, semua kecamatan akan diekspor.")

    os.makedirs(output_dir, exist_ok=True)
    conn = psycopg2.connect(dsn)
    conn.autocommit = True

    try:
        daftar_kecamatan = ambil_daftar_kecamatan(conn, filter_nama)
        log.info("Ditemukan %d kecamatan untuk diekspor", len(daftar_kecamatan))

        total_file = 0
        for kec in daftar_kecamatan:
            for nama_tabel, jenis in JENIS_PER_TABEL.items():
                nama_file = f"{jenis}_{kec['nama_file']}_{kec['kode']}.csv"
                path_output = os.path.join(output_dir, nama_file)

                ekspor_satu_tabel_kecamatan(conn, nama_tabel, kec["kode"], path_output)
                total_file += 1
                log.info("Ekspor selesai: %s", nama_file)

        log.info("=" * 55)
        log.info("SELESAI: %d file CSV dibuat di folder: %s", total_file, output_dir)
        log.info("=" * 55)
    finally:
        conn.close()


if __name__ == "__main__":
    main()