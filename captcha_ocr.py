# -*- coding: utf-8 -*-
"""GİB portalı için otomatik CAPTCHA okuma (OCR) katmanı.

Bu modül tek işi yapar: captcha_modulu ile alınan PNG baytlarını metne çevirmek.
Portalın doğrulama görseli büyük/küçük harf + rakamlardan oluştuğu için
ddddocr kullanılır; ddddocr kurulmamışsa veya hata verirse tesseract yedek olarak denenir.

GÜVENLİK NOTU: Görsel ve çözülen kod yalnızca bellekte tutulur; diske yazılmaz,
loglanmaz. OCR başarısız olursa sistem mevcut manuel akışa sorunsuz döner.
"""
import re

# GİB güvenlik sözcüğü tipik uzunluk aralığı; dışındaki çıktılar reddedilir.
MIN_LEN = 4
MAX_LEN = 8
KARAKTER_DESEN = re.compile(r"^[A-Za-z0-9]+$")

_ocr_cache = {}


def _temizle(metin):
    """OCR çıktısını normalize eder: boşlukları atar, geçersiz karakterleri eler."""
    if not metin:
        return ""
    temiz = re.sub(r"[^A-Za-z0-9]", "", str(metin))
    if MIN_LEN <= len(temiz) <= MAX_LEN and KARAKTER_DESEN.match(temiz):
        return temiz
    return ""


def _ddddocr_oku(image_bytes):
    ocr = _ocr_cache.get("ddddocr")
    if ocr is None:
        import ddddocr  # ağır import: yalnızca ilk kullanımda yüklenir
        ocr = ddddocr.DdddOcr(show_ad=False)
        _ocr_cache["ddddocr"] = ocr
    return _temizle(ocr.classification(image_bytes))


def _tesseract_oku(image_bytes):
    """Yedek yol: tesseract (büyük harfe duyarsız kalabilir, bu yüzden ikinci tercih)."""
    from PIL import Image
    import io

    ocr = _ocr_cache.get("tesseract")
    if ocr is None:
        import pytesseract
        ocr = pytesseract
        _ocr_cache["tesseract"] = ocr
    img = Image.open(io.BytesIO(image_bytes)).convert("L")
    config = "--oem 1 --psm 7 -c tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
    return _temizle(ocr.image_to_string(img, config=config))


def coz(image_bytes):
    """CAPTCHA PNG baytlarını metin olarak döndürür; güvenilmezse None."""
    if not image_bytes:
        return None
    for okuyucu in (_ddddocr_oku, _tesseract_oku):
        try:
            kod = okuyucu(image_bytes)
            if kod:
                return kod
        except Exception:
            # Kurulum eksik / model hatası -> sıradaki okuyucuya geç, akışı bozma.
            continue
    return None


def mevcut_mu():
    """En az bir OCR motoru kullanılabilir mi? (arayüzde buton göstermek için)."""
    denenecek = []
    if "ddddocr" not in _ocr_cache:
        try:
            import ddddocr  # noqa: F401
            denenecek.append(True)
        except Exception:
            pass
    else:
        denenecek.append(True)
    if not denenecek:
        try:
            import pytesseract  # noqa: F401
            from PIL import Image  # noqa: F401
            denenecek.append(True)
        except Exception:
            pass
    return bool(denenecek)
