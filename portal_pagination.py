
from playwright.sync_api import sync_playwright

LOGIN_URL = "https://dijital.gib.gov.tr/portal/login"


def inspect_pagination(page):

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

        const selectors = [
            'button',
            '[role="button"]',
            'a'
        ];

        const controls = [];

        for (const selector of selectors) {

            const elements = Array.from(
                document.querySelectorAll(selector)
            ).filter(visible);

            for (const el of elements) {

                controls.push({
                    tag: el.tagName,
                    text: (el.innerText || '').trim(),
                    aria: el.getAttribute('aria-label') || '',
                    title: el.getAttribute('title') || '',
                    className: (
                        typeof el.className === 'string'
                        ? el.className
                        : ''
                    ),
                    disabled: (
                        el.disabled === true ||
                        el.getAttribute('aria-disabled') === 'true'
                    )
                });
            }
        }

        const paginationSelectors = [
            '[class*="pagination" i]',
            '[class*="paginator" i]',
            '[class*="pager" i]',
            '[aria-label*="sayfa" i]',
            '[aria-label*="page" i]'
        ];

        const paginationAreas = [];

        for (const selector of paginationSelectors) {

            const elements = Array.from(
                document.querySelectorAll(selector)
            ).filter(visible);

            for (const el of elements) {

                paginationAreas.push({
                    className: (
                        typeof el.className === 'string'
                        ? el.className
                        : ''
                    ),
                    aria: el.getAttribute('aria-label') || '',
                    text: (el.innerText || '').trim().slice(0, 300)
                });
            }
        }

        const tables = Array.from(
            document.querySelectorAll('table')
        ).filter(visible);

        const tableRows = tables.map(table => {
            return table.querySelectorAll('tbody tr').length;
        });

        const text = document.body.innerText || '';

        const pageInfo = text.match(
            /(?:sayfa|page)\\s*\\d+(?:\\s*(?:\\/|of)\\s*\\d+)?/gi
        );

        return {
            controls: controls,
            paginationAreas: paginationAreas,
            tableRows: tableRows,
            pageInfo: pageInfo || []
        };
    }
    """)


def main():

    print("=" * 55)
    print("E-TEBLIGAT - SAYFALAMA INCELEMESI")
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
                "\nManuel giris yap.\n"
                "E-Tebligat bolumune git.\n"
                "GIB veya VDK filtresini secerek listeyi getir.\n"
                "Liste hazir olunca ENTER'a bas: "
            )

            page.wait_for_timeout(1500)

            result = inspect_pagination(page)

            print("\n" + "=" * 55)
            print("SAYFALAMA BILGILERI")
            print("=" * 55)

            print("\nGORUNEN TABLO SATIR SAYILARI:")

            for index, count in enumerate(result["tableRows"], 1):
                print(f"Tablo {index}: {count} satir")

            print("\nSAYFA BILGISI:")

            for info in result["pageInfo"]:
                print("-", info)

            if not result["pageInfo"]:
                print("Acik sayfa numarasi metni bulunamadi.")

            print("\nSAYFALAMA ALANLARI:")

            for area in result["paginationAreas"]:
                print("- Class:", area["className"])
                print("  Aria:", area["aria"])
                print("  Metin:", area["text"])

            print("\nGORUNEN BUTON VE LINKLER:")

            for item in result["controls"]:

                description = (
                    item["text"]
                    + " "
                    + item["aria"]
                    + " "
                    + item["title"]
                    + " "
                    + item["className"]
                ).lower()

                keywords = [
                    "sayfa",
                    "page",
                    "next",
                    "prev",
                    "sonraki",
                    "önceki",
                    "ileri",
                    "geri",
                    "pagination",
                    "paginator"
                ]

                if any(word in description for word in keywords):
                    print(
                        f"Etiket: {item['tag']} | "
                        f"Metin: {item['text']} | "
                        f"Aria: {item['aria']} | "
                        f"Başlık: {item['title']} | "
                        f"Devre dışı: {item['disabled']} | "
                        f"Class: {item['className']}"
                    )

            print("\nINCELEME TAMAMLANDI.")
            print("Bu test herhangi bir butona basmaz.")

            input("\nTarayiciyi kapatmak icin ENTER'a bas: ")

        finally:
            browser.close()


if __name__ == "__main__":
    main()
