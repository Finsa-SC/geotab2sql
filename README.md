# geotab2sql

A Python utility to batch-convert QGIS `.TAB` spatial files (polygon and multipolygon) into PostgreSQL-ready `.sql` dump files, organized by administrative region.

---

## Overview

`geotab2sql` automates the conversion of MapInfo `.TAB` geospatial files into PostgreSQL `INSERT` statements. It handles both regular polygons and multipolygon geometries, auto-detects geometry types, organizes output by district (Kecamatan) and sub-district (Kelurahan), and generates QGIS metadata (`.qmd`) files alongside each SQL output.

---

## Features

- Converts `.TAB` files to PostgreSQL-compatible SQL using `ogr2ogr`
- Auto-detects geometry type (Polygon / MultiPolygon) and applies the correct conversion flags
- Filters and processes only target file types:
  - Plain numeric files (e.g., `3318100016.TAB`) → `qgis_location` / `qgis_kelurahan`
  - Files ending in `bl` (e.g., `3318120018bl.TAB`) → `qgis_blok`
- Skips non-polygon files (roads `jl`, rivers `sg`, points `si`, etc.)
- Organizes output into a folder hierarchy based on Kecamatan and Kelurahan codes
- Generates `.qmd` QGIS metadata files (WGS 84 / EPSG:4326) for each output
- Parallel processing via `ProcessPoolExecutor` for fast batch conversion

---

## Requirements

- Python 3.10+
- [GDAL/OGR](https://gdal.org/) (`ogr2ogr` and `ogrinfo` must be available in `PATH`)
- Python dependencies (see `pyproject.toml`):
  - `pandas`
  - `openpyxl`
  - `python-dotenv`

---

## Installation

```bash
git clone https://github.com/Finsa-SC/geotab2sql.git
cd geotab2sql

# Using uv (recommended)
uv sync

# Or using pip
pip install -r requirements.txt
```

---

## Configuration

Copy the example environment file and fill in your paths:

```bash
cp .env.example .env
```

Edit `.env`:

```env
SOURCE_PATH=/path/to/folder/containing/tab/files
SAVE_PATH=/path/to/output/folder
EXCEL_PATH_KECAMATAN=/path/to/kecamatan.xlsx
EXCEL_PATH_KELURAHAN=/path/to/kelurahan.xlsx
```

### Excel File Format

**Kecamatan (District) Excel:**
| Column Index | Content |
|---|---|
| 3 | Kecamatan code (3-digit, zero-padded) |
| 4 | Kecamatan name |

**Kelurahan (Sub-district) Excel:**
| Column Index | Content |
|---|---|
| 3 | Kecamatan code |
| 4 | Kelurahan code (3-digit, zero-padded) |
| 6 | Kelurahan name |

---

## Usage

```bash
python main.py
```

The script will:
1. Scan `SOURCE_PATH` for `.TAB` files
2. Filter to only target files (plain numeric or ending in `bl`)
3. Detect geometry type per file
4. Convert each file to a `.sql` dump and a `.qmd` metadata file
5. Save outputs organized under `SAVE_PATH`

---

## Output Structure

```
SAVE_PATH/
└── {kec_code}-{KEC_NAME}/
    ├── {kec_code}{kel_code}{kel_code}.sql       # qgis_kelurahan
    ├── {kec_code}{kel_code}{kel_code}.qmd
    └── {kel_code}-{KEL_NAME}/
        ├── {full_code}.sql                       # qgis_location
        ├── {full_code}.qmd
        └── blok/
            ├── {full_code}bl.sql                 # qgis_blok
            └── {full_code}bl.qmd
```

---

## Target File Convention

| File Pattern | Table | Description |
|---|---|---|
| `XXXXXXXXXX.TAB` (digits only) | `qgis_location` / `qgis_kelurahan` | Location or sub-district boundary |
| `XXXXXXXXXXbl.TAB` | `qgis_blok` | Block boundary |

All other suffixes (`jl`, `sg`, `si`, `tx`, `bg`, etc.) are skipped automatically.

---

## How It Works

1. **`directory_mapping()`** — Reads Excel files to build a code→name lookup for Kecamatan and Kelurahan.
2. **`get_geometry_type()`** — Runs `ogrinfo` on each file to detect the geometry type before conversion.
3. **`build_ogr2ogr_cmd()`** — Constructs the appropriate `ogr2ogr` command:
   - `MULTIPOLYGON` / `UNKNOWN` → uses `-nlt POLYGON` + `-explodecollections`
   - `POLYGON` → uses `-nlt CONVERT_TO_POLYGON`
4. **`clean_sql()`** — Strips all non-`INSERT INTO` lines from the output SQL and normalizes column name prefixes.
5. **`create_qmd()`** — Writes a QGIS metadata file with WGS 84 (EPSG:4326) CRS definition.

---

## License

MIT License — see [LICENSE](LICENSE) for details.
