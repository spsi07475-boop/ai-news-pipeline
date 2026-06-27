import os
import zipfile

def pack():
    src_dir = r"c:\Users\anmay\Desktop\Automation Project\scratch\unzipped\stitch_samaya_patrika_news_reader"
    zip_path = r"c:\Users\anmay\Desktop\Automation Project\stitch_samaya_patrika_news_reader (1).zip"
    
    print(f"Packing {src_dir} into {zip_path}...")
    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
        for root, dirs, files in os.walk(src_dir):
            for file in files:
                abs_path = os.path.join(root, file)
                # Compute path relative to src_dir's parent so that the top-level folder 'stitch_samaya_patrika_news_reader' is preserved inside the zip file.
                parent_dir = os.path.dirname(src_dir)
                rel_path = os.path.relpath(abs_path, parent_dir)
                zipf.write(abs_path, rel_path)
    
    print("Packing completed successfully.")

if __name__ == "__main__":
    pack()
