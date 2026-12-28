"""İnsan doğrulamalı CAPTCHA modülü (Playwright, senkron API).

CAPTCHA çözülmez veya atlatılmaz: görsel kullanıcıya gösterilir, kodu kullanıcı yazar.
Görsel yalnızca bellekte tutulur.
"""
import time

# Portal değişirse yalnızca bu listeler güncellenir.
GORSEL_SECICILER = [
    'img[alt*="captcha" i]', 'img[src*="captcha" i]', 'img[id*="captcha" i]',
    'img[class*="captcha" i]', 'img[alt*="güvenlik" i]', 'img[alt*="doğrulama" i]',
    'canvas[id*="captcha" i]', 'img[src^="data:image"]',
]
ALAN_SECICILER = [
    'input[id*="captcha" i]', 'input[name*="captcha" i]', 'input[id="dk"]',
    'input[name="dk"]', 'input[placeholder*="güvenlik" i]',
    'input[placeholder*="doğrulama" i]', 'input[aria-label*="güvenlik" i]',
    'input[aria-label*="doğrulama" i]',
]
SIFRE_SECICI = 'input[type="password"]'


class CaptchaBulunamadi(Exception):
    pass


def _ilk_gorunen(page, seciciler):
    for secici in seciciler:
        adaylar = page.locator(secici)
        for i in range(adaylar.count()):
            if adaylar.nth(i).is_visible():
                return adaylar.nth(i)
    return None


def _bekle(page, seciciler, sure_sn):
    son = time.monotonic() + sure_sn
    while True:
        bulunan = _ilk_gorunen(page, seciciler)
        if bulunan or time.monotonic() > son:
            return bulunan
        page.wait_for_timeout(250)


def captcha_al(page, sure_sn=15):
    """CAPTCHA görselini PNG baytları olarak döndürür ve giriş alanına odaklanır."""
    gorsel = _bekle(page, GORSEL_SECICILER, sure_sn)
    alan = _bekle(page, ALAN_SECICILER, 2)
    if not gorsel or not alan:
        raise CaptchaBulunamadi("CAPTCHA görseli veya giriş alanı bulunamadı.")
    alan.focus()
    return gorsel.screenshot()


def captcha_yaz(page, kod):
    """Kullanıcının okuduğu kodu alana yazar."""
    alan = _ilk_gorunen(page, ALAN_SECICILER)
    if not alan:
        raise CaptchaBulunamadi("CAPTCHA giriş alanı bulunamadı.")
    alan.fill(kod.strip())


def giris_formu_kapandi_mi(page, sure_sn=180):
    """Şifre alanı kaybolana kadar bekler.

    Tek başına başarılı giriş kanıtı değildir; ardından e-Tebligat
    sayfasındaki filtre alanları ayrıca doğrulanmalıdır.
    """
    son = time.monotonic() + sure_sn
    while time.monotonic() < son:
        if _ilk_gorunen(page, [SIFRE_SECICI]) is None:
            return True
        page.wait_for_timeout(500)
    return False


def tani_bilgisi(page):
    """Seçicileri düzeltmek için alan özellikleri. Alan değerleri okunmaz."""
    return page.evaluate("""() => [...document.querySelectorAll('img,canvas,input')].map(e => ({
        etiket: e.tagName, id: e.id, ad: e.getAttribute('name'), tur: e.getAttribute('type'),
        alt: e.getAttribute('alt'), etiketler: [...(e.labels || [])].map(l => l.innerText).join(' '), ipucu: e.getAttribute('placeholder'),
        sinif: String(e.getAttribute('class') || '').slice(0, 60),
        kaynak: (e.getAttribute('src') || '').split(/[,?]/)[0].slice(0, 60)
    }))""")
