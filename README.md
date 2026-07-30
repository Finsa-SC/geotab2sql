# geotab2sql

Migrasi peta GeoTab (format MapInfo `.TAB`) Kabupaten Wonosobo ke PostgreSQL/PostGIS, secara langsung tanpa file `.sql` perantara.

## Data yang dimigrasikan

| Tabel | Sumber file | Isi |
|---|---|---|
| `map_kelurahan` | dissolve dari blok/bidang + `<7 digit>.TAB` | Batas kelurahan/desa + nama |
| `map_blok` | `<10 digit>bl.TAB` | Batas blok |
| `map_bidang` | `<10 digit>.TAB` | Bidang tanah (persil) |
| `map_bangunan` | `<10 digit>bg.TAB` | Bangunan |
| `map_jalan` | `<10 digit>jl.TAB` | Jaringan jalan |
| `map_sungai` | `<10 digit>sg.TAB` | Jaringan sungai/saluran |

Kode 10 digit di awal nama file = `kd_propinsi(2) + kd_dati2(2) + kd_kecamatan(3) + kd_kelurahan(3)`.

## Struktur project

```
main.py            -> entry point, baca konfigurasi dari .env, jalankan migrasi
processing.py       -> semua logic parsing .TAB, validasi geometri, insert ke Postgres
export_csv.py       -> export data dari Postgres ke CSV per kecamatan per tabel
export_sql.py       -> export data dari Postgres ke 1 file .sql (schema + data), standalone
hasil_skip.csv       -> (hasil run) daftar baris yang di-skip beserta alasannya
```

## Setup

```bash
cp .env.example .env
# isi .env sesuai kredensial & path kamu (lihat bagian Konfigurasi di bawah)

uv sync  # atau: pip install -r requirements.txt --break-system-packages
```

Requirement: PostgreSQL + PostGIS, GDAL (versi python harus sama dengan `ogr2ogr` di sistem), `psycopg2-binary`, `python-dotenv`.

## Konfigurasi (`.env`)

```env
# Wajib - untuk migrasi (main.py) dan export (export_csv.py / export_sql.py)
SOURCE_PATH=/path/ke/folder/peta       # folder hasil extract peta.zip, dicari .TAB rekursif
DB_HOST=localhost
DB_PORT=5432
DB_NAME=wonosobo_smartgis
DB_USER=miko
DB_PASSWORD=xxxxx

# Opsional
DEFAULT_USER_ID=2          # dipakai untuk kolom created_by (kecuali map_jalan, lihat catatan)
CSV_OUTPUT=hasil_skip.csv  # path file CSV daftar skip dari main.py

# Untuk export_csv.py
CSV_EXPORT_DIR=result/hasil_csv

# Untuk export_sql.py
SQL_EXPORT_FILE=result/hasil_migrasi.sql

# Untuk kedua script export - opsional, kalau kosong export semua kecamatan
KECAMATAN_FILTER=KALIWIRO,LEKSONO,SELOMERTO,KALIKAJAR
```

## Cara pakai

### 1. Migrasi (sekali jalan, atau ulang dari nol)

```bash
# WAJIB truncate dulu kalau mau run ulang, supaya data tidak dobel
psql -U $DB_USER -d $DB_NAME -c "TRUNCATE TABLE map_bidang, map_blok, map_kelurahan, map_bangunan, map_jalan, map_sungai RESTART IDENTITY;"

uv run main.py
```

Cek ringkasan di akhir log:
```
RINGKASAN MIGRASI
Bidang     : ... masuk, ... dilewati
Blok       : ... masuk, ... dilewati
Bangunan   : ... masuk, ... dilewati
Jalan      : ... masuk, ... dilewati
Sungai     : ... masuk, ... dilewati
Kelurahan  : ... masuk, ... dilewati, ... gagal (rollback)
Nama Kel.  : ... berhasil diupdate, ... kode tidak ketemu di map_kelurahan
```

`Kelurahan gagal (rollback)` harus **0**. Kalau tidak, cek traceback-nya sebelum lanjut - jangan asumsikan datanya aman.

### 2. Export ke CSV per kecamatan per tabel

```bash
uv run export_csv.py
```

Hasil: `<Jenis>_<NamaKecamatan>_<KodeKecamatan>.csv` (mis. `Bidang_Kaliwiro_040.csv`), kolom geometri dalam format hex WKB.

### 3. Export ke 1 file `.sql` standalone (schema + data)

```bash
uv run export_sql.py
```

Hasil: 1 file `.sql` berisi `CREATE EXTENSION postgis`, `CREATE TABLE IF NOT EXISTS` untuk ke-6 tabel (skema standalone, **tanpa** foreign key ke tabel `users` - supaya bisa dijalankan di database kosong tanpa dependensi tabel lain), dan semua `INSERT` untuk kecamatan yang di-filter. Siap dipakai:
```bash
psql -U <user> -d <database_baru> -f result/hasil_migrasi.sql
```

## Aturan bisnis penting

### Proyeksi (CRS)
File `.TAB` sumber **tidak semua** dalam CRS yang sama - sebagian proyeksi TM-3 (meter), sebagian sudah WGS84 (derajat). Kode selalu baca CRS asli tiap file dan transform ke `EPSG:4326`, tidak pernah asumsi.

### NOP bidang (`map_bidang`)
- NOP kosong, atau `kd_jns_op` (karakter terakhir) berupa strip `-` asli dari data → **di-skip**
- NOP 17 digit (kd_jns_op memang tidak diisi di sumber) → tetap masuk, `kd_jns_op = '-'`
- NOP rusak/ada huruf/format aneh tapi ada isinya → **tetap masuk**, kode wilayah diambil dari nama file (bukan dari NOP), field lain (`kd_blok`/`no_urut`/`kd_jns_op`) diisi `-`, NOP asli disimpan apa adanya untuk audit

### NOP bangunan (`map_bangunan`)
- NOP 21 karakter = NOP standar 18 digit + 3 digit nomor urut bangunan
- **Semua** baris dimasukkan, termasuk NOP kosong (jadi `nop = '0'`, kode wilayah tetap dari nama file) - tidak ada yang di-skip karena NOP

### Jalan (`map_jalan`) & Sungai (`map_sungai`)
- Nama kosong → `'Tanpa Nama'`
- Tipe: dicari lewat regex field apapun yang namanya mengandung `tipe`/`type` (field ini variasinya banyak antar file: `d_tipe_jln`, `d_type_jln`, `d_type`, dst - tidak di-hardcode ke satu nama). Kalau ketemu & valid sesuai `CHECK constraint` tabel → dipakai. Kalau tidak ketemu → default `'lokal'` (jalan) / `'sungai'` (sungai)
- `panjang` diisi dari field lebar sumber (`d_lbr_jln` / `d_lbr_sng`) - angka `0` tetap disimpan `0`, string kosong/`None` jadi `NULL`
- **Khusus `map_jalan`**: `created_by` dan `updated_by` di-hardcode `1` (bukan dari `DEFAULT_USER_ID`)
- Nama field di file sumber ternyata tidak konsisten (typo antar file, mis. `d_nm_jln` vs `d_nm`, `d_lbr_sng` vs `d_lbr_jln`) - kode mencoba beberapa kandidat nama field secara berurutan
- Field yang tidak ada di skema suatu file diakses lewat `ambil_field_aman()` (return `None`, bukan crash `KeyError`)

### Nama kelurahan (`map_kelurahan.name`)
File `.TAB` bidang/blok **tidak** punya info nama kelurahan. Nama diisi otomatis dari file index terpisah (pola `<7 digit>.TAB`, field `D_KD_KEL` + `D_NM_KEL`) yang berisi daftar lengkap kelurahan per kecamatan - termasuk kelurahan yang tidak punya file bidang/blok sendiri (makanya wajar ada beberapa kode dari index ini yang "tidak ketemu" pasangannya di `map_kelurahan`).

### Nama blok (`map_blok.name`)
Diisi otomatis format `"Blok " + kd_blok` (sumber tidak punya field nama blok).

## Known limitations

- Tidak semua kelurahan/desa di kabupaten Wonosobo punya file `.TAB` di folder sumber - sebagian file memang tidak ada (bukan bug migrasi).
- Beberapa file sumber punya anomali penamaan (mis. file bangunan dengan jumlah digit salah) - dilewati dengan warning eksplisit di log, tidak menghentikan proses.
- `hasil_skip.csv` mencatat semua baris bidang/blok/bangunan/jalan/sungai yang di-skip beserta alasannya, untuk keperluan audit/tindak lanjut manual.

## Validasi setelah migrasi

Contoh query pengecekan cepat:

```sql
-- Geometri valid semua?
SELECT COUNT(*) FROM map_bidang WHERE NOT ST_IsValid(geom);

-- SRID konsisten?
SELECT DISTINCT ST_SRID(geom) FROM map_bidang;

-- Jumlah baris per kecamatan cocok ke file export?
SELECT k.name, COUNT(*) FROM map_bidang b
JOIN map_kecamatan k ON b.kd_kecamatan = k.kd_kecamatan
GROUP BY k.name ORDER BY k.name;
```

Bandingkan hasil `SELECT COUNT(*)` ke `grep -c "^INSERT"` (SQL) atau jumlah baris CSV (`wc -l` dikurangi 1 untuk header) untuk memastikan data yang diekspor sinkron 100% dengan database.