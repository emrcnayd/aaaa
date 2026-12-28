
from playwright.sync_api import sync_playwright
from urllib.parse import urlparse

print("E-TEBLIGAT PORTAL INCELEME")
print("-" * 40)

with sync_playwright() as p:

    browser = p.chromium.launch(headless=False)
    context = browser.new_context(locale="tr-TR")
    page = context.new_page()

    try:
        print("Dijital Vergi Dairesi aciliyor...")

        page.goto(
            "https://dijital.gib.gov.tr/portal/login/",
            wait_until="domcontentloaded",
            timeout=60000
        )

        print("Portal acildi.")
        print("\nManuel giris yap.")
        print("E-TEBLIGAT bolumune git.")

        input("\nListe ekrana geldiginde ENTER'a bas: ")

        print("\nSAYFA BASLIGI:")
        print(page.title())

        print("\nSAYFA ADRESI:")
        print(urlparse(page.url).path)

        print("\nGORUNEN BASLIKLAR:")

        headings = page.locator(
            "h1:visible, h2:visible, h3:visible"
        ).all_inner_texts()

        for heading in headings[:30]:
            print("-", heading.strip())

        print("\nTABLO SUTUNLARI:")

        headers = page.locator(
            "th:visible, [role='columnheader']:visible"
        ).all_inner_texts()

        for header in headers[:40]:
            print("-", header.strip())

        if not headers:
            print("Standart tablo basligi bulunamadi.")

        print("\nGORUNEN BUTONLAR:")

        buttons = page.locator(
            "button:visible"
        ).all_inner_texts()

        for button in buttons[:30]:
            if button.strip():
                print("-", button.strip())

        print("\nINCELEME TAMAMLANDI.")

        input("\nKapatmak icin ENTER'a bas: ")

    finally:
        browser.close()
