# -*- coding: utf-8 -*-
"""E-Tebligat browser worker v0.7.0; human-solved CAPTCHA, automatic filtering, read-only scans."""

import argparse
import base64
import queue
import threading
import json
import re
import sys
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

import captcha_modulu as cm
import captcha_ocr

LOGIN_URL = "https://dijital.gib.gov.tr/portal/login"
MAX_PAGES = 500


def write_json_atomic(path: Path, payload: dict):
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temp_path.replace(path)


def read_json(path: Path):
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def normalize(value):
    value = str(value or "").strip().upper()
    replacements = {
        "İ": "I", "ı": "I", "Ş": "S", "ş": "S",
        "Ğ": "G", "ğ": "G", "Ü": "U", "ü": "U",
        "Ö": "O", "ö": "O", "Ç": "C", "ç": "C",
    }
    for old, new in replacements.items():
        value = value.replace(old, new)
    value = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in value if not unicodedata.combining(ch)).strip()


def find_column(headers, keyword):
    target = normalize(keyword)
    for index, header in enumerate(headers):
        if normalize(header) == target:
            return index
    for index, header in enumerate(headers):
        if target in normalize(header):
            return index
    return None


def parse_date(value):
    value = str(value or "").strip()
    for fmt in (
        "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y",
        "%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y",
    ):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            pass
    return None


def classify_institution(value):
    value = normalize(value)
    if "GELIR IDARESI BASKANLIGI" in value:
        return "GİB"
    if "VERGI DENETIM KURULU" in value or value == "VDK":
        return "VDK"
    return None


def classify_document(value, institution):
    value = normalize(value)
    if "ODEME EMRI" in value or "ODEME EMIR" in value:
        return None
    if "KEYS" in value:
        return "KEYS-YAZI"
    if "IHBAR" in value:
        return "İHBARNAME"
    if institution == "VDK" and "VDK BELGESI" in value:
        return "VDK BELGESİ - TÜRÜ BELİRTİLMEMİŞ"
    return None


def read_visible_table(page):
    return page.evaluate(
        """
        () => {
            function visible(el) {
                const style = getComputedStyle(el);
                const rect = el.getBoundingClientRect();
                return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
            }
            function text(el) {
                return (el.innerText || el.textContent || '').trim();
            }
            let selected = null;
            const tables = Array.from(document.querySelectorAll('table')).filter(visible);
            for (const table of tables) {
                const headerRow = table.querySelector('thead tr:last-child');
                if (!headerRow) continue;
                const headers = Array.from(headerRow.children)
                    .filter(cell => cell.tagName === 'TH' || cell.tagName === 'TD')
                    .map(text);
                const combined = headers.join(' ').toUpperCase();
                if (combined.includes('GÖNDEREN KURUM') && combined.includes('BELGE TÜRÜ')) {
                    const rows = Array.from(table.querySelectorAll('tbody tr'))
                        .filter(visible)
                        .map(row => Array.from(row.children)
                            .filter(cell => cell.tagName === 'TD' || cell.tagName === 'TH')
                            .map(text))
                        .filter(row => row.length > 0);
                    selected = {headers, rows};
                    break;
                }
            }
            if (!selected) {
                const root = document.querySelector('[role="grid"], [role="table"]');
                if (root && visible(root)) {
                    const headers = Array.from(root.querySelectorAll('[role="columnheader"]')).filter(visible).map(text);
                    const rows = Array.from(root.querySelectorAll('[role="row"]')).filter(visible).map(row =>
                        Array.from(row.querySelectorAll('[role="gridcell"], [role="cell"]')).filter(visible).map(text)
                    ).filter(row => row.length > 0);
                    const combined = headers.join(' ').toUpperCase();
                    if (combined.includes('GÖNDEREN KURUM') && combined.includes('BELGE TÜRÜ')) {
                        selected = {headers, rows};
                    }
                }
            }
            const pagination = Array.from(document.querySelectorAll('.MuiTablePagination-displayedRows')).find(visible);
            const nextButton = document.querySelector('button[aria-label="Go to next page"]');
            return {
                table: selected,
                pageLabel: pagination ? text(pagination) : '',
                nextExists: !!nextButton,
                nextDisabled: nextButton ? (nextButton.disabled || nextButton.getAttribute('aria-disabled') === 'true') : true
            };
        }
        """
    )


def parse_pagination(label):
    match = re.search(r"(\d+)\s*[–-]\s*(\d+)\s*/\s*(\d+)", str(label or ""))
    return tuple(map(int, match.groups())) if match else None


def get_cell(row, index):
    if index is None or index >= len(row):
        return ""
    return str(row[index]).strip()


def collect_all_pages(page):
    all_rows = []
    headers_reference = None
    page_number = 1
    portal_total = None
    complete = True
    seen_labels = set()

    while page_number <= MAX_PAGES:
        snapshot = read_visible_table(page)
        if not snapshot["table"]:
            raise RuntimeError("e-Tebligat tablosu bulunamadı. Giriş ve filtrelenmiş listeyi kontrol et.")

        headers = snapshot["table"]["headers"]
        rows = snapshot["table"]["rows"]
        label = snapshot["pageLabel"]

        if headers_reference is None:
            headers_reference = headers
        elif headers != headers_reference:
            raise RuntimeError("Sayfalar arasında tablo sütunları değişti; güvenli tarama durduruldu.")

        pagination = parse_pagination(label)
        if pagination:
            first, last, portal_total = pagination
            if label in seen_labels:
                raise RuntimeError("Sayfalama aynı sayfayı tekrar gösterdi; tarama durduruldu.")
            seen_labels.add(label)
            print(f"Sayfa {page_number}: {label} | {len(rows)} satır", flush=True)
        else:
            complete = False
            print(f"Sayfa {page_number}: sayfa bilgisi okunamadı | {len(rows)} satır", flush=True)

        all_rows.extend(rows)

        if snapshot["nextDisabled"]:
            break
        if not snapshot["nextExists"]:
            complete = False
            break

        previous_label = label
        page.locator('button[aria-label="Go to next page"]').click()
        try:
            page.wait_for_function(
                """previous => {
                    const el = document.querySelector('.MuiTablePagination-displayedRows');
                    return el && el.innerText.trim() !== previous;
                }""",
                arg=previous_label,
                timeout=20000,
            )
        except Exception as exc:
            raise RuntimeError(f"Sonraki sayfa yüklenemedi: {exc}") from exc
        page.wait_for_timeout(400)
        page_number += 1
    else:
        complete = False
        raise RuntimeError(f"Sayfa sınırına ({MAX_PAGES}) ulaşıldı.")

    if portal_total is not None and len(all_rows) != portal_total:
        complete = False

    return headers_reference, all_rows, portal_total, complete, page_number


def scan_current_list(page, command):
    started_at = datetime.now().isoformat(timespec="seconds")
    headers, rows, portal_total, complete, pages_read = collect_all_pages(page)

    institution_idx = find_column(headers, "Gönderen Kurum")
    unit_idx = find_column(headers, "Alt Birim")
    document_idx = find_column(headers, "Belge Türü")
    doc_no_idx = find_column(headers, "Belge No")
    sent_idx = find_column(headers, "Gönderme Tarihi")
    delivery_idx = find_column(headers, "Tebliğ Tarihi")

    if any(index is None for index in (institution_idx, document_idx, sent_idx)):
        raise RuntimeError("Gerekli sütunlardan biri bulunamadı: Gönderen Kurum, Belge Türü veya Gönderme Tarihi.")

    selected_institution = command.get("institution_filter")
    start_date = datetime.fromisoformat(command["start_date"]).date() if command.get("start_date") else None
    end_date = datetime.fromisoformat(command["end_date"]).date() if command.get("end_date") else None
    if start_date and end_date and start_date > end_date:
        raise RuntimeError("Başlangıç tarihi bitiş tarihinden büyük olamaz.")

    records = []
    excluded_institution = 0
    excluded_document = 0
    date_errors = 0
    unmatched_documents = {}

    for row in rows:
        institution_raw = get_cell(row, institution_idx)
        document_raw = get_cell(row, document_idx)
        if not institution_raw and not document_raw:
            continue

        institution = classify_institution(institution_raw)
        if institution is None or institution != selected_institution:
            excluded_institution += 1
            continue

        document_type = classify_document(document_raw, institution)
        if document_type is None:
            excluded_document += 1
            normalized_doc = normalize(document_raw)
            if "ODEME EMRI" not in normalized_doc and "ODEME EMIR" not in normalized_doc:
                unmatched_documents[document_raw or "(Belge türü boş)"] = unmatched_documents.get(document_raw or "(Belge türü boş)", 0) + 1
            continue

        sent_datetime = parse_date(get_cell(row, sent_idx))
        if sent_datetime is None:
            date_errors += 1
            continue
        sent_day = sent_datetime.date()
        if start_date and sent_day < start_date:
            continue
        if end_date and sent_day > end_date:
            continue

        records.append({
            "institution": institution,
            "unit": get_cell(row, unit_idx),
            "document_type": document_type,
            "document_no": get_cell(row, doc_no_idx),
            "sent_at": sent_datetime.strftime("%d.%m.%Y %H:%M:%S"),
            "delivery_at": get_cell(row, delivery_idx),
        })

    finished_at = datetime.now().isoformat(timespec="seconds")
    return {
        "command_id": command.get("command_id"),
        "started_at": started_at,
        "finished_at": finished_at,
        "institution_filter": selected_institution,
        "portal_total": portal_total,
        "pages_read": pages_read,
        "rows_read": len(rows),
        "complete": complete,
        "records": records,
        "excluded_institution": excluded_institution,
        "excluded_document": excluded_document,
        "date_errors": date_errors,
        "unmatched_documents": unmatched_documents,
    }




# -----------------------------------------------------------------------------
# Automatic portal navigation and institution filtering (v0.6)
# -----------------------------------------------------------------------------

def navigate_to_ete_application(page):
    """Navigate to e-Tebligat after the user completes portal login.

    Do not infer authentication failure from the URL alone: the GIB portal is
    a client-side application and the visible route can lag behind the
    authenticated UI. The e-Tebligat filter controls are the positive signal.
    """
    parsed = urlparse(page.url)
    if parsed.hostname != "dijital.gib.gov.tr":
        raise RuntimeError(
            "Portal adresi doğrulanamadı; yalnızca dijital.gib.gov.tr üzerinde devam edilebilir."
        )

    kurum_field = page.locator("#kurumKodu")
    okunma_field = page.locator("#okunmaDurum")

    # Strongest positive signal: the authenticated e-Tebligat form is already
    # rendered. Check this BEFORE looking at /portal/login in the address bar.
    if kurum_field.count() == 1 and kurum_field.is_visible():
        try:
            okunma_field.wait_for(state="visible", timeout=5000)
            return
        except Exception as exc:
            raise RuntimeError(
                "Kurum alanı görünüyor ancak Okunma Durumu alanı yüklenmedi; sayfa tam hazır değil."
            ) from exc

    # If a password field is still visible, the login form is likely still
    # active. Do not retry credentials or submit anything automatically.
    password_visible = page.locator('input[type="password"]:visible').count() > 0
    if password_visible:
        raise RuntimeError(
            "Giriş ekranı hâlâ görünür. CAPTCHA/güvenlik doğrulamasını tamamla ve Giriş'e manuel bas."
        )

    # Try the portal's own e-Tebligat navigation link first.
    link = page.locator('a[href="/portal/e-tebligat"]:visible').first
    if link.count() > 0:
        try:
            link.click(timeout=10000)
        except Exception as exc:
            raise RuntimeError(
                f"e-Tebligat menü bağlantısına tıklanamadı: {exc}"
            ) from exc

    # Whether navigation used the menu or direct SPA route, wait for the
    # actual authenticated page controls rather than relying on URL matching.
    try:
        kurum_field.wait_for(state="visible", timeout=20000)
    except Exception:
        # Some portal sessions do not expose the menu link in the DOM. A direct
        # route is attempted only after the visible password/login form is gone.
        current_path = urlparse(page.url).path.lower()
        if current_path.rstrip("/") != "/portal/e-tebligat":
            try:
                page.goto(
                    "https://dijital.gib.gov.tr/portal/e-tebligat",
                    wait_until="domcontentloaded",
                    timeout=60000,
                )
            except Exception as exc:
                raise RuntimeError(
                    f"e-Tebligat sayfası açılamadı: {exc}"
                ) from exc

        try:
            kurum_field.wait_for(state="visible", timeout=25000)
        except Exception as exc:
            password_visible = (
                page.locator('input[type="password"]:visible').count() > 0
            )
            current_path = urlparse(page.url).path
            if password_visible or "/portal/login" in current_path.lower():
                raise RuntimeError(
                    "Portal hâlâ giriş ekranını gösteriyor. Manuel girişin tamamlandığını ve CAPTCHA sonucunu kontrol et."
                ) from exc
            raise RuntimeError(
                "Giriş sonrası e-Tebligat filtre alanı (#kurumKodu) yüklenemedi. "
                f"Mevcut sayfa yolu: {current_path}. Portal ekranını kontrol et."
            ) from exc

    # Confirm the second known filter exists too; this guards against a stale
    # or partially rendered page before any filter action is attempted.
    if okunma_field.count() != 1 or not okunma_field.is_visible():
        raise RuntimeError(
            "e-Tebligat sayfası kısmen yüklendi ancak Okunma Durumu alanı bulunamadı."
        )


def _institution_option_locator(page):
    return page.locator(
        '[role="option"]:visible, .MuiAutocomplete-option:visible, .MuiMenuItem-root:visible'
    )


def _matches_institution_option(option_text: str, institution: str) -> bool:
    value = normalize(option_text)
    if institution == "GİB":
        return "GELIR IDARESI BASKANLIGI" in value
    if institution == "VDK":
        return "VERGI DENETIM KURULU" in value or value == "VDK" or value.startswith("VDK ")
    return False


def select_institution_option(page, institution: str):
    """Open the account-specific MUI institution list and select a matching option.

    Returns (selected, visible_options). A missing institution is a normal skip,
    while an unreadable/empty dropdown is treated as an error.
    """
    field = page.locator("#kurumKodu")
    if field.count() != 1:
        raise RuntimeError("Kurum alanı (#kurumKodu) tekil olarak bulunamadı.")

    # A previous institution may still be selected. Clear only this filter field
    # before opening the account-specific options so the next institution can
    # be selected reliably. This does not affect portal records.
    try:
        field.fill("", timeout=3000)
    except Exception:
        field.click(timeout=5000)
        field.press("Control+A")
        field.press("Backspace")

    field.click(timeout=8000)
    page.wait_for_timeout(350)
    options = _institution_option_locator(page)
    if options.count() == 0:
        # MUI autocomplete can need an explicit arrow-down to open its popup.
        field.press("ArrowDown")
        page.wait_for_timeout(350)
        options = _institution_option_locator(page)

    option_texts = []
    for index in range(options.count()):
        try:
            label = " ".join(options.nth(index).inner_text(timeout=1500).split())
        except Exception:
            label = ""
        if label and label not in option_texts:
            option_texts.append(label)

    matched_index = None
    seen_labels = []
    for index in range(options.count()):
        try:
            label = " ".join(options.nth(index).inner_text(timeout=1500).split())
        except Exception:
            label = ""
        if label and label not in seen_labels:
            seen_labels.append(label)
            if _matches_institution_option(label, institution):
                matched_index = index
                break

    if not option_texts:
        page.keyboard.press("Escape")
        raise RuntimeError("Kurum açılır listesi açıldı ancak seçenekler okunamadı.")

    if matched_index is None:
        page.keyboard.press("Escape")
        return False, option_texts

    options.nth(matched_index).click(timeout=8000)
    page.wait_for_timeout(300)
    return True, option_texts


def apply_institution_filter(page, institution: str):
    selected, options = select_institution_option(page, institution)
    if not selected:
        return False, options

    # Portal date inputs refer to tebliğ date, not the Gönderme Tarihi used by
    # our local filter. Keep them empty so they cannot silently narrow results.
    for selector in ("#tebligBasTar", "#tebligBitTar"):
        field = page.locator(selector)
        if field.count() == 1:
            field.fill("")

    # Deliberately leave #okunmaDurum empty: both read and unread records count.
    filter_button = page.get_by_role("button", name=re.compile(r"^FİLTRELE$", re.IGNORECASE))
    if filter_button.count() != 1:
        raise RuntimeError("FİLTRELE butonu tekil olarak bulunamadı.")
    previous_label = ""
    pagination_label = page.locator(".MuiTablePagination-displayedRows")
    if pagination_label.count() == 1:
        try:
            previous_label = pagination_label.inner_text(timeout=1500).strip()
        except Exception:
            previous_label = ""

    filter_button.click(timeout=10000)

    pagination_label.wait_for(state="visible", timeout=25000)
    # The portal refreshes the Material UI table asynchronously. A short
    # settling wait is retained even when the visible count stays identical.
    page.wait_for_timeout(1200)

    # Start from page one if a previous filter left the paginator elsewhere.
    first_button = page.locator('button[aria-label="Go to first page"]')
    if first_button.count() == 1 and not first_button.is_disabled():
        old_label = page.locator(".MuiTablePagination-displayedRows").inner_text()
        first_button.click()
        try:
            page.wait_for_function(
                """previous => {
                    const el = document.querySelector('.MuiTablePagination-displayedRows');
                    return el && el.innerText.trim() !== previous;
                }""",
                arg=old_label,
                timeout=12000,
            )
        except Exception:
            page.wait_for_timeout(500)

    return True, options


def scan_all_available_institutions(page, command, status_path: Path):
    """Scan GİB and VDK options that are actually available for this taxpayer."""
    started_at = datetime.now().isoformat(timespec="seconds")
    navigate_to_ete_application(page)

    available = []
    skipped = []
    institution_results = []

    for institution in ("GİB", "VDK"):
        write_json_atomic(status_path, {
            "state": "scanning",
            "message": f"{institution} kurum seçeneği aranıyor ve filtre uygulanıyor.",
            "institution": institution,
        })
        selected, option_texts = apply_institution_filter(page, institution)
        if not selected:
            skipped.append(institution)
            print(
                f"{institution}: bu mükellef hesabında kurum seçeneği bulunmadı; atlandı.",
                flush=True,
            )
            continue

        available.append(institution)
        print(f"{institution}: kurum filtresi uygulandı.", flush=True)
        write_json_atomic(status_path, {
            "state": "scanning",
            "message": f"{institution} kayıtlarının tüm sayfaları okunuyor.",
            "institution": institution,
        })

        result = scan_current_list(page, {
            **command,
            "institution_filter": institution,
        })
        institution_results.append(result)

    if not institution_results:
        raise RuntimeError(
            "Bu mükellef hesabında GİB veya VDK kurum seçeneği bulunamadı. Kurum listesini ve portal oturumunu kontrol et."
        )

    records = []
    portal_totals = []
    total_pages = 0
    total_rows = 0
    complete = True
    excluded_institution = 0
    excluded_document = 0
    date_errors = 0
    unmatched_documents = {}

    for result in institution_results:
        records.extend(result.get("records", []))
        if result.get("portal_total") is not None:
            portal_totals.append(int(result["portal_total"]))
        total_pages += int(result.get("pages_read", 0))
        total_rows += int(result.get("rows_read", 0))
        complete = complete and bool(result.get("complete"))
        excluded_institution += int(result.get("excluded_institution", 0))
        excluded_document += int(result.get("excluded_document", 0))
        date_errors += int(result.get("date_errors", 0))
        for name, count in (result.get("unmatched_documents") or {}).items():
            unmatched_documents[name] = unmatched_documents.get(name, 0) + int(count)

    portal_total = sum(portal_totals) if len(portal_totals) == len(institution_results) else None
    if portal_total is not None and total_rows != portal_total:
        complete = False

    return {
        "command_id": command.get("command_id"),
        "started_at": started_at,
        "finished_at": datetime.now().isoformat(timespec="seconds"),
        "institution_filter": "GİB + VDK (mevcut olanlar)",
        "available_institutions": available,
        "skipped_institutions": skipped,
        "portal_total": portal_total,
        "pages_read": total_pages,
        "rows_read": total_rows,
        "complete": complete,
        "records": records,
        "excluded_institution": excluded_institution,
        "excluded_document": excluded_document,
        "date_errors": date_errors,
        "unmatched_documents": unmatched_documents,
        "browser_closed_after_scan": True,
    }

def _visible_login_inputs(frame):
    """Return visible input metadata without reading input values."""
    return frame.evaluate("""
    () => {
        const all = Array.from(document.querySelectorAll('input'));
        function isVisible(el) {
            const style = getComputedStyle(el);
            const rect = el.getBoundingClientRect();
            return style.display !== 'none' && style.visibility !== 'hidden' &&
                   rect.width > 0 && rect.height > 0;
        }
        return all.map((el, index) => {
            const labelledBy = (el.getAttribute('aria-labelledby') || '')
                .split(/\\s+/).filter(Boolean)
                .map(id => document.getElementById(id))
                .filter(Boolean).map(node => node.innerText || node.textContent || '')
                .join(' ');
            const labels = Array.from(el.labels || [])
                .map(node => node.innerText || node.textContent || '').join(' ');
            const parent = el.closest('.MuiFormControl-root, .MuiTextField-root, label');
            const parentText = parent ? (parent.innerText || '').slice(0, 180) : '';
            return {
                index,
                type: (el.getAttribute('type') || 'text').toLowerCase(),
                name: el.getAttribute('name') || '',
                id: el.id || '',
                placeholder: el.getAttribute('placeholder') || '',
                aria: el.getAttribute('aria-label') || '',
                autocomplete: el.getAttribute('autocomplete') || '',
                label: labels,
                labelledBy,
                parentText,
                visible: isVisible(el),
                disabled: !!el.disabled,
                readOnly: !!el.readOnly
            };
        }).filter(item => item.visible && !item.disabled && !item.readOnly);
    }
    """)


def fill_login_fields(page, username: str, password: str):
    """Fill only clearly identified username/password fields; never submit the form."""
    if urlparse(page.url).hostname != "dijital.gib.gov.tr":
        raise RuntimeError("Güvenlik nedeniyle otomatik doldurma yalnızca dijital.gib.gov.tr alan adında kullanılabilir.")
    if not username or not password:
        raise RuntimeError("Bu mükellef için kullanıcı kodu veya şifre boş.")

    diagnostics = []
    for frame in page.frames:
        try:
            fields = _visible_login_inputs(frame)
        except Exception:
            continue

        password_fields = [item for item in fields if item["type"] == "password"]
        if len(password_fields) != 1:
            diagnostics.append(f"Parola alanı sayısı: {len(password_fields)}")
            continue

        excluded_terms = ("CAPTCHA", "GUVENLIK", "DOGRULAMA", "SMS", "EPOSTA", "EMAIL", "TELEFON", "OTP")
        scored = []
        for item in fields:
            if item["type"] in ("password", "hidden", "submit", "button", "checkbox", "radio"):
                continue
            searchable = normalize(" ".join([
                item["name"], item["id"], item["placeholder"], item["aria"],
                item["autocomplete"], item["label"], item["labelledBy"], item["parentText"]
            ]))
            if any(term in searchable for term in excluded_terms):
                continue
            score = 0
            if item["autocomplete"].lower() == "username":
                score += 120
            if "KULLANICI" in searchable or "USERNAME" in searchable or "USER NAME" in searchable:
                score += 110
            if any(term in searchable for term in ("VERGI KIMLIK", "VKN", "TCKN", "KIMLIK NO")):
                score += 90
            if "KODU" in searchable:
                score += 25
            if score > 0:
                scored.append((score, item))

        username_field = None
        if scored:
            scored.sort(key=lambda pair: pair[0], reverse=True)
            highest = scored[0][0]
            best = [item for score, item in scored if score == highest]
            if len(best) == 1:
                username_field = best[0]
        else:
            # Safe fallback only when there is exactly one visible text-like field.
            fallback = [
                item for item in fields
                if item["type"] in ("text", "number", "tel")
                and not any(term in normalize(" ".join([
                    item["name"], item["id"], item["placeholder"], item["aria"],
                    item["label"], item["labelledBy"], item["parentText"]
                ])) for term in excluded_terms)
            ]
            if len(fallback) == 1:
                username_field = fallback[0]

        if username_field is None:
            safe_fields = [
                f"type={x['type']}, id={x['id']!r}, name={x['name']!r}, placeholder={x['placeholder']!r}"
                for x in fields
            ]
            diagnostics.append("Kullanıcı alanı güvenli biçimde ayırt edilemedi. Alanlar: " + "; ".join(safe_fields))
            continue

        try:
            frame.locator("input").nth(username_field["index"]).fill(username, timeout=5000)
            frame.locator("input").nth(password_fields[0]["index"]).fill(password, timeout=5000)
            return {
                "username_field": username_field.get("label") or username_field.get("placeholder") or username_field.get("id") or username_field.get("name") or "kullanıcı alanı",
                "password_filled": True,
            }
        except Exception as exc:
            # Hata metni yazılan değeri içerebilir; yalnızca türünü kaydet.
            diagnostics.append(f"Giriş alanları doldurulamadı ({type(exc).__name__}).")

    detail = " | ".join(diagnostics[-3:])
    raise RuntimeError("Giriş alanları güvenli şekilde tespit edilemedi. " + detail)



def publish_captcha(page, status_path: Path, prefix: str = "", wait_seconds: int = 15, ocr_uygula: bool = True):
    """CAPTCHA görselini arayüze iletir; bulunamazsa tarayıcıda elle giriş yolu kalır.

    ocr_uygula=True ise görsel önce otomatik okunur (captcha_ocr). OCR tutarsa
    kod doğrudan yazılır ve tek deneme yapılır; tutmazsa mevcut manuel akış aynen sürer.
    """
    try:
        image = cm.captcha_al(page, wait_seconds)
    except Exception as exc:
        payload = {
            "state": "captcha_missing",
            "message": prefix + "CAPTCHA alanı algılanamadı. Doğrulamayı Chromium penceresinde tamamlayıp Giriş'e bas.",
        }
        if isinstance(exc, cm.CaptchaBulunamadi):
            try:
                payload["diagnostics"] = cm.tani_bilgisi(page)
            except Exception:
                pass
        write_json_atomic(status_path, payload)
        return
    if ocr_uygula:
        try:
            otomatik_kod = captcha_ocr.coz(image)
        except Exception:
            otomatik_kod = None
        if otomatik_kod:
            # Kısa log: yalnızca uzunluk bilgisi yazılır, kod değeri loglanmaz.
            print(f"OCR adayı üretildi ({len(otomatik_kod)} karakter), otomatik denenecek.", flush=True)
            submit_captcha(page, otomatik_kod, status_path, kaynak="ocr")
            return
    write_json_atomic(status_path, {
        "state": "captcha_wait",
        "message": prefix + "Resimdeki doğrulama kodunu yazıp gönder.",
        "captcha_image": base64.b64encode(image).decode("ascii"),
        "captcha_id": str(time.time_ns()),
    })


def _yeniden_dene(page, status_path: Path, kalan_deneme: int, mesaj: str):
    """OCR denemesi tutmadıysa yeni görsel al; deneme bittiyse arayüzde elle kod ekranına dön."""
    if kalan_deneme <= 0:
        publish_captcha(page, status_path, mesaj, 5)
        return
    sonuc = otomatik_giris_dene(page, status_path, kalan_deneme=kalan_deneme - 1)
    if sonuc != "logged_in":
        write_json_atomic(status_path, {
            "state": "captcha_wait_retry",
            "message": mesaj + "Otomatik denemeler tükendi; aşağıdaki koda elle bakabilirsin.",
        })


def otomatik_giris_dene(page, status_path: Path, kalan_deneme: int = 2):
    """Görseli al -> OCR -> kodu yaz -> Giriş'e bas -> sonucu doğrula. Döndürür: 'logged_in' | 'bekliyor'."""
    def _ocr_log(metin):
        # OCR teşhis satırları worker.log'a kalıcı yazılır (giriş bilgisi içermez).
        try:
            with open(status_path.parent / "worker.log", "a", encoding="utf-8") as fh:
                fh.write(f"[otomatik] {metin}\n")
        except Exception:
            pass

    write_json_atomic(status_path, {"state": "logging_in", "message": "CAPTCHA otomatik okunuyor..."})
    _ocr_log("Otomatik çözümleme başladı.")
    if not captcha_ocr.mevcut_mu():
        detay = " | ".join(captcha_ocr.son_hatalar())
        _ocr_log("OCR motoru YOK. " + detay)
        write_json_atomic(status_path, {
            "state": "captcha_wait",
            "message": "Otomatik okuma motoru kurulu değil; kodu elle gir. (" + detay[-160:] + ")",
        })
        publish_captcha(page, status_path, ocr_uygula=False)
        return "bekliyor"
    try:
        image = cm.captcha_al(page, 15)
    except Exception as exc:
        _ocr_log(f"Görsel alınamadı: {type(exc).__name__}: {exc}")
        publish_captcha(page, status_path, "", 5)
        return "bekliyor"
    _ocr_log(f"Görsel alındı: {len(image)} bayt")
    try:
        kod = captcha_ocr.coz(image)
    except Exception as exc:
        _ocr_log(f"OCR istisna: {type(exc).__name__}: {exc}")
        kod = None
    if not kod:
        # OCR motoru yok/okuyamadı: görseli arayüze bırak, manuel akışa dön.
        try:
            detay = " | ".join(captcha_ocr.son_hatalar())
        except Exception:
            detay = ""
        _ocr_log("OCR aday üretmedi: " + detay)
        msg = "Kod otomatik okunamadı. Resimdeki doğrulama kodunu yazıp gönder."
        if detay:
            msg += " (OCR: " + detay[-200:] + ")"
        write_json_atomic(status_path, {
            "state": "captcha_wait",
            "message": msg,
            "captcha_image": base64.b64encode(image).decode("ascii"),
            "captcha_id": str(time.time_ns()),
        })
        return "bekliyor"
    _ocr_log(f"OCR adayı kabul edildi ({len(kod)} karakter), forma yazılıyor.")
    print(f"OCR adayı üretildi ({len(kod)} karakter), otomatik denenecek.", flush=True)
    submit_captcha(page, kod, status_path, kaynak="ocr", kalan_deneme=kalan_deneme)
    try:
        durum = (read_json(status_path) or {}).get("state")
    except Exception:
        durum = None
    return "logged_in" if durum == "logged_in" else "bekliyor"


def submit_captcha(page, code: str, status_path: Path, kaynak: str = "kullanici", kalan_deneme: int = 2):
    """Yazılan/okunan kodla tek bir giriş denemesi yapar.

    kaynak='ocr' ise başarısızlıkta sessizce yeni görselle yeniden denenir (_yeniden_dene);
    kullanıcı kodunda davranış eskisiyle birebir aynıdır.
    """
    write_json_atomic(status_path, {"state": "logging_in", "message": "Giriş deneniyor..."})
    try:
        if urlparse(page.url).hostname != "dijital.gib.gov.tr":
            raise RuntimeError("Portal adresi doğrulanamadı.")
        cm.captcha_yaz(page, code)
        button = page.get_by_role("button", name=re.compile(r"^\s*g[iİ]r[iİ]ş(\s+yap)?\s*$", re.IGNORECASE))
        if button.count() != 1:
            write_json_atomic(status_path, {
                "state": "manual_login",
                "message": "Kod yazıldı ancak Giriş butonu bulunamadı. Chromium'da Giriş'e kendin bas.",
            })
            return
        button.click(timeout=10000)
    except Exception as exc:
        write_json_atomic(status_path, {
            "state": "captcha_missing",
            "message": f"Kod gönderilemedi ({type(exc).__name__}). Girişi Chromium penceresinde tamamla.",
        })
        return

    if not cm.giris_formu_kapandi_mi(page, 20):
        if kaynak == "ocr":
            _yeniden_dene(page, status_path, kalan_deneme,
                          "Otomatik kod reddedildi, yeniden deneniyor... ")
            return
        publish_captcha(page, status_path, "Giriş tamamlanmadı; bilgileri veya kodu kontrol et. ", 5)
        return
    try:
        navigate_to_ete_application(page)
    except Exception as exc:
        write_json_atomic(status_path, {"state": "manual_login", "message": str(exc)})
        return
    write_json_atomic(status_path, {
        "state": "logged_in",
        "message": "Giriş başarılı, e-Tebligat sayfası açık. Taramayı Başlat'a basabilirsin.",
    })


def inspect_current_page(page):
    """Collect safe UI metadata; never reads input values or page record text."""
    return page.evaluate(
        r"""
        () => {
            function visible(el) {
                const style = getComputedStyle(el);
                const rect = el.getBoundingClientRect();
                return style.display !== 'none' &&
                       style.visibility !== 'hidden' &&
                       rect.width > 0 && rect.height > 0;
            }
            function text(el) {
                return (el.innerText || el.textContent || '')
                    .replace(/\s+/g, ' ').trim().slice(0, 180);
            }

            const navCandidates = [];
            const seen = new Set();
            for (const el of document.querySelectorAll(
                'a,button,[role="button"],[role="menuitem"]'
            )) {
                if (!visible(el)) continue;
                const item = {
                    tag: el.tagName,
                    text: text(el),
                    aria: el.getAttribute('aria-label') || '',
                    title: el.getAttribute('title') || '',
                    href: el.getAttribute('href') || '',
                    role: el.getAttribute('role') || '',
                    className: typeof el.className === 'string' ? el.className : ''
                };
                const descriptor = `${item.text} ${item.aria} ${item.title} ${item.href}`;
                if (/tebligat|çıkış|cikis|logout|oturumu kapat/i.test(descriptor)) {
                    const key = JSON.stringify(item);
                    if (!seen.has(key)) {
                        seen.add(key);
                        navCandidates.push(item);
                    }
                }
            }

            const controls = [];
            for (const el of document.querySelectorAll(
                'input,textarea,select,[role="combobox"]'
            )) {
                if (!visible(el) || el.disabled || el.readOnly) continue;
                const labels = Array.from(el.labels || []).map(text).join(' ');
                const labelledBy = (el.getAttribute('aria-labelledby') || '')
                    .split(/\s+/).filter(Boolean)
                    .map(id => document.getElementById(id))
                    .filter(Boolean).map(text).join(' ');
                const parent = el.closest(
                    '.MuiFormControl-root,.MuiTextField-root,.MuiInputBase-root,.MuiAutocomplete-root,label'
                ) || el.parentElement;
                controls.push({
                    tag: el.tagName,
                    type: el.getAttribute('type') || '',
                    role: el.getAttribute('role') || '',
                    id: el.id || '',
                    name: el.getAttribute('name') || '',
                    aria: el.getAttribute('aria-label') || '',
                    placeholder: el.getAttribute('placeholder') || '',
                    label: labels,
                    labelledBy: labelledBy,
                    parentText: parent ? text(parent) : '',
                    // IMPORTANT: input.value is intentionally never read.
                });
            }

            const buttons = [];
            for (const el of document.querySelectorAll('button,[role="button"]')) {
                if (!visible(el)) continue;
                buttons.push({
                    text: text(el),
                    aria: el.getAttribute('aria-label') || '',
                    title: el.getAttribute('title') || '',
                    disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
                    className: typeof el.className === 'string' ? el.className : ''
                });
            }

            const pagination = Array.from(document.querySelectorAll(
                '.MuiTablePagination-displayedRows'
            )).filter(visible).map(text);

            return {
                url_path: location.pathname,
                title: document.title,
                nav_candidates: navCandidates,
                controls: controls,
                buttons: buttons,
                pagination: pagination
            };
        }
        """
    )

def _stdin_command_reader(command_queue):
    """Read one-line JSON commands from parent process without writing them to disk."""
    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                command_queue.put(json.loads(line))
            except json.JSONDecodeError:
                continue
    except (OSError, ValueError):
        return

def run(workdir: Path):
    status_path = workdir / "status.json"
    command_path = workdir / "command.json"
    result_path = workdir / "result.json"
    inspection_path = workdir / "inspection.json"

    write_json_atomic(status_path, {"state": "starting", "message": "Chromium başlatılıyor."})
    playwright = None
    browser = None
    command_queue = queue.Queue()
    reader_thread = threading.Thread(
        target=_stdin_command_reader,
        args=(command_queue,),
        daemon=True,
    )
    reader_thread.start()
    try:
        playwright = sync_playwright().start()
        browser = playwright.chromium.launch(headless=False)
        context = browser.new_context(locale="tr-TR")
        page = context.new_page()
        page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
        write_json_atomic(status_path, {
            "state": "ready",
            "message": "Tarayıcı hazır. Kullanıcı bilgilerini doldurabilir, CAPTCHA/güvenlik doğrulamasını manuel tamamlayabilirsin. Girişten sonra Taramayı Başlat; e-Tebligat sayfası ve kurum filtreleri otomatik uygulanacak.",
            "login_url": LOGIN_URL,
        })
        print("Tarayıcı hazır; komut bekleniyor.", flush=True)

        while True:
            command = read_json(command_path)
            if command:
                try:
                    command_path.unlink(missing_ok=True)
                except OSError:
                    pass
            else:
                try:
                    command = command_queue.get(timeout=0.35)
                except queue.Empty:
                    continue

            action = command.get("action")
            if action == "stop":
                write_json_atomic(status_path, {"state": "stopped", "message": "Chromium oturumu kapatılıyor."})
                break

            if action == "fill_credentials":
                try:
                    try:
                        page.wait_for_selector('input[type="password"]', state="visible", timeout=15000)
                    except Exception:
                        pass
                    fill_login_fields(
                        page,
                        str(command.get("username", "")),
                        str(command.get("password", "")),
                    )
                except Exception as exc:
                    write_json_atomic(status_path, {
                        "state": "fill_error",
                        "message": "Otomatik doldurma yapılamadı: " + str(exc),
                    })
                    continue
                publish_captcha(page, status_path, "Bilgiler dolduruldu. ")
                continue

            if action == "refresh_captcha":
                # ocr_uygula=False: bu komut yalnızca yeni görseli kullanıcıya gösterir.
                publish_captcha(page, status_path, ocr_uygula=False)
                continue

            if action == "auto_solve_captcha":
                otomatik_giris_dene(page, status_path, kalan_deneme=int(command.get("deneme", 2)))
                continue

            if action == "submit_captcha":
                submit_captcha(page, str(command.get("code", "")), status_path)
                continue

            if action == "inspect_ui":
                command_id = command.get("command_id")
                try:
                    inspection = inspect_current_page(page)
                    inspection_payload = {
                        "command_id": command_id,
                        "captured_at": datetime.now().isoformat(timespec="seconds"),
                        **inspection,
                    }
                    write_json_atomic(inspection_path, inspection_payload)
                    write_json_atomic(status_path, {
                        "state": "ui_inspected",
                        "message": "Açık portal ekranının güvenli arayüz bilgileri alındı. Alan değerleri okunmadı.",
                        "command_id": command_id,
                    })
                except Exception as exc:
                    write_json_atomic(status_path, {
                        "state": "inspect_error",
                        "message": "Ekran incelenemedi: " + str(exc),
                        "command_id": command_id,
                    })
                continue

            if action not in ("scan", "scan_all"):
                continue

            command_id = command.get("command_id")
            write_json_atomic(status_path, {
                "state": "scanning",
                "message": "Portal hazırlanıyor ve kurum filtreleri uygulanıyor." if action == "scan_all" else f"{command.get('institution_filter', '')} kayıtları okunuyor.",
                "command_id": command_id,
            })
            try:
                if action == "scan_all":
                    payload = scan_all_available_institutions(page, command, status_path)
                else:
                    payload = scan_current_list(page, command)
                write_json_atomic(result_path, payload)
                skipped_text = ""
                if payload.get("skipped_institutions"):
                    skipped_text = " Kullanılamayan kurum seçenekleri atlandı: " + ", ".join(payload["skipped_institutions"]) + "."
                write_json_atomic(status_path, {
                    "state": "scan_complete",
                    "message": f"{payload['rows_read']} satır okundu, {len(payload['records'])} takip kaydı bulundu." + skipped_text + " Tarayıcı penceresi kapatılıyor.",
                    "command_id": command_id,
                    "complete": payload["complete"],
                    "browser_closed": action == "scan_all",
                    "available_institutions": payload.get("available_institutions", []),
                    "skipped_institutions": payload.get("skipped_institutions", []),
                })
                if action == "scan_all":
                    # End the local browser context after the combined scan.
                    # A portal logout control has not yet been reliably identified.
                    break
            except Exception as exc:
                error_payload = {
                    "command_id": command_id,
                    "error": str(exc),
                    "finished_at": datetime.now().isoformat(timespec="seconds"),
                }
                write_json_atomic(result_path, error_payload)
                write_json_atomic(status_path, {
                    "state": "scan_error",
                    "message": "Tarama hatası: " + str(exc),
                    "command_id": command_id,
                })

    except Exception as exc:
        write_json_atomic(status_path, {"state": "error_exit", "message": str(exc)})
        print(f"Worker error: {exc}", file=sys.stderr, flush=True)
    finally:
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        if playwright is not None:
            try:
                playwright.stop()
            except Exception:
                pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workdir", required=True)
    args = parser.parse_args()
    workdir = Path(args.workdir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    run(workdir)


if __name__ == "__main__":
    main()
