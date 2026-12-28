
from playwright.sync_api import sync_playwright

print("E-Tebligat Takip - Tarayici Testi")

with sync_playwright() as p:

    browser = p.chromium.launch(
        headless=False
    )

    page = browser.new_page(
        locale="tr-TR"
    )

    print("Dijital Vergi Dairesi aciliyor...")

    page.goto(
        "https://dijital.gib.gov.tr/portal/login",
        wait_until="domcontentloaded",
        timeout=60000
    )

    print("Portal acildi.")

    input(
        "Tarayicida manuel giris yap. "
        "Bitirince PowerShell'e donup ENTER'a bas: "
    )

    print("Test tamamlandi.")

    browser.close()
