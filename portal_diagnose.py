
from playwright.sync_api import sync_playwright
import unicodedata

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
                )
                .filter(visible)
                .map(getText);

                const rows = Array.from(
                    root.querySelectorAll(config.rows)
                )
                .filter(visible)
                .map(row => {
                    return Array.from(
                        row.querySelectorAll(config.cells)
                    )
                    .filter(visible)
                    .map(getText);
                })
                .filter(row => row.length > 0);

                if (headers.length > 0) {
                    results.push({
                        name: config.name,
                        headers: headers,
                        rows: rows
                    });
                }
            }
        }

        // Genel ARIA fallback
        if (results.length === 0) {

            const headers = Array.from(
                document.querySelectorAll('[role="columnheader"]')
            )
            .filter(visible)
            .map(getText);

            const rows = Array.from(
                document.querySelectorAll('[role="row"]')
            )
            .filter(visible)
            .map(row => {
                return Array.from(
                    row.querySelectorAll(
                        '[role="gridcell"], [role="cell"]'
                    )
                )
                .filter(visible)
                .map(getText);
            })
            .filter(row => row.length > 0);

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


def main():

    print("=" * 55)
    print("E-TEBLIGAT - GELISMIS TABLO TESPITI")
    print("=" * 55)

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
                "\nManuel giris yap ve E-Tebligat listesini ac. "
                "Liste tamamen yuklendiginde ENTER'a bas: "
            )

            page.wait_for_timeout(2000)

            print("\nTablo bilesenleri araniyor...")

            tables = extract_tables(page)

            if not tables:

                print("\nTablo bileşeni tespit edilemedi.")
                print("Sayfa basligi:", page.title())

                print("\nEkranda bulunan ARIA elementleri:")

                for role in ["grid", "table", "row", "columnheader"]:
                    count = page.locator(
                        f'[role="{role}"]:visible'
                    ).count()

                    print(f"{role}: {count}")

                print("\nSayfa yapisini ayrica incelememiz gerekecek.")
                return

            selected = None

            for table in tables:

                headers = table["headers"]
                normalized = [normalize(h) for h in headers]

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

                print("\nBulunan tablo bilesenleri:")

                for table in tables:
                    print("\nBilesen:", table["name"])
                    print("Basliklar:", table["headers"])

                print("\nBekledigimiz tablo henuz bulunamadi.")
                return

            headers = selected["headers"]
            rows = selected["rows"]

            print("\nTABLO TESPIT EDILDI!")
            print("Bilesen:", selected["name"])

            print("\nSUTUNLAR:")

            for index, header in enumerate(headers):
                print(f"{index}: {header}")

            institution_idx = find_column(
                headers, "GONDEREN KURUM"
            )

            unit_idx = find_column(
                headers, "ALT BIRIM"
            )

            document_idx = find_column(
                headers, "BELGE TURU"
            )

            send_date_idx = find_column(
                headers, "GONDERME TARIHI"
            )

            delivery_date_idx = find_column(
                headers, "TEBLIG TARIHI"
            )

            if None in [
                institution_idx,
                document_idx,
                send_date_idx
            ]:

                print("\nGerekli sutunlardan biri bulunamadi.")
                return

            print("\nGORUNEN KAYITLAR:")
            print("-" * 55)

            count = 0

            for row in rows:

                needed = [
                    institution_idx,
                    document_idx,
                    send_date_idx
                ]

                if len(row) <= max(needed):
                    continue

                institution = row[institution_idx]
                document = row[document_idx]
                send_date = row[send_date_idx]

                if not any([institution, document, send_date]):
                    continue

                unit = (
                    row[unit_idx]
                    if unit_idx is not None and len(row) > unit_idx
                    else ""
                )

                delivery_date = (
                    row[delivery_date_idx]
                    if delivery_date_idx is not None
                    and len(row) > delivery_date_idx
                    else ""
                )

                count += 1

                print(f"\nKAYIT {count}")
                print("Kurum:", institution)
                print("Alt birim:", unit)
                print("Belge türü:", document)
                print("Gönderme tarihi:", send_date)
                print("Tebliğ tarihi:", delivery_date)

            print("\n" + "=" * 55)
            print("OKUNAN KAYIT SAYISI:", count)
            print("INCELEME TAMAMLANDI.")
            print("=" * 55)

            print(
                "\nNot: Yalnizca ekranda yuklenmis satirlar okundu."
            )

            input("\nTarayiciyi kapatmak icin ENTER'a bas: ")

        finally:
            browser.close()


if __name__ == "__main__":
    main()
