
import re
import unicodedata
from datetime import datetime
from collections import Counter

from playwright.sync_api import sync_playwright


PORTAL_URL = "https://dijital.gib.gov.tr/portal/login"


def normalize(value):
    """Türkçe karakterleri karşılaştırılabilir hale getirir."""
    value = str(value).upper()
    value = value.replace("İ", "I").replace("ı", "I")

    value = unicodedata.normalize("NFKD", value)
    value = "".join(
        c for c in value
        if not unicodedata.combining(c)
    )

    return " ".join(value.split())


def parse_date(value):
    """Gönderme tarihinden gün/ay/yıl bilgisini alır."""
    value = str(value).strip()

    match = re.search(
        r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})",
        value
    )

    if not match:
        return None

    day, month, year = map(int, match.groups())

    try:
        return datetime(year, month, day).date()
    except ValueError:
        return None


def read_visible_tables(page):
    """Ekranda görünen tabloların satırlarını okur."""

    return page.evaluate("""
    () => {
        function visible(element) {
            const style = window.getComputedStyle(element);
            const rect = element.getBoundingClientRect();

            return (
                style.display !== 'none' &&
                style.visibility !== 'hidden' &&
                rect.width > 0 &&
                rect.height > 0
            );
        }

        const tables = Array.from(
            document.querySelectorAll('table')
        )
        .filter(visible)
        .map(table => {
            return Array.from(table.querySelectorAll('tr'))
                .filter(visible)
                .map(row => {
                    return Array.from(
                        row.querySelectorAll('th, td')
                    ).map(cell => (
                        cell.innerText ||
                        cell.textContent ||
                        ''
                    ).trim());
                });
        });

        if (tables.some(table => table.length > 0)) {
            return tables;
        }

        // Alternatif: role=row kullanan tablolar
        const rows = Array.from(
            document.querySelectorAll('[role="row"]')
        )
        .filter(visible)
        .map(row => {
            return Array.from(
                row.querySelectorAll(
                    '[role="columnheader"], [role="gridcell"], [role="cell"]'
                )
            ).map(cell => (
                cell.innerText ||
                cell.textContent ||
                ''
            ).trim());
        });

        return rows.length > 0 ? [rows] : [];
    }
    """)


def find_column(headers, keyword):
    for index, header in enumerate(headers):
        if keyword in normalize(header):
            return index

    return None


def classify_institution(value):
    value = normalize(value)

    if "GELIR IDARESI" in value or "GIB" in value:
        return "GİB"

    if "VERGI DENETIM KURULU" in value or "VDK" in value:
        return "VDK"

    return None


def classify_document(value):
    value = normalize(value)

    # Ödeme emirleri hiçbir durumda takip edilmeyecek.
    if "ODEME EMRI" in value:
        return None

    if "KEYS" in value:
        return "KEYS-YAZI"

    if "IHBAR" in value:
        return "İHBARNAME"

    return None


def read_date_input(message):
    value = input(message).strip()

    if not value:
        return None

    result = parse_date(value)

    if result is None:
        raise ValueError(
            "Tarih formati hatali. GG.AA.YYYY kullan."
        )

    return result


def main():

    print("=" * 55)
    print("E-TEBLIGAT TAKIP - OKUMA TESTI")
    print("=" * 55)

    print("\nBu test sadece gorunen listeyi okuyacak.")
    print("Herhangi bir tebligat acilmayacak veya degistirilmeyecek.")

    with sync_playwright() as p:

        browser = p.chromium.launch(headless=False)

        try:

            context = browser.new_context(locale="tr-TR")
            page = context.new_page()

            print("\nDijital Vergi Dairesi aciliyor...")

            page.goto(
                PORTAL_URL,
                wait_until="domcontentloaded",
                timeout=60000
            )

            input(
                "\nManuel giris yap, e-Tebligat bolumune git. "
                "Kurum filtresinden GIB veya VDK sec. "
                "Belge turunde KEYS-YAZI ve ihbarnameleri "
                "kapsayacak sekilde filtrele. "
                "Listeyi FİLTRELE ile getirince ENTER'a bas: "
            )

            print("\nGorunen tablolar okunuyor...")

            tables = read_visible_tables(page)

            if not tables:
                print(
                    "\nTablo bulunamadi. "
                    "Portal tablosunun HTML yapisini incelememiz gerekiyor."
                )
                return

            selected_table = None
            header_row = None

            for table in tables:

                for row_index, row in enumerate(table[:5]):

                    combined = normalize(" ".join(row))

                    if (
                        "GONDEREN" in combined
                        and "BELGE" in combined
                    ):
                        selected_table = table
                        header_row = row_index
                        break

                if selected_table is not None:
                    break

            if selected_table is None:

                print("\nTablo bulundu fakat sutunlar taninamadi.")

                print("\nGorulen basliklar:")

                for table in tables[:3]:
                    for row in table[:3]:
                        print(" | ".join(row))

                return

            headers = selected_table[header_row]

            print("\nTESPIT EDILEN SUTUNLAR:")

            for index, header in enumerate(headers):
                print(f"{index}: {header}")

            institution_index = find_column(
                headers, "GONDEREN KURUM"
            )

            if institution_index is None:
                institution_index = find_column(
                    headers, "GONDEREN"
                )

            document_index = find_column(
                headers, "BELGE TURU"
            )

            if document_index is None:
                document_index = find_column(
                    headers, "TEBLIG EDILEN BELGE"
                )

            send_date_index = find_column(
                headers, "GONDERME TARIHI"
            )

            service_date_index = find_column(
                headers, "TEBLIG TARIHI"
            )

            if (
                institution_index is None
                or document_index is None
                or send_date_index is None
            ):
                print("\nGerekli sutunlar taninamadi.")
                print("Bulunan sutunlari gelistirmemiz gerekiyor.")
                return

            print("\nGONDERME TARIHI FILTRESI")

            print(
                "Tarihleri GG.AA.YYYY formatinda gir. "
                "Tum kayitlar icin bos birakabilirsin."
            )

            start_date = read_date_input(
                "Baslangic tarihi: "
            )

            end_date = read_date_input(
                "Bitis tarihi: "
            )

            if (
                start_date is not None
                and end_date is not None
                and start_date > end_date
            ):
                print("Baslangic tarihi bitis tarihinden buyuk olamaz.")
                return

            counters = Counter()

            total_rows = 0
            selected_rows = 0
            date_errors = 0

            data_rows = selected_table[header_row + 1:]

            for row in data_rows:

                if len(row) <= max(
                    institution_index,
                    document_index,
                    send_date_index
                ):
                    continue

                total_rows += 1

                institution = classify_institution(
                    row[institution_index]
                )

                document = classify_document(
                    row[document_index]
                )

                if institution not in ("GİB", "VDK"):
                    continue

                if document not in ("KEYS-YAZI", "İHBARNAME"):
                    continue

                sent_date = parse_date(
                    row[send_date_index]
                )

                if sent_date is None:
                    date_errors += 1
                    continue

                if start_date and sent_date < start_date:
                    continue

                if end_date and sent_date > end_date:
                    continue

                selected_rows += 1

                counters[(institution, document)] += 1

            print("\n" + "=" * 55)
            print("TARAMA SONUCU")
            print("=" * 55)

            print(f"Okunan tablo satiri: {total_rows}")
            print(f"Kriterlere uyan kayit: {selected_rows}")
            print(f"Tarihi okunamayan kayit: {date_errors}")

            print("\nKURUM VE BELGE DAGILIMI:")

            for institution in ("GİB", "VDK"):

                print(f"\n{institution}")

                for document in ("KEYS-YAZI", "İHBARNAME"):

                    count = counters[(institution, document)]

                    print(f"  {document}: {count}")

            print("\nTEST TAMAMLANDI.")
            print(
                "Bu test sadece o anda gorunen tablo satirlarini okur. "
                "Sayfalama ve tum kayitlarin taranmasi henuz eklenmedi."
            )

            input("\nTarayiciyi kapatmak icin ENTER'a bas: ")

        finally:
            browser.close()


if __name__ == "__main__":
    main()
