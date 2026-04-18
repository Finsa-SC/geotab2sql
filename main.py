from processing import process_tab, directory_mapping

import os
import dotenv

dotenv.load_dotenv()
SAVE_PATH = os.getenv("SAVE_PATH")
SOURCE_PATH = os.getenv("SOURCE_PATH")
EXCEL_KEL = os.getenv("EXCEL_PATH_KELURAHAN")
EXCEL_KEC = os.getenv("EXCEL_PATH_KECAMATAN")

def main():
    print("Starting Converting to PSQL")
    path = os.path.join(SOURCE_PATH)
    save_path = os.path.join(SAVE_PATH)

    if not os.path.exists(path):
        print("Path doesn't exists!!")
        exit(0)

    folder_map = directory_mapping(EXCEL_KEC, EXCEL_KEL)
    if not folder_map:
        print("Kecamatan not found!!")
        return

    files = [f for f in os.listdir(path) if f.lower().endswith(".tab") ]


    for file in files:
        process_tab(os.path.join(path, file), save_path, folder_map)
        print(f"Processing {file}")

    print("Converting success!")

if __name__ == "__main__":
    main()