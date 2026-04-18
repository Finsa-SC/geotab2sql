import os
import subprocess
from curses.ascii import isdigit
from sys import stdout

import pandas as pd

def get_geometry_type(input_file):
    layer_name = os.path.splitext(os.path.basename(input_file))[0]
    result = subprocess.run(
        ["ogrinfo", "-al", "-so", input_file, layer_name],
        capture_output=True, text=True
    )
    output = result.stdout + result.stderr
    for line in output.splitlines():
        if "Geometry" in line:
            return line.split(":", 1)[1].strip().upper()
    return "UNKNOWN"

def clean_sql(file_path):
    with open(file_path, "r")as file:
        content = file.read()

    lines = content.splitlines()
    clean_lines = [line for line in lines if line.strip().startswith("INSERT INTO")]

    final_content = "\n".join(clean_lines)
    final_content = final_content.replace('"public".', '')
    final_content = final_content.replace("d_nop", "nop")
    final_content = final_content.replace("d_blok", "blok")

    with open(file_path, "w")as f:
        f.write(final_content)

def create_qmd(output_path):
    qmd_content = """<!DOCTYPE qgis PUBLIC 'http://mrcc.com/qgis.dtd' 'SYSTEM'>
<qgis version="4.0.1-Norrköping">
  <identifier></identifier>
  <parentidentifier></parentidentifier>
  <language></language>
  <type>dataset</type>
  <title></title>
  <abstract></abstract>
  <links/>
  <dates/>
  <fees></fees>
  <encoding></encoding>
  <crs>
    <spatialrefsys nativeFormat="Wkt">
      <wkt>GEOGCRS["WGS 84",ENSEMBLE["World Geodetic System 1984 ensemble",MEMBER["World Geodetic System 1984 (Transit)"],MEMBER["World Geodetic System 1984 (G730)"],MEMBER["World Geodetic System 1984 (G873)"],MEMBER["World Geodetic System 1984 (G1150)"],MEMBER["World Geodetic System 1984 (G1674)"],MEMBER["World Geodetic System 1984 (G1762)"],MEMBER["World Geodetic System 1984 (G2139)"],MEMBER["World Geodetic System 1984 (G2296)"],ELLIPSOID["WGS 84",6378137,298.257223563,LENGTHUNIT["metre",1]],ENSEMBLEACCURACY[2.0]],PRIMEM["Greenwich",0,ANGLEUNIT["degree",0.0174532925199433]],CS[ellipsoidal,2],AXIS["geodetic latitude (Lat)",north,ORDER[1],ANGLEUNIT["degree",0.0174532925199433]],AXIS["geodetic longitude (Lon)",east,ORDER[2],ANGLEUNIT["degree",0.0174532925199433]],USAGE[SCOPE["Horizontal component of 3D system."],AREA["World."],BBOX[-90,-180,90,180]],ID["EPSG",4326]]</wkt>
      <proj4>+proj=longlat +datum=WGS84 +no_defs</proj4>
      <srsid>3452</srsid>
      <srid>4326</srid>
      <authid>EPSG:4326</authid>
      <description>WGS 84</description>
      <projectionacronym>longlat</projectionacronym>
      <ellipsoidacronym>EPSG:7030</ellipsoidacronym>
      <geographicflag>true</geographicflag>
    </spatialrefsys>
  </crs>
  <extent/>
</qgis>"""
    with open(output_path, 'w') as f:
        f.write(qmd_content)

def build_ogr2ogr_cmd(input_file, output_sql, table_name, layer_name, geom_type):
    cmd = [
        "ogr2ogr",
        "-f", "PGDump",
        output_sql,
        input_file,
        "-nln", table_name,
        "-t_srs", "EPSG:4326",
        "-sql", F"SELECT * FROM \"{layer_name}\"",
        "-explodecollections",
        "-lco", "GEOMETRY_NAME=geom",
        "-lco", "LAUNDER=YES",
        "-lco", "POSTGIS_VERSION=2.2",
        "-skipfailures",
        "-overwrite"
    ]

    if "MULTI" in geom_type or "COLLECTION" in geom_type or "UNKNOWN" in geom_type:
        cmd += ["-nlt", "POLYGON"]
    else:
        cmd += ["-nlt", "CONVERT_TO_POLYGON"]
    return cmd


def process_tab(input_file, base_save_path, master_map):
    file_name = os.path.basename(input_file)
    code = "".join(filter(str.isdigit, file_name))

    base_name = os.path.splitext(file_name)[0].lower()
    is_blok = base_name.endswith("bl")
    is_plain = base_name.isdigit()

    if not (is_plain or is_blok):
        return

    if len(code) < 7:
        return

    kec_code = code[4:7]
    if kec_code not in master_map:
        return

    kec_data = master_map[kec_code]
    kec_folder_name = f"{kec_code}-{kec_data['kec_name']}"

    if len(code) == 7:
        table_name = "qgis_kelurahan"
        dest_dir = os.path.join(base_save_path, kec_folder_name)
        base_output = code
    else:
        kel_code = code[7:10]
        kel_folder_name = master_map[kec_code]['kelurahan'].get(kel_code, kel_code)
        if "bl" in file_name.lower():
            table_name = "qgis_blok"
            base_output = f"{code}bl"
            dest_dir = os.path.join(base_save_path, kec_folder_name, kel_folder_name, "blok")
        else:
            table_name = "qgis_location"
            base_output = code
            dest_dir = os.path.join(base_save_path, kec_folder_name, kel_folder_name)

    os.makedirs(dest_dir, exist_ok=True)

    output_sql = os.path.join(dest_dir, f"{base_output}.sql")
    output_qmd = os.path.join(dest_dir, f"{base_output}.qmd")

    layer_name = os.path.splitext(file_name)[0]

    geom_type = get_geometry_type(input_file)

    cmd = build_ogr2ogr_cmd(input_file, output_sql, table_name, layer_name, geom_type)

    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    if os.path.exists(output_sql):
        file_size = os.path.getsize(output_sql)
        if file_size == 0:
            print(f"[!] Warning Empty file: {output_sql}")
        else:
            clean_sql(output_sql)
    else:
        print(f"[x] Failed to create {input_file}")
    create_qmd(output_qmd)

def directory_mapping(excel_kec, excel_kel):
    df_kec = pd.read_excel(excel_kec, engine='openpyxl')
    df_kel = pd.read_excel(excel_kel, engine='openpyxl')

    mapping = {}
    ##Kecamatan
    for _, row in df_kec.iterrows():
        kec_code = str(row.iloc[3]).zfill(3)
        kec_name = str(row.iloc[4]).upper().strip()
        mapping[kec_code] = {
            'kec_name': kec_name,
            'kelurahan': {}
        }

    ##Kelurahan
    for _, row in df_kel.iterrows():
        kec_code = str(row.iloc[3]).zfill(3)
        kel_code = str(row.iloc[4]).zfill(3)
        kel_name = str(row.iloc[6]).upper().strip()

        if kec_code in mapping:
            mapping[kec_code]['kelurahan'][kel_code] = f"{kel_code}-{kel_name}"
        else:
            pass

    return mapping
