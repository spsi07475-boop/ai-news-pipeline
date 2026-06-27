import os

def update_logos():
    src_dir = r"c:\Users\anmay\Desktop\Automation Project\scratch\unzipped\stitch_samaya_patrika_news_reader"
    
    # The two URLs used in the original unzipped templates
    logo_urls = [
        "https://lh3.googleusercontent.com/aida-public/AB6AXuCQwKgNgDoDeFBoXwhv8yTtRzVRZw0sPltDBeR-xlXRErdNmPkf0B4Y32bkYexAQh6Kf6v9Oo_N5IKYcN-hZkLHFhFZGnRuetPIb6kwHJvg8ptr4SiN3BckenWf7DqrHrzLrzjhYRpaWHGoJZyeH9s-ACYsJDwUp1hyVwK0NdHc2oE_u59ur7rjXO8QizVm9pA9TUwNTkgrBfBe9a1rrD8XBhz32GKrzhgti0uIx6jBzM4-EV1TUNwMagWB1DVJJTbQbCxn0nIz0v4M",
        "https://lh3.googleusercontent.com/aida-public/AB6AXuAwwoSis5sKmDkJ6Jffh_C2bo-2PJBqYMZlaIab2tvxKjv2iW1rAu2buUsFbmNfC8PM19NIdqy6vOWcxJxQnbPCgJjUbiTnOTurxLRGFsKU0H9RHvlcrmcyqX0y8o3HYSW7SPce5JEvRdG41_ppTXqHBSuI0Zy0N1c2V1ubytQcb17y6YmyHf9Qge8PClXR7_Q_sJpn0a1Xj5MzSKpo4GcoOabP3stnvOPmKPV39EQsLoFSbISMjoRoVF9km3bTL9lTGHo1kYNuFerg"
    ]
    
    for root, dirs, files in os.walk(src_dir):
        for file in files:
            if file.endswith('.html'):
                abs_path = os.path.join(root, file)
                rel_path_from_src = os.path.relpath(abs_path, src_dir)
                
                # If the file is directly in the src_dir (like index.html)
                if os.path.dirname(rel_path_from_src) == '':
                    logo_replacement = "./logo.png"
                else:
                    logo_replacement = "../logo.png"
                
                with open(abs_path, 'r', encoding='utf-8') as f:
                    content = f.read()
                
                modified = False
                for url in logo_urls:
                    if url in content:
                        content = content.replace(url, logo_replacement)
                        modified = True
                
                if modified:
                    with open(abs_path, 'w', encoding='utf-8') as f:
                        f.write(content)
                    print(f"Updated logo paths in: {rel_path_from_src} -> {logo_replacement}")

if __name__ == "__main__":
    update_logos()
