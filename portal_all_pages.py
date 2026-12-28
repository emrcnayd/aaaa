
from playwright.sync_api import sync_playwright
from datetime import datetime
from collections import Counter
import unicodedata
import re

LOGIN_URL = "https://dijital.gib.gov.tr/portal/login"
MAX_PAGES = 500


# ==================================================
# METIN NORMALLESTIRME
# ==================================================

def normalize(value):
    value = str(value).strip().upper()

    replacements = {
        "İ": "I", "ı": "I",
        "Ş": "S", "ş": "S",
        "Ğ": "G", "ğ": "G",
        "Ü": "U", "ü": "U",
        "Ö": "O", "ö": "O",
        "Ç": "C", "ç": "C"
    }

    for old, new in replacements.items():
        value = value.replace(old, new)

    value = unicodedata.normalize("NFKD", value)

    return "".join(
        c for c in value
        if not unicodedata.combining(c)
    ).strip()


# ==================================================
# PORTAL TABLOSUNU OKU
# ==================================================

def read_page(page):

    return page.evaluate("""
    () => {
        function visible(el) {
            const style = getComputedStyle(el);
            const rect = el.getBoundingClientRect();

            return style.display !== 'none' &&
                   style.visibility !== 'hidden' &&
                   rect.width > 0 &&
                   rect.height > 0;
        }

        function text(el) {
            return (el.innerText || el.textContent || '').trim();
        }

        let selected = null;

        const tables = Array.from(
            document.querySelectorAll('table')
        ).filter(visible);

        for (const table of tables) {

            const headerRow = table.querySelector('thead tr:last-child');

            if (!headerRow) continue;

            const headers = Array.from(
                headerRow.children
            )
            .filter(cell =>
                cell.tagName === 'TH' || cell.tagName === 'TD'
            )
            .map(text);

            const combined = headers.join(' ').toUpperCase();

            if (
                combined.includes('GÖNDEREN KURUM') &&
                combined.includes('BELGE TÜRÜ')
            ) {

                const rows = Array.from(
                    table.querySelectorAll('tbody tr')
                )
                .filter(visible)
                .map(row => {
                    return Array.from(row.children)
                        .filter(cell =>
                            cell.tagName === 'TD' ||
                            cell.tagName === 'TH'
                        )
                        .map(text);
                })
                .filter(row => row.length > 0);

                selected = {
                    headers: headers,
                    rows: rows
                };

                break;
            }
        }

        // Alternatif ARIA tablo desteği
        if (!selected) {

            const root = document.querySelector(
                '[role="grid"], [role="table"]'
            );

            if (root && visible(root)) {

                const headers = Array.from(
                    root.querySelectorAll('[role="columnheader"]')
                )
                .filter(visible)
                .map(text);

                const rows = Array.from(
                    root.querySelectorAll('[role="row"]')
                )
                .filter(visible)
                .map(row => {
                    return Array.from(
                        row.querySelectorAll(
                            '[role="gridcell"], [role="cell"]'
                        )
                    )
                    .filter(visible)
                    .map(text);
                })
                .filter(row => row.length > 0);

                const combined = headers.join(' ').toUpperCase();

                if (
                    combined.includes('GÖNDEREN KURUM') &&
                    combined.includes('BELGE TÜRÜ')
                ) {
                    selected = {
                        headers: headers,
                        rows: rows
                    };
                }
            }
        }

        const pagination = Array.from(
            document.querySelectorAll(
                '.MuiTablePagination-displayedRows'
            )
        ).find(visible);

        const nextButton = document.querySelector(
            'button[aria-label="Go to next page"]'
        );

        return {
            table: selected,
            pageLabel: pagination ? text(pagination) : '',
            nextExists: !!nextButton,
            nextDisabled: nextButton
                ? (
                    nextButton.disabled ||
                    nextButton.getAttribute('aria-disabled') === 'true'
                )
                : true
        };
    }
    """)


# ==================================================
# SUTUNLARI BASLIKLARDAN BUL
# ==================================================

def find_column(headers, keyword):

    target = normalize(keyword)

    for index, header in enumerate(headers):

        if normalize(header) == target:
            return index

    for index, header in enumerate(headers):

        if target in normalize(header):
            return index

    return None


def get_cell(row, index):

    if index is None or index >= len(row):
        return ""

    return str(row[index]).strip()


# ==================================================
# KURUM SINIFLANDIRMA
# ==================================================

def classify_institution(value):

    value = normalize(value)

    if "GELIR IDARESI BASKANLIGI" in value:
        return "GİB"

    if (
        "VERGI DENETIM KURULU" in value
        or value == "VDK"
    ):
        return "VDK"

    return None


# ==================================================
# BELGE SINIFLANDIRMA
# ==================================================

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


# ==================================================
# TARIH OKUMA
# ==================================================

def parse_date(value):

    value = str(value).strip()

    formats = [
        "%d/%m/%Y %H:%M:%S",
        "%d/%m/%Y %H:%M",
        "%d/%m/%Y",
        "%d.%m.%Y %H:%M:%S",
        "%d.%m.%Y %H:%M",
        "%d.%m.%Y"
    ]

    for fmt in formats:

        try:
            return datetime.strptime(value, fmt)

        except ValueError:
            continue

    return None


def ask_date(message):

    value = input(message).strip()

    if not value:
        return None

    try:
        return datetime.strptime(
            value,
            "%d.%m.%Y"
        ).date()

    except ValueError:
        raise ValueError(
            "Tarihi GG.AA.YYYY formatinda gir."
        )


# ==================================================
# SAYFALAMA
# ==================================================

def parse_pagination(label):

    match = re.search(
        r"(\d+)\s*[–-]\s*(\d+)\s*/\s*(\d+)",
        str(label)
    )

    if not match:
        return None

    return tuple(map(int, match.groups()))


def collect_all_pages(page):

    all_rows = []
    headers_reference = None
    page_number = 1
    total_records = None
    complete = True
    seen_labels = set()

    while page_number <= MAX_PAGES:

        snapshot = read_page(page)

        if not snapshot["table"]:

            print("\nHATA: Tablo okunamadi.")
            complete = False
            break

        headers = snapshot["table"]["headers"]
        rows = snapshot["table"]["rows"]
        label = snapshot["pageLabel"]

        if headers_reference is None:
            headers_reference = headers

        elif headers != headers_reference:
            print("\nUYARI: Sayfalar arasinda sutun basliklari degisti.")
            complete = False
            break

        pagination = parse_pagination(label)

        if pagination:

            first, last, total_records = pagination

            print(
                f"Sayfa {page_number}: {label} "
                f"| {len(rows)} satir"
            )

            if label in seen_labels:
                print("Tekrarlanan sayfa tespit edildi.")
                complete = False
                break

            seen_labels.add(label)

        else:

            print(
                f"Sayfa {page_number}: "
                f"Sayfa bilgisi okunamadi."
            )

            complete = False

        all_rows.extend(rows)

        if snapshot["nextDisabled"]:
            break

        if not snapshot["nextExists"]:
            print("Sonraki sayfa butonu bulunamadi.")
            complete = False
            break

        previous_label = label

        page.locator(
            'button[aria-label="Go to next page"]'
        ).click()

        try:

            page.wait_for_function(
                """previous => {
                    const el = document.querySelector(
                        '.MuiTablePagination-displayedRows'
                    );

                    return el &&
                           el.innerText.trim() !== previous;
                }""",
                arg=previous_label,
                timeout=15000
            )

        except Exception:

            print("Yeni sayfa yuklenemedi.")
            complete = False
            break

        page.wait_for_timeout(500)
        page_number += 1

    else:

        print("Maksimum sayfa sinirina ulasildi.")
        complete = False

    return (
        headers_reference,
        all_rows,
        total_records,
        complete,
        page_number
    )


# ==================================================
# ANA PROGRAM
# ==================================================

def main():

    print("=" * 60)
    print("E-TEBLIGAT TAKIP - TAM SAYFA OKUMA")
    print("=" * 60)

    with sync_playwright() as p:

        browser = p.chromium.launch(headless=False)

        try:

            context = browser.new_context(locale="tr-TR")
            page = context.new_page()

            print("\nDijital Vergi Dairesi aciliyor...")

            page.goto(
                LOGIN_URL,
                wait_until="domcontentloaded",
                timeout=60000
            )

            input(
                "\nManuel giris yap.\n"
                "E-Tebligat bolumune git.\n"
                "GIB veya VDK kurum filtresini sec.\n"
                "Belge turunu ve okunma durumunu tumu olarak birak.\n"
                "Filtrele butonuna bas.\n"
                "Liste hazir olunca ENTER'a bas: "
            )

            page.wait_for_timeout(1200)

            print("\nButun sayfalar okunuyor...")
            print("-" * 60)

            (
                headers,
                all_rows,
                total_records,
                complete,
                page_count
            ) = collect_all_pages(page)

            if not headers or not all_rows:
                print("\nOkunacak kayit bulunamadi.")
                return

            # ------------------------------------------
            # DINAMIK SUTUN ESLESTIRME
            # ------------------------------------------

            institution_idx = find_column(
                headers, "Gönderen Kurum"
            )

            unit_idx = find_column(
                headers, "Alt Birim"
            )

            document_idx = find_column(
                headers, "Belge Türü"
            )

            send_date_idx = find_column(
                headers, "Gönderme Tarihi"
            )

            delivery_date_idx = find_column(
                headers, "Tebliğ Tarihi"
            )

            print("\nTESPIT EDILEN SUTUN ESLESTIRMELERI")
            print("-" * 60)

            for name, index in [
                ("Gönderen Kurum", institution_idx),
                ("Alt Birim", unit_idx),
                ("Belge Türü", document_idx),
                ("Gönderme Tarihi", send_date_idx),
                ("Tebliğ Tarihi", delivery_date_idx)
            ]:

                if index is None:
                    print(f"{name}: BULUNAMADI")
                else:
                    print(f"{name}: Sütun {index}")

            # Gerekli alan kontrolü
            if any(index is None for index in [
                institution_idx,
                document_idx,
                send_date_idx
            ]):

                print("\nGerekli sutunlar bulunamadi.")
                print("Tarama durduruldu.")
                return

            print("\nGONDERME TARIHI FILTRESI")
            print("Butun tarihleri incelemek icin bos birak.")

            start_date = ask_date(
                "Baslangic tarihi (GG.AA.YYYY): "
            )

            end_date = ask_date(
                "Bitis tarihi (GG.AA.YYYY): "
            )

            if (
                start_date is not None
                and end_date is not None
                and start_date > end_date
            ):

                print("\nBaslangic tarihi bitis tarihinden buyuk olamaz.")
                return

            # ------------------------------------------
            # SATIRLARI FILTRELE
            # ------------------------------------------

            results = []
            unknown_documents = Counter()

            excluded_institution = 0
            excluded_document = 0
            date_errors = 0
            row_alignment_errors = 0

            for row in all_rows:

                # Başlık kayması veya eksik hücre kontrolü.
                required_max = max(
                    institution_idx,
                    document_idx,
                    send_date_idx
                )

                if len(row) <= required_max:

                    row_alignment_errors += 1
                    continue

                institution_raw = get_cell(
                    row, institution_idx
                )

                document_raw = get_cell(
                    row, document_idx
                )

                institution = classify_institution(
                    institution_raw
                )

                if institution is None:

                    excluded_institution += 1
                    continue

                document = classify_document(
                    document_raw,
                    institution
                )

                if document is None:

                    excluded_document += 1

                    normalized = normalize(document_raw)

                    if (
                        "ODEME EMRI" not in normalized
                        and "ODEME EMIR" not in normalized
                    ):

                        unknown_documents[document_raw] += 1

                    continue

                send_datetime = parse_date(
                    get_cell(row, send_date_idx)
                )

                if send_datetime is None:

                    date_errors += 1
                    continue

                sent_date = send_datetime.date()

                if start_date and sent_date < start_date:
                    continue

                if end_date and sent_date > end_date:
                    continue

                results.append({
                    "kurum": institution,
                    "alt_birim": get_cell(row, unit_idx),
                    "belge_turu": document,
                    "gonderme_tarihi": send_datetime.strftime(
                        "%d.%m.%Y %H:%M:%S"
                    ),
                    "teblig_tarihi": get_cell(
                        row, delivery_date_idx
                    )
                })

            # ------------------------------------------
            # SONUCLAR
            # ------------------------------------------

            print("\n" + "=" * 60)
            print("TAKIP KRITERLERINE UYAN TEBLIGATLAR")
            print("=" * 60)

            for index, record in enumerate(results, 1):

                print(f"\nKAYIT {index}")
                print("-" * 35)
                print("Kurum:", record["kurum"])
                print("Alt Birim:", record["alt_birim"])
                print("Belge Türü:", record["belge_turu"])
                print("Gönderme Tarihi:", record["gonderme_tarihi"])
                print("Tebliğ Tarihi:", record["teblig_tarihi"])

            # ------------------------------------------
            # OZET VE KONTROL
            # ------------------------------------------

            print("\n" + "=" * 60)
            print("TARAMA OZETI")
            print("=" * 60)

            print("Okunan sayfa:", page_count)
            print("Toplanan satir:", len(all_rows))
            print("Portal toplam kayit:", total_records)
            print("Kriterlere uyan:", len(results))
            print("Kurum nedeniyle haric:", excluded_institution)
            print("Belge turu nedeniyle haric:", excluded_document)
            print("Tarihi okunamayan:", date_errors)
            print("Sutun uyumsuzlugu:", row_alignment_errors)

            print("\nKURUM DAGILIMI:")

            for institution in ["GİB", "VDK"]:

                count = sum(
                    1 for r in results
                    if r["kurum"] == institution
                )

                print(f"{institution}: {count}")

            print("\nBELGE DAGILIMI:")

            for document in [
                "KEYS-YAZI",
                "İHBARNAME",
                "VDK BELGESİ - TÜRÜ BELİRTİLMEMİŞ"
            ]:

                count = sum(
                    1 for r in results
                    if r["belge_turu"] == document
                )

                print(f"{document}: {count}")

            if unknown_documents:

                print("\nTANINMAYAN BELGE TURleri:")

                for name, count in unknown_documents.items():
                    print(f"{name}: {count}")

            # Portal toplamı ile okunan sayıyı karşılaştır.
            if (
                total_records is not None
                and len(all_rows) == total_records
                and complete
                and row_alignment_errors == 0
            ):

                print("\nTAMLIK KONTROLU: BASARILI")
                print("Butun portal kayitlari okundu.")

            else:

                print("\nTAMLIK KONTROLU: DOGRULANAMADI")
                print("Sonuc eksik olabilir; kontrol edilmelidir.")

            print(
                "\nNot: Tebligatlar acilmadi, indirilmedi "
                "ve arsivlenmedi."
            )

            input(
                "\nTarayiciyi kapatmak icin ENTER'a bas: "
            )

        finally:
            browser.close()


if __name__ == "__main__":
    main()
