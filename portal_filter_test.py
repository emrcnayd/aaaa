
from playwright.sync_api import sync_playwright
from datetime import datetime
import unicodedata
from collections import Counter

LOGIN_URL = "https://dijital.gib.gov.tr/portal/login"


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


def extract_tables(page):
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

        function getText(el) {
            return (el.innerText || el.textContent || '').trim();
        }

        const configs = [
            {
                name: 'HTML_TABLE',
                roots: 'table',
                headers: 'th',
                rows: 'tr',
                cells: 'th, td'
            },
            {
                name: 'ARIA_GRID',
                roots: '[role="grid"], [role="table"]',
                headers: '[role="columnheader"]',
                rows: '[role="row"]',
                cells: '[role="columnheader"], [role="gridcell"], [role="cell"]'
            },
            {
                name: 'MATERIAL_GRID',
                roots: '.MuiDataGrid-root',
                headers: '.MuiDataGrid-columnHeader',
                rows: '.MuiDataGrid-row',
                cells: '.MuiDataGrid-cell'
            },
            {
                name: 'AG_GRID',
                roots: '.ag-root',
                headers: '.ag-header-cell',
                rows: '.ag-row',
                cells: '.ag-cell'
            }
        ];

        const results = [];

        for (const config of configs) {
            const roots = Array.from(
                document.querySelectorAll(config.roots)
            ).filter(visible);

            for (const root of roots) {
                const headers = Array.from(
                    root.querySelectorAll(config.headers)
                ).filter(visible).map(getText);

                const rows = Array.from(
                    root.querySelectorAll(config.rows)
                ).filter(visible).map(row => {
                    return Array.from(
                        row.querySelectorAll(config.cells)
                    ).filter(visible).map(getText);
                }).filter(row => row.length > 0);

                if (headers.length > 0) {
                    results.push({
                        name: config.name,
                        headers: headers,
                        rows: rows
                    });
                }
            }
        }

        if (results.length === 0) {
            const headers = Array.from(
                document.querySelectorAll('[role="columnheader"]')
            ).filter(visible).map(getText);

            const rows = Array.from(
                document.querySelectorAll('[role="row"]')
            ).filter(visible).map(row => {
                return Array.from(
                    row.querySelectorAll(
                        '[role="gridcell"], [role="cell"]'
                    )
                ).filter(visible).map(getText);
            }).filter(row => row.length > 0);

            if (headers.length > 0) {
                results.push({
                    name: 'GENERAL_ARIA',
                    headers: headers,
                    rows: rows
                });
            }
        }

        return results;
    }
    """)


def find_column(headers, keyword):
    for index, header in enumerate(headers):
        if keyword in normalize(header):
            return index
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

    # Ödeme emirleri tüm kurumlardan gelse de hariç.
    if "ODEME EMRI" in value or "ODEME EMIR" in value:
        return None

    if "KEYS" in value:
        return "KEYS-YAZI"

    if "IHBAR" in value:
        return "İHBARNAME"

    # VDK'nın portalda kullandığı genel belge adı.
    if institution == "VDK" and "VDK BELGESI" in value:
        return "VDK BELGESİ - TÜRÜ BELİRTİLMEMİŞ"

    return None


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
        return datetime.strptime(value, "%d.%m.%Y").date()
    except ValueError:
        raise ValueError("Tarih GG.AA.YYYY formatında olmalı.")


def get_cell(row, index):
    if index is None or index >= len(row):
        return ""

    return str(row[index]).strip()


def main():
    print("=" * 60)
    print("E-TEBLIGAT TAKIP - GIB / VDK FILTRE TESTI")
    print("=" * 60)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)

        try:
            context = browser.new_context(locale="tr-TR")
            page = context.new_page()

            print("\nDijital Vergi Dairesi açılıyor...")

            page.goto(
                LOGIN_URL,
                wait_until="domcontentloaded",
                timeout=60000
            )

            input(
                "\nManuel giriş yap ve e-Tebligat listesini aç.\n"
                "GIB veya VDK kurum filtresini seç.\n"
                "Okunma durumunu TÜMÜ olarak bırak.\n"
                "Listeyi filtrele ve PowerShell'e dönüp ENTER'a bas: "
            )

            page.wait_for_timeout(1500)

            tables = extract_tables(page)

            if not tables:
                print("\nTablo bulunamadı.")
                return

            selected = None

            for table in tables:
                normalized = [
                    normalize(h) for h in table["headers"]
                ]

                has_sender = any(
                    "GONDEREN KURUM" in h for h in normalized
                )

                has_document = any(
                    "BELGE TURU" in h for h in normalized
                )

                if has_sender and has_document:
                    selected = table
                    break

            if selected is None:
                print("\nE-Tebligat tablosu tanınamadı.")
                return

            headers = selected["headers"]
            rows = selected["rows"]

            institution_idx = find_column(headers, "GONDEREN KURUM")
            unit_idx = find_column(headers, "ALT BIRIM")
            document_idx = find_column(headers, "BELGE TURU")
            send_date_idx = find_column(headers, "GONDERME TARIHI")
            delivery_date_idx = find_column(headers, "TEBLIG TARIHI")

            if any(index is None for index in [
                institution_idx, document_idx, send_date_idx
            ]):
                print("\nGerekli sütunlar bulunamadı.")
                return

            print("\nGÖNDERME TARİHİ FİLTRESİ")
            print("Bütün tarihleri taramak için boş bırak.")

            start_date = ask_date(
                "\nBaşlangıç tarihi (GG.AA.YYYY): "
            )

            end_date = ask_date(
                "Bitiş tarihi (GG.AA.YYYY): "
            )

            if start_date and end_date and start_date > end_date:
                print("\nBaşlangıç tarihi bitiş tarihinden büyük olamaz.")
                return

            results = []
            unknown_documents = Counter()

            total = 0
            excluded_institution = 0
            excluded_document = 0
            date_errors = 0

            for row in rows:
                institution_raw = get_cell(row, institution_idx)
                document_raw = get_cell(row, document_idx)

                # Başlık satırını atla.
                if (
                    normalize(institution_raw) == "GONDEREN KURUM"
                    or normalize(document_raw) == "BELGE TURU"
                ):
                    continue

                if not institution_raw and not document_raw:
                    continue

                if institution_raw:
                    total += 1

                institution = classify_institution(institution_raw)

                if institution is None:
                    excluded_institution += 1
                    continue

                document = classify_document(
                    document_raw,
                    institution
                )

                if document is None:
                    excluded_document += 1

                    normalized_document = normalize(document_raw)

                    if (
                        "ODEME EMRI" not in normalized_document
                        and "ODEME EMIR" not in normalized_document
                    ):
                        unknown_documents[document_raw] += 1

                    continue

                sent_datetime = parse_date(
                    get_cell(row, send_date_idx)
                )

                if sent_datetime is None:
                    date_errors += 1
                    continue

                sent_date = sent_datetime.date()

                if start_date and sent_date < start_date:
                    continue

                if end_date and sent_date > end_date:
                    continue

                results.append({
                    "kurum": institution,
                    "alt_birim": get_cell(row, unit_idx),
                    "belge_turu": document,
                    "gonderme_tarihi": sent_datetime.strftime(
                        "%d.%m.%Y %H:%M:%S"
                    ),
                    "teblig_tarihi": get_cell(
                        row, delivery_date_idx
                    )
                })

            print("\n" + "=" * 60)
            print("FİLTRELENMİŞ TEBLİGAT SONUÇLARI")
            print("=" * 60)

            if not results:
                print("\nUygun kayıt bulunamadı.")

            for index, record in enumerate(results, start=1):
                print(f"\nKAYIT {index}")
                print("-" * 40)
                print("Kurum:", record["kurum"])
                print("Alt Birim:", record["alt_birim"])
                print("Belge Türü:", record["belge_turu"])
                print("Gönderme Tarihi:", record["gonderme_tarihi"])
                print("Tebliğ Tarihi:", record["teblig_tarihi"])

            print("\n" + "=" * 60)
            print("TARAMA ÖZETİ")
            print("=" * 60)

            print("Okunan gerçek satır:", total)
            print("Takip kapsamındaki kayıt:", len(results))
            print("Kurum nedeniyle hariç:", excluded_institution)
            print("Belge türü nedeniyle hariç:", excluded_document)
            print("Tarihi okunamayan:", date_errors)

            print("\nKURUM DAĞILIMI:")

            for institution in ["GİB", "VDK"]:
                count = sum(
                    1 for r in results
                    if r["kurum"] == institution
                )
                print(f"{institution}: {count}")

            print("\nBELGE DAĞILIMI:")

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

            print("\nTANINMAYAN BELGE TÜRLERİ:")

            if unknown_documents:
                for name, count in unknown_documents.items():
                    print(f"{name}: {count}")
            else:
                print("Tanımlanmamış belge türü bulunmadı.")

            print("\nTEST TAMAMLANDI.")
            print("Yalnızca ekranda yüklenen kayıtlar incelendi.")

            input("\nTarayıcıyı kapatmak için ENTER'a bas: ")

        finally:
            browser.close()


if __name__ == "__main__":
    main()
