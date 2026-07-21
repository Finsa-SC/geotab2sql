import logging
import os
import dotenv

from processing import MigrasiWonosobo

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("main")


def bangun_dsn() -> str:
    """Susun connection string PostgreSQL dari variabel DB_* di .env."""
    host = os.environ.get("DB_HOST", "127.0.0.1")
    port = os.environ.get("DB_PORT", "5432")
    name = os.environ.get("DB_NAME")
    user = os.environ.get("DB_USER")
    password = os.environ.get("DB_PASSWORD", "")

    if not name or not user:
        raise SystemExit(
            "DB_NAME dan DB_USER wajib diisi di .env (lihat .env.example)"
        )

    return f"postgresql://{user}:{password}@{host}:{port}/{name}"


def main():
    dotenv.load_dotenv()

    source_path = os.environ.get("SOURCE_PATH")
    if not source_path:
        raise SystemExit("SOURCE_PATH wajib diisi di .env (folder hasil extract peta.zip)")
    if not os.path.isdir(source_path):
        raise SystemExit(f"SOURCE_PATH tidak ditemukan / bukan folder: {source_path}")

    user_id_raw = os.environ.get("DEFAULT_USER_ID")
    default_user_id = int(user_id_raw) if user_id_raw else None

    # Path output CSV untuk daftar baris yang di-skip (bidang/blok invalid).
    # Bisa diatur lewat .env (CSV_OUTPUT), default "hasil_skip.csv" di folder kerja.
    csv_output = os.environ.get("CSV_OUTPUT", "hasil_skip.csv")

    dsn = bangun_dsn()

    log.info("Sumber file : %s", source_path)
    log.info(
        "Target DB   : %s@%s:%s/%s",
        os.environ.get("DB_USER"),
        os.environ.get("DB_HOST", "127.0.0.1"),
        os.environ.get("DB_PORT", "5432"),
        os.environ.get("DB_NAME"),
    )
    log.info("Output CSV skip : %s", csv_output)

    migrasi = MigrasiWonosobo(
        dsn=dsn,
        source_dir=source_path,
        default_user_id=default_user_id,
        csv_output=csv_output,
    )
    try:
        migrasi.jalankan()
    finally:
        migrasi.close()


if __name__ == "__main__":
    main()