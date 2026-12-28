from playwright.sync_api import sync_playwright
from urllib.parse import urlparse

LOGIN_URL = "https://dijital.gib.gov.tr/portal/login"


def inspect_dropdown(page, selector, label):
    print(f"\n{'=' * 55}\n{label} SECENEKLERI\n{'=' * 55}")

    field = page.locator(selector)
    count = field.count()
    print(f"Alan: {selector} | Bulunan: {count}")

    if count == 0:
        print("Alan bulunamadi. Sayfanin guncel yapisini tekrar incelemeliyiz.")
        return

    try:
        field.first.click(timeout=5000)
        page.wait_for_timeout(500)

        options = page.locator(
            '[role="option"]:visible, '
            '.MuiAutocomplete-option:visible, '
            '.MuiMenuItem-root:visible'
        ).all_inner_texts()

        cleaned = []
        for item in options:
            text = " ".join(str(item).split())
            if text and text not in cleaned:
                cleaned.append(text)

        if cleaned:
            for index, option in enumerate(cleaned, start=1):
                print(f"{index}. {option}")
        else:
            print("Gorunur secenek bulunamadi. Acilan liste ekran goruntusuyle incelenebilir.")

    except Exception as exc:
        print(f"Acılır liste incelenemedi: {type(exc).__name__}: {exc}")

    finally:
        try:
            page.keyboard.press("Escape")
            page.wait_for_timeout(250)
        except Exception:
            pass


def inspect_logout_candidates(page):
    print(f"\n{'=' * 55}\nCIKIS / OTURUM KAPATMA ADAYLARI\n{'=' * 55}")

    candidates = page.evaluate("""
    () => {
      const visible = (el) => {
        const s = getComputedStyle(el);
        const r = el.getBoundingClientRect();
        return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0;
      };
      const norm = (s) => (s || '').toLocaleLowerCase('tr-TR');
      const words = ['çıkış', 'cikis', 'oturumu kapat', 'güvenli çıkış', 'logout', 'sign out'];
      const els = Array.from(document.querySelectorAll('button, a, [role="button"]')).filter(visible);
      return els.map(el => ({
        tag: el.tagName,
        text: (el.innerText || el.textContent || '').trim(),
        aria: el.getAttribute('aria-label') || '',
        title: el.getAttribute('title') || '',
        href: el.getAttribute('href') || ''
      })).filter(x => words.some(w =>
        norm(x.text).includes(w) || norm(x.aria).includes(w) || norm(x.title).includes(w)
      ));
    }
    """)

    if not candidates:
        print("Metin/aria/title uzerinden acik bir cikis kontrolu bulunamadi.")
        print("Bu nedenle otomatik cikis henuz kodlanmayacak.")
    else:
        for item in candidates:
            print(item)


def main():
    print("E-TEBLIGAT - FILTRE SECENEKLERI INCELEME")
    print("Bu test secim yapmaz, filtreyi uygulamaz ve tebligatlari acmaz.")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        try:
            context = browser.new_context(locale="tr-TR")
            page = context.new_page()

            page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
            input("Dijital Vergi Dairesi'ne manuel giris yap. Sonra ENTER'a bas: ")

            print("Mevcut sayfa:", urlparse(page.url).path)
            input("e-Tebligat sayfasina manuel git. Filtre bolumu gorunurken ENTER'a bas: ")
            page.wait_for_timeout(700)

            print("Sayfa yolu:", urlparse(page.url).path)
            print("Sayfa basligi:", page.title())

            # Portal incelemesinde tespit edilen kesin alan kimlikleri.
            inspect_dropdown(page, "#kurumKodu", "KURUM")
            inspect_dropdown(page, "#okunmaDurum", "OKUNMA DURUMU")

            print(f"\n{'=' * 55}\nTARIH ALANLARI\n{'=' * 55}")
            for selector in ["#tebligBasTar", "#tebligBitTar"]:
                locator = page.locator(selector)
                print(f"{selector}: {locator.count()} alan")

            print("\nBelge Turu icin ayri bir alan tespit edilmemisti.")
            print("Belge turleri, listelenen satirlardan yerel olarak siniflandirilacak.")

            pagination = page.locator(".MuiTablePagination-displayedRows").all_inner_texts()
            print("\nSayfalama metni:", pagination)

            inspect_logout_candidates(page)

            print("\nINCELEME TAMAMLANDI.")
            input("Tarayiciyi kapatmak icin ENTER'a bas: ")
        finally:
            browser.close()


if __name__ == "__main__":
    main()
