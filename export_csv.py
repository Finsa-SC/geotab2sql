"""
export_csv.py
==============
Export data hasil migrasi (map_kelurahan, map_blok, map_bidang, map_bangunan,
map_jalan, map_sungai) dari PostgreSQL menjadi file CSV terpisah per TABEL
(menggabungkan semua kecamatan dalam satu file per tabel).

Pola penamaan:
    <Jenis>.csv

Contoh:
    Kelurahan.csv
    Blok.csv
    Bidang.csv
    Bangunan.csv
    Jalan.csv
    Sungai.csv

Kolom geometri diekspor sebagai HEX WKB (encode(ST_AsEWKB(geom),'hex')).

Semua konfigurasi dibaca dari .env (sama seperti main.py), TIDAK perlu argumen:
    uv run export_csv.py

Variabel .env yang dipakai:
    DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD  (wajib, sama seperti main.py)
    CSV_EXPORT_DIR       -> folder tujuan hasil CSV (default: ./hasil_csv)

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


def cek_tabel_ada(conn, nama_tabel: str) -> bool:
    """Cek apakah tabel ada di database."""
    with conn.cursor() as cur:
        cur.execute("""
            SELECT EXISTS (
                SELECT 1 
                FROM information_schema.tables 
                WHERE table_schema = 'public' 
                AND table_name = %s
            )
        """, (nama_tabel,))
        return cur.fetchone()[0]


def hitung_data(conn, nama_tabel: str) -> int:
    """Hitung jumlah data di tabel."""
    with conn.cursor() as cur:
        cur.execute(sql.SQL("SELECT COUNT(*) FROM {}").format(sql.Identifier(nama_tabel)))
        return cur.fetchone()[0]


def ekspor_satu_tabel(conn, nama_tabel: str, path_output: str):
    """Export 1 tabel ke 1 file CSV pakai COPY ... TO STDOUT (semua data)."""
    kolom = KOLOM_PER_TABEL[nama_tabel]

    select_parts = []
    for k in kolom:
        if k == "geom_hex":
            select_parts.append(sql.SQL("encode(ST_AsEWKB(geom), 'hex') AS geom"))
        else:
            select_parts.append(sql.Identifier(k))

    query = sql.SQL("COPY (SELECT {cols} FROM {tabel}) TO STDOUT WITH CSV HEADER").format(
        cols=sql.SQL(", ").join(select_parts),
        tabel=sql.Identifier(nama_tabel),
    )

    with conn.cursor() as cur:
        with open(path_output, "wb") as f:
            cur.copy_expert(query.as_string(conn), f)


def main():
    dotenv.load_dotenv()

    dsn = bangun_dsn()
    output_dir = os.environ.get("CSV_EXPORT_DIR", "./hasil_csv")

    os.makedirs(output_dir, exist_ok=True)
    conn = psycopg2.connect(dsn)
    conn.autocommit = True

    try:
        log.info("=" * 55)
        log.info("MULAI EKSPOR CSV BERDASARKAN TABEL")
        log.info("=" * 55)

        total_file = 0
        total_record = 0

        # Tabel yang akan diekspor (hanya yang diminta: sungai, jalan, bidang, dan yang sudah ada)
        tabel_yang_diekspor = [
            "map_kelurahan",
            "map_blok",
            "map_bidang",
            "map_bangunan",
            "map_jalan",
            "map_sungai"
        ]

        for nama_tabel in tabel_yang_diekspor:
            # Cek apakah tabel ada
            if not cek_tabel_ada(conn, nama_tabel):
                log.warning("Tabel %s tidak ditemukan, dilewati", nama_tabel)
                continue

            # Hitung jumlah data
            jumlah_data = hitung_data(conn, nama_tabel)

            if jumlah_data == 0:
                log.warning("Tabel %s kosong, dilewati", nama_tabel)
                continue

            # Nama file
            jenis = JENIS_PER_TABEL.get(nama_tabel, nama_tabel.replace("map_", "").title())
            nama_file = f"{jenis}.csv"
            path_output = os.path.join(output_dir, nama_file)

            # Export
            try:
                ekspor_satu_tabel(conn, nama_tabel, path_output)
                total_file += 1
                total_record += jumlah_data
                log.info("✓ Ekspor selesai: %s (%d records)", nama_file, jumlah_data)
            except Exception as e:
                log.error("✗ Gagal ekspor %s: %s", nama_tabel, str(e))
                conn.rollback()
                continue

        log.info("=" * 55)
        log.info("SELESAI: %d file CSV dibuat di folder: %s", total_file, output_dir)
        log.info("Total records: %d", total_record)
        log.info("=" * 55)

        # Tampilkan daftar file yang dihasilkan
        if total_file > 0:
            log.info("\nDaftar file yang dihasilkan:")
            for nama_tabel in tabel_yang_diekspor:
                jenis = JENIS_PER_TABEL.get(nama_tabel, nama_tabel.replace("map_", "").title())
                nama_file = f"{jenis}.csv"
                path_file = os.path.join(output_dir, nama_file)
                if os.path.exists(path_file):
                    size = os.path.getsize(path_file) / 1024  # KB
                    log.info("  - %s (%.2f KB)", nama_file, size)

    except Exception as e:
        log.error("Terjadi error: %s", str(e))
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    main()