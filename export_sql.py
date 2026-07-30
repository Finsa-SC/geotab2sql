"""
export_sql.py
==============
Export data hasil migrasi (map_kelurahan, map_blok, map_bidang, map_bangunan,
map_jalan, map_sungai) dari PostgreSQL menjadi SATU FILE .sql UTUH yang berisi:
    1. CREATE EXTENSION postgis (kalau belum ada)
    2. CREATE TABLE untuk ke-6 tabel (skema standalone, TANPA foreign key ke
       tabel users, supaya bisa dijalankan di database KOSONG tanpa dependensi
       tabel lain)
    3. INSERT semua data untuk kecamatan yang di-filter (default: grup A)

Hasilnya 1 file .sql siap pakai untuk setup database dari nol:
    psql -U <user> -d <database_baru> -f hasil_migrasi.sql

Semua konfigurasi dibaca dari .env (sama seperti main.py), TIDAK perlu argumen:
    uv run export_sql.py

Variabel .env yang dipakai:
    DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD  (wajib, sama seperti main.py)
    SQL_EXPORT_FILE      -> path file .sql output (default: ./result/hasil_migrasi.sql)
    KECAMATAN_FILTER     -> opsional, daftar NAMA kecamatan dipisah koma.
                            Contoh: KECAMATAN_FILTER=KALIWIRO,LEKSONO,SELOMERTO,KALIKAJAR
                            Kalau dikosongkan -> semua kecamatan diekspor.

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
log = logging.getLogger("export_sql")

# ---------------------------------------------------------------------------
# Skema tabel STANDALONE (tanpa FK ke users), sesuai struktur asli yang
# dikonfirmasi lewat \d di database sumber. id pakai bigserial supaya
# sequence otomatis terbuat, functionally setara dengan bigint + nextval asli.
# ---------------------------------------------------------------------------
SKEMA_SQL = """
CREATE EXTENSION IF NOT EXISTS postgis;

CREATE TABLE IF NOT EXISTS map_kelurahan (
    id bigserial PRIMARY KEY,
    kd_propinsi character(2),
    kd_dati2 character(2),
    kd_kecamatan character(3),
    kd_kelurahan character(3),
    name character varying(100),
    geom geometry,
    created_at timestamp(0) without time zone,
    updated_at timestamp(0) without time zone
);

CREATE TABLE IF NOT EXISTS map_blok (
    id bigserial PRIMARY KEY,
    kd_propinsi character(2),
    kd_dati2 character(2),
    kd_kecamatan character(3),
    kd_kelurahan character(3),
    kd_blok character(3),
    name character varying(100),
    geom geometry,
    created_at timestamp(0) without time zone,
    updated_at timestamp(0) without time zone
);

CREATE TABLE IF NOT EXISTS map_bidang (
    id bigserial PRIMARY KEY,
    kd_propinsi character(2) NOT NULL,
    kd_dati2 character(2) NOT NULL,
    kd_kecamatan character(3) NOT NULL,
    kd_kelurahan character(3) NOT NULL,
    kd_blok character(3) NOT NULL,
    no_urut character(4) NOT NULL,
    kd_jns_op character(1) NOT NULL,
    nop character varying(255) NOT NULL,
    geom geometry,
    created_by bigint,
    updated_by bigint,
    deleted_by bigint,
    deleted_at timestamp(0) without time zone,
    created_at timestamp(0) without time zone,
    updated_at timestamp(0) without time zone
);

CREATE TABLE IF NOT EXISTS map_bangunan (
    id bigserial PRIMARY KEY,
    kd_propinsi character(2) NOT NULL,
    kd_dati2 character(2) NOT NULL,
    kd_kecamatan character(3) NOT NULL,
    kd_kelurahan character(3) NOT NULL,
    kd_blok character(3) NOT NULL,
    no_urut character(4) NOT NULL,
    kd_jns_op character(1) NOT NULL,
    nop character varying(255) NOT NULL,
    geom geometry,
    created_by bigint,
    updated_by bigint,
    deleted_by bigint,
    deleted_at timestamp(0) without time zone,
    created_at timestamp(0) without time zone,
    updated_at timestamp(0) without time zone
);

CREATE TABLE IF NOT EXISTS map_jalan (
    id bigserial PRIMARY KEY,
    nama_jalan character varying(255),
    tipe_jalan character varying(255)
        CHECK (tipe_jalan IN ('arteri','kolektor','lokal','lingkungan','tol')),
    kd_kecamatan character(3),
    kd_kelurahan character(3),
    panjang numeric(10,2),
    geom geometry(LineString,4326),
    created_by bigint,
    updated_by bigint,
    deleted_at timestamp(0) without time zone,
    created_at timestamp(0) without time zone,
    updated_at timestamp(0) without time zone
);

CREATE TABLE IF NOT EXISTS map_sungai (
    id bigserial PRIMARY KEY,
    nama_sungai character varying(255),
    tipe character varying(255)
        CHECK (tipe IN ('sungai','saluran_irigasi','saluran_drainase','danau')),
    kd_kecamatan character(3),
    kd_kelurahan character(3),
    panjang numeric(10,2),
    geom geometry(LineString,4326),
    created_by bigint,
    updated_by bigint,
    deleted_at timestamp(0) without time zone,
    created_at timestamp(0) without time zone,
    updated_at timestamp(0) without time zone
);
""".strip()

# ---------------------------------------------------------------------------
# Kolom yang diekspor per tabel. "geom_wkt" adalah marker khusus: nilainya
# diambil via ST_AsText(geom), lalu dibungkus ST_SetSRID(ST_GeomFromText(...))
# saat ditulis sebagai statement INSERT.
# ---------------------------------------------------------------------------
KOLOM_PER_TABEL = {
    "map_kelurahan": [
        "kd_propinsi", "kd_dati2", "kd_kecamatan", "kd_kelurahan",
        "name", "geom_wkt", "created_at", "updated_at",
    ],
    "map_blok": [
        "kd_propinsi", "kd_dati2", "kd_kecamatan", "kd_kelurahan", "kd_blok",
        "name", "geom_wkt", "created_at", "updated_at",
    ],
    "map_bidang": [
        "kd_propinsi", "kd_dati2", "kd_kecamatan", "kd_kelurahan", "kd_blok",
        "no_urut", "kd_jns_op", "nop", "geom_wkt",
        "created_by", "created_at", "updated_at",
    ],
    "map_bangunan": [
        "kd_propinsi", "kd_dati2", "kd_kecamatan", "kd_kelurahan", "kd_blok",
        "no_urut", "kd_jns_op", "nop", "geom_wkt",
        "created_by", "created_at", "updated_at",
    ],
    "map_jalan": [
        "nama_jalan", "tipe_jalan", "kd_kecamatan", "kd_kelurahan",
        "panjang", "geom_wkt", "created_by", "created_at", "updated_at",
    ],
    "map_sungai": [
        "nama_sungai", "tipe", "kd_kecamatan", "kd_kelurahan",
        "panjang", "geom_wkt", "created_by", "created_at", "updated_at",
    ],
}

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
    """Ambil kd_kecamatan + nama, dengan filter opsional."""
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
        nama_tampil = nama.strip() if nama else kode

        if filter_nama is not None:
            if not nama or nama.strip().upper() not in filter_nama:
                continue

        hasil.append({"kode": kode, "nama": nama_tampil})

    return hasil


def tulis_insert_tabel(conn, f, nama_tabel: str, kd_kecamatan: str, label_kecamatan: str) -> int:
    """Tulis statement INSERT untuk 1 tabel + 1 kecamatan ke file yang sedang terbuka (f)."""
    kolom = KOLOM_PER_TABEL[nama_tabel]

    select_parts = []
    for k in kolom:
        if k == "geom_wkt":
            select_parts.append(sql.SQL("ST_AsText(geom) AS geom"))
        else:
            select_parts.append(sql.Identifier(k))

    select_query = sql.SQL("SELECT {cols} FROM {tabel} WHERE kd_kecamatan = {kode}").format(
        cols=sql.SQL(", ").join(select_parts),
        tabel=sql.Identifier(nama_tabel),
        kode=sql.Literal(kd_kecamatan),
    )

    nama_kolom_insert = [k if k != "geom_wkt" else "geom" for k in kolom]

    with conn.cursor() as cur:
        cur.execute(select_query)
        baris = cur.fetchall()

        f.write(f"\n-- {JENIS_PER_TABEL[nama_tabel]} {label_kecamatan} ({kd_kecamatan}) - {len(baris)} baris\n")

        for row in baris:
            nilai_final = []
            for idx, k in enumerate(kolom):
                if k == "geom_wkt":
                    if row[idx] is None:
                        nilai_final.append(sql.SQL("NULL"))
                    else:
                        nilai_final.append(sql.SQL(
                            "ST_SetSRID(ST_GeomFromText({}), 4326)"
                        ).format(sql.Literal(row[idx])))
                else:
                    nilai_final.append(sql.Literal(row[idx]))

            insert_stmt = sql.SQL("INSERT INTO {tabel} ({kolom}) VALUES ({nilai});").format(
                tabel=sql.Identifier(nama_tabel),
                kolom=sql.SQL(", ").join(sql.Identifier(k) for k in nama_kolom_insert),
                nilai=sql.SQL(", ").join(nilai_final),
            )
            f.write(insert_stmt.as_string(conn) + "\n")

        return len(baris)


def main():
    dotenv.load_dotenv()

    dsn = bangun_dsn()
    output_file = os.environ.get("SQL_EXPORT_FILE", "./result/hasil_migrasi.sql")

    filter_raw = os.environ.get("KECAMATAN_FILTER", "").strip()
    filter_nama = None
    if filter_raw:
        filter_nama = {nama.strip().upper() for nama in filter_raw.split(",") if nama.strip()}
        log.info("Filter kecamatan aktif: %s", ", ".join(sorted(filter_nama)))
    else:
        log.info("Tidak ada filter kecamatan, semua kecamatan akan diekspor.")

    os.makedirs(os.path.dirname(output_file) or ".", exist_ok=True)
    conn = psycopg2.connect(dsn)
    conn.autocommit = True

    try:
        daftar_kecamatan = ambil_daftar_kecamatan(conn, filter_nama)
        log.info("Ditemukan %d kecamatan untuk diekspor", len(daftar_kecamatan))

        total_baris = 0
        with open(output_file, "w", encoding="utf-8") as f:
            f.write("-- ============================================================\n")
            f.write("-- Migrasi peta GeoTab Wonosobo - export standalone (schema + data)\n")
            f.write(f"-- Kecamatan: {', '.join(k['nama'] for k in daftar_kecamatan)}\n")
            f.write("-- ============================================================\n\n")

            f.write("-- ------------------------------------------------------------\n")
            f.write("-- SKEMA TABEL (standalone, tanpa FK ke tabel users)\n")
            f.write("-- ------------------------------------------------------------\n")
            f.write(SKEMA_SQL + "\n\n")

            f.write("BEGIN;\n")

            for kec in daftar_kecamatan:
                f.write(f"\n-- ============================================================\n")
                f.write(f"-- KECAMATAN: {kec['nama']} ({kec['kode']})\n")
                f.write(f"-- ============================================================\n")
                for nama_tabel in JENIS_PER_TABEL:
                    jumlah = tulis_insert_tabel(conn, f, nama_tabel, kec["kode"], kec["nama"])
                    total_baris += jumlah
                    log.info("Ekspor %s %s: %d baris", JENIS_PER_TABEL[nama_tabel], kec["nama"], jumlah)

            f.write("\nCOMMIT;\n")

        log.info("=" * 55)
        log.info("SELESAI: %d baris total, disimpan ke: %s", total_baris, output_file)
        log.info("=" * 55)
    finally:
        conn.close()


if __name__ == "__main__":
    main()