# -*- coding: utf-8 -*-
"""GİB portalı için otomatik CAPTCHA okuma (OCR) katmanı.

Bu modül tek işi yapar: captcha_modulu ile alınan PNG baytlarını metne çevirmek.
Portalın doğrulama görseli büyük/küçük harf + rakamlardan oluştuğu için
ddddocr kullanılır; ddddocr kurulmamışsa veya hata verirse tesseract yedek olarak denenir.

TANI LOGU: GİB_CAPTCHA_DEBUG=1 ortam değişkeni set edilirse, OCR motorunun
durumu ve ürettiği aday kodlar stderr'e yazılır (giriş bilgisi içermez).

GÜVENLİK NOTU: Görsel diske yazılmaz; yalnızca bellekte işlenir.
"""
import os
import re
import sys

MIN_LEN = 4
MAX_LEN = 8
KARAKTER_DESEN = re.compile(r"^[A-Za-z0-9]+$")

_ocr_cache = {}
_hata_gunlugu = []


def _debug_uygulaniyor():
    return os.environ.get("GİB_CAPTCHA_DEBUG") == "1" or os.environ.get("GIB_CAPTCHA_DEBUG") == "1"


def _log(mesaj):
    _hata_gunlugu.append(mesaj)
    if _debug_uygulaniyor():
        print("[captcha_ocr] " + mesaj, file=sys.stderr, flush=True)


def son_hatalar():
    """Son OCR denemelerinin kısa hata özeti (arayüzde göstermek için)."""
    return list(_hata_gunlugu[-3:])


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
    ham = ocr.classification(image_bytes)
    _log(f"ddddocr ham çıktı: {ham!r}")
    return _temizle(ham)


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
    ham = ocr.image_to_string(img, config=config)
    _log(f"tesseract ham çıktı: {ham!r}")
    return _temizle(ham)


def coz(image_bytes):
    """CAPTCHA PNG baytlarını metin olarak döndürür; güvenilmezse None."""
    if not image_bytes:
        _log("Boş görsel verildi.")
        return None
    _log(f"Görsel boyutu: {len(image_bytes)} bayt")
    for ad, okuyucu in (("ddddocr", _ddddocr_oku), ("tesseract", _tesseract_oku)):
        try:
            kod = okuyucu(image_bytes)
            if kod:
                _log(f"{ad} adayı kabul edildi ({len(kod)} karakter).")
                return kod
        except ImportError as exc:
            _log(f"{ad} kurulu değil: {exc}")
        except Exception as exc:
            _log(f"{ad} hatası: {type(exc).__name__}: {exc}")
    return None


def mevcut_mu():
    """En az bir OCR motoru kullanılabilir mi? (arayüzde buton göstermek için)."""
    if "ddddocr" in _ocr_cache:
        return True
    try:
        import ddddocr  # noqa: F401
        return True
    except Exception as exc:
        _log(f"ddddocr import edilemedi: {type(exc).__name__}: {exc}")
    try:
        import pytesseract  # noqa: F401
        from PIL import Image  # noqa: F401
        return True
    except Exception:
        pass
    return False
