from processing import process_tab, directory_mapping

import os
import dotenv

dotenv.load_dotenv()
SAVE_PATH = os.getenv("SAVE_PATH")
SOURCE_PATH = os.getenv("SOURCE_PATH")
EXCEL_PATH = os.getenv("EXCEL_PATH")

def main():
    save_path_input = input("Input where you want to save result: ")
    kec_code = input("Code Kecamatan you want to convert: ")

    print("Starting Converting to PSQL")
    path = os.path.join(SOURCE_PATH)
    save_path = os.path.join(SAVE_PATH, save_path_input)

    if not os.path.exists(path):
        print("Path doesn't exists!!")
        exit(0)

    folder_map = directory_mapping(EXCEL_PATH, kec_code)
    if not folder_map:
        print("Kecamatan not found!!")
        return

    files = [f for f in os.listdir(path) if f.lower().endswith(".tab") ]

    for file in files:
        process_tab(os.path.join(path, file), save_path, folder_map, kec_code)
        print(f"Processing {file}")

    print("Converting success!")

if __name__ == "__main__":
    main()