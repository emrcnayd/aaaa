"""Toplu kontrol, analiz/rapor sayfaları ve görünüm. app.py içinden çağrılır."""
import base64
import html
import io
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

KURUMLAR = "GİB + VDK"


TEMA = """# E-Tebligat teması
[theme]
base="dark"
primaryColor="#7C5CF6"
backgroundColor="#262D3F"
secondaryBackgroundColor="#0E1726"
textColor="#EEF1FA"
borderColor="#24334C"
showWidgetBorder=true
baseRadius="14px"
buttonRadius="full"
chartCategoricalColors=["#8B5CF6","#FF8A1F","#22B07D","#5B6CF0"]
font="Prompt:https://fonts.googleapis.com/css2?family=Prompt:wght@300;400;500;600"
[theme.sidebar]
backgroundColor="#0E1726"
secondaryBackgroundColor="#172338"
"""


def _tema_dosyasi():
    """Yalnızca eksik olan veya önceki sürümün yazdığı tema dosyasını günceller."""
    yol = Path(__file__).resolve().parent / ".streamlit" / "config.toml"
    eski = yol.read_text(encoding="utf-8") if yol.exists() else None
    if eski is None or "#A4472A" in eski or (eski.startswith("# E-Tebligat") and eski != TEMA):
        yol.parent.mkdir(exist_ok=True)
        yol.write_text(TEMA, encoding="utf-8")


def stil():
    _tema_dosyasi()
    st.markdown("""<style>
    .block-container {max-width:1240px; padding-top:2.5rem;}
    h1 {font-weight:500;} h3 {font-weight:500; font-size:1.2rem;}
    [data-testid="stSidebar"] [role="radiogroup"] {gap:.35rem;}
    [data-testid="stSidebar"] [role="radiogroup"] label {width:100%; padding:.65rem .9rem; border-radius:14px; color:#8A9BB5;}
    [data-testid="stSidebar"] [role="radiogroup"] label:has(input:checked) {background:linear-gradient(100deg,#7C4FE8,#5759D6); color:#fff;}
    [data-testid="stVerticalBlockBorderWrapper"], [data-testid="stForm"], [data-testid="stDataFrame"] {border-radius:24px;}
    [data-testid="stMetric"] {background:#0E1726; border:0; border-radius:22px;}
    [data-testid="stBaseButton-primary"], [data-testid="stBaseButton-primaryFormSubmit"] {background:linear-gradient(100deg,#7C4FE8,#5759D6); border:0; color:#fff;}
    .ledger {display:grid; grid-template-columns:repeat(auto-fit,minmax(170px,1fr)); gap:1rem; margin:.5rem 0;}
    .ledger div {background:#0E1726; border-radius:24px; padding:1.2rem 1.4rem;}
    .ledger b {display:block; font-size:2.5rem; font-weight:600; line-height:1.2;}
    .ledger div::after {content:""; display:block; height:6px; margin-top:.8rem; border-radius:6px; background:linear-gradient(90deg,#5B6CF0,#B57BE8);}
    .ledger div:nth-child(2)::after {background:linear-gradient(90deg,#0F6B55,#2BB98A);}
    .ledger div:nth-child(4)::after {background:linear-gradient(90deg,#FF6A1F,#FFC21F);}
    .ledger span, .kayit small {color:#8A9BB5; font-size:.9rem;}
    .kayit {display:flex; justify-content:space-between; align-items:center; gap:1rem; background:#0E1726; border-radius:18px; padding:.8rem 1.1rem; margin-bottom:.6rem;}
    .etiket {display:inline-block; min-width:3rem; text-align:center; background:#7C5CF6; color:#fff; border-radius:8px; margin-right:.7rem; font-size:.8rem;}
    .kayit time {white-space:nowrap; color:#8A9BB5;}
    .halka {width:180px; aspect-ratio:1; margin:0 auto 1rem; border-radius:50%; display:grid; place-items:center;}
    .halka b {width:146px; aspect-ratio:1; border-radius:50%; background:#0E1726; display:grid; place-items:center; font-size:2.2rem;}
    </style>""", unsafe_allow_html=True)


def _sayilar(app):
    with closing(app.get_connection()) as c:
        tek = lambda q: c.execute(q).fetchone()[0]
        return {
            "Toplam mükellef": tek("SELECT COUNT(*) FROM taxpayers"),
            "Kontrol edilen": tek("SELECT COUNT(DISTINCT taxpayer_id) FROM scan_runs WHERE status='Tamamlandı'"),
            "Yeni tebligat": tek("SELECT COUNT(*) FROM tebligat_records WHERE acknowledged=0"),
            "Hatalı hesap": tek("SELECT COUNT(*) FROM scan_runs WHERE id IN (SELECT MAX(id) FROM scan_runs GROUP BY taxpayer_id) AND status<>'Tamamlandı'"),
        }, tek("SELECT MAX(finished_at) FROM scan_runs")


def kartlar(app):
    degerler, son = _sayilar(app)
    st.markdown('<div class="ledger">' + "".join(f"<div><b>{v}</b><span>{k}</span></div>" for k, v in degerler.items()) + "</div>",
                unsafe_allow_html=True)
    st.caption("Son tarama: " + (son.replace("T", " ") if son else "henüz yapılmadı"))


def _git(sayfa):
    st.session_state.menu = sayfa


def genel(app):
    st.title("Genel bakış")
    sol, orta, sag = st.columns([3, 1, 1], vertical_alignment="center")
    sol.write(f"{datetime.now():%d.%m.%Y} tarihli büro durumu")
    orta.button("Excel aktar", on_click=_git, args=("Excel Aktarımı",), width="stretch")
    sag.button("Toplu kontrol", type="primary", on_click=_git, args=("Toplu Kontrol",), width="stretch")
    kartlar(app)

    mukellefler = app.list_taxpayers()
    with closing(app.get_connection()) as c:
        sinir = (pd.Timestamp.now() - pd.Timedelta(days=7)).isoformat()
        guncel = c.execute("SELECT COUNT(DISTINCT taxpayer_id) FROM scan_runs WHERE status='Tamamlandı' AND finished_at>=?", (sinir,)).fetchone()[0]

    ana, yan = st.columns([1.7, 1], gap="large")
    with ana:
        kayitlar = app.get_records()
        if kayitlar:
            st.subheader("Aylık tebligat akışı")
            ay = pd.to_datetime(pd.Series([r["sent_at"] for r in kayitlar]), format="%d.%m.%Y %H:%M:%S", errors="coerce")
            st.area_chart(ay.dt.strftime("%Y-%m").value_counts().sort_index(), color="#8B5CF6", height=220)
        st.subheader("İncelenmeyi bekleyenler")
        yeniler = app.get_records(only_new=True)
        for r in yeniler[:8]:
            e = {k: html.escape(str(r[k] or "")) for k in ("taxpayer_name", "institution", "document_type", "unit", "sent_at")}
            st.markdown(f'<div class="kayit"><div><span class="etiket">{e["institution"]}</span><strong>{e["taxpayer_name"]}</strong><br>'
                        f'<small>{e["document_type"]}, {e["unit"]}</small></div><time>{e["sent_at"][:10]}</time></div>', unsafe_allow_html=True)
        if yeniler:
            st.button(f"Tümünü aç ({len(yeniler)})", on_click=_git, args=("Tebligat Geçmişi",))
        else:
            st.info("Bekleyen yeni tebligat yok. Güncel durum için toplu kontrol başlatın.")
    with yan:
        st.subheader("Haftalık kontrol")
        toplam = len(mukellefler)
        oran = round(100 * guncel / toplam) if toplam else 0
        st.markdown(f'<div class="halka" style="background:conic-gradient(#8B5CF6 0 {oran}%,#24334C 0)"><b>%{oran}</b></div>', unsafe_allow_html=True)
        st.caption(f"Son 7 günde {guncel} / {toplam} mükellef kontrol edildi.")
        st.subheader("Son taramalar")
        taramalar = app.get_scan_runs(6)
        for r in taramalar:
            durum = "Başarılı" if r["status"] == "Tamamlandı" else "Kontrol gerekli"
            st.markdown(f'<div class="kayit"><div><strong>{html.escape(r["taxpayer_name"])}</strong><br><small>{durum}, {r["new_count"]} yeni</small></div>'
                        f'<time>{r["finished_at"][8:10]}.{r["finished_at"][5:7]}</time></div>', unsafe_allow_html=True)
        if not taramalar:
            st.caption("Henüz tarama yapılmadı.")


# ---------------------------------------------------------------- Toplu kontrol
def _tarayiciyi_birak(app):
    if st.session_state.worker_dir:
        app.stop_browser_worker()
    st.session_state.worker_dir = st.session_state.worker_process = None


def _bitir(app, t, sonuc=None, hata=None):
    """Sonucu kaydeder ve sıradaki mükellefe geçer."""
    q = st.session_state.toplu
    yeni = 0
    if hata != "Atlandı":
        veri = sonuc or {"complete": False, "error": hata}
        _, yeni = app.save_scan_result(t["id"], KURUMLAR, None, None, veri)
    durum = hata or ("Tamamlandı" if sonuc.get("complete") else "Eksik, tekrar kontrol edin")
    q["sonuclar"].append({"Mükellef": t["name"], "Durum": durum, "Yeni tebligat": yeni})
    q.update(sira=q["sira"] + 1, asama="ac", komut=None)
    _tarayiciyi_birak(app)


@st.fragment(run_every="2s")
def _akis(app):
    q = st.session_state.get("toplu")
    if not q:
        return
    toplam = len(q["liste"])
    st.progress(q["sira"] / toplam, text=f"{q['sira']} / {toplam} mükellef tamamlandı")
    if q["sonuclar"]:
        st.dataframe(pd.DataFrame(q["sonuclar"]), width="stretch", hide_index=True)
    if q["sira"] >= toplam:
        st.success("Toplu kontrol bitti.")
        return

    t = q["liste"][q["sira"]]
    st.subheader(t["name"])
    if q["asama"] == "ac":
        _tarayiciyi_birak(app)
        ok, mesaj = app.start_browser_worker(t["id"], st.session_state.session_credentials.get(t["id"]))
        if ok:
            q["asama"] = "giris"
        else:
            _bitir(app, t, hata=mesaj)
        return

    durum = app.worker_status() or {}
    kod_durumu = durum.get("state", "starting")
    surec = st.session_state.worker_process
    yollar = app.get_worker_paths(Path(st.session_state.worker_dir))

    if q["asama"] == "tarama":
        sonuc = app.read_json(yollar["result"])
        if sonuc and sonuc.get("command_id") == q["komut"]:
            _bitir(app, t, hata=sonuc["error"]) if sonuc.get("error") else _bitir(app, t, sonuc)
            return
    if surec is None or surec.poll() is not None:
        _bitir(app, t, hata="Tarayıcı kapandı")
        return

    st.info(durum.get("message", "Tarayıcı açılıyor..."))
    tara = False
    if q["asama"] == "giris":
        if kod_durumu == "logged_in":
            tara = True
        elif kod_durumu == "captcha_wait":
            st.image(base64.b64decode(durum["captcha_image"]))
            with st.form(f"toplu_{durum['captcha_id']}", clear_on_submit=True):
                kod = st.text_input("Doğrulama kodu (yazıp Enter'a basın)", max_chars=12, autocomplete="off")
                if st.form_submit_button("Gönder", type="primary") and kod.strip():
                    app.send_worker_message({"action": "submit_captcha", "code": kod.strip()})
        elif kod_durumu in ("captcha_missing", "manual_login", "fill_error"):
            tara = st.button("Chromium'da giriş yaptım, tara", type="primary")
            if durum.get("diagnostics"):
                with st.expander("Teknik bilgi (destek için kopyala)"):
                    st.json(durum["diagnostics"])
    if tara:
        q.update(asama="tarama", komut=uuid.uuid4().hex)
        app.write_json_atomic(yollar["command"], {"action": "scan_all", "command_id": q["komut"]})
    if st.button("Bu mükellefi atla"):
        _bitir(app, t, hata="Atlandı")


def toplu(app):
    st.title("Toplu kontrol")
    st.caption("Mükellefler sırayla işlenir. Her girişte doğrulama kodunu siz yazarsınız. Tarama bitene kadar bu sayfada kalın.")
    hazir = {f"{t['name']} (#{t['id']})": t for t in app.list_taxpayers()
             if t["id"] in st.session_state.session_credentials}
    q = st.session_state.get("toplu")
    if q and q["sira"] < len(q["liste"]):
        if st.button("Toplu kontrolü durdur"):
            _tarayiciyi_birak(app)
            del st.session_state.toplu
            st.rerun()
    elif not hazir:
        st.warning("Önce Excel Aktarımı bölümünden dosyanızı yükleyin.")
    else:
        hepsi = st.checkbox(f"Tüm mükellefler ({len(hazir)})", value=True)
        secim = list(hazir) if hepsi else st.multiselect("Mükellef seçin", list(hazir))
        if st.button("Toplu kontrolü başlat", type="primary", disabled=not secim):
            _tarayiciyi_birak(app)
            st.session_state.toplu = {"liste": [hazir[s] for s in secim], "sira": 0,
                                      "asama": "ac", "komut": None, "sonuclar": []}
            st.rerun()
    _akis(app)


# ---------------------------------------------------------------- Analiz
def _excel(sayfalar):
    tampon = io.BytesIO()
    with pd.ExcelWriter(tampon, engine="openpyxl") as yazici:
        for ad, tablo in sayfalar.items():
            tablo.to_excel(yazici, sheet_name=ad, index=False)
            sayfa = yazici.sheets[ad]
            sayfa.freeze_panes = "A2"
            for sutun in sayfa.columns:
                sayfa.column_dimensions[sutun[0].column_letter].width = 24
                for hucre in sutun:
                    if hucre.data_type == "f":  # metin formül olarak çalışmasın
                        hucre.data_type = "s"
    return tampon.getvalue()


def analiz(app):
    st.title("Analiz ve rapor")
    kartlar(app)
    kayit = pd.DataFrame(app.get_records())
    mukellefler = app.list_taxpayers()
    with closing(app.get_connection()) as c:
        son = dict(c.execute("SELECT taxpayer_id, MAX(finished_at) FROM scan_runs WHERE status='Tamamlandı' GROUP BY taxpayer_id").fetchall())
    sinir = (pd.Timestamp.now() - pd.Timedelta(days=7)).isoformat()
    geciken = pd.DataFrame([{"Mükellef": t["name"], "Son başarılı kontrol": son.get(t["id"], "Hiç")}
                            for t in mukellefler if son.get(t["id"], "") < sinir],
                           columns=["Mükellef", "Son başarılı kontrol"])

    tablo = pd.DataFrame()
    if not kayit.empty:
        tarih = pd.to_datetime(kayit["sent_at"], format="%d.%m.%Y %H:%M:%S", errors="coerce")
        sol, sag = st.columns(2)
        sol.subheader("Aylara göre gönderim")
        sol.bar_chart(tarih.dt.strftime("%Y-%m").value_counts().sort_index())
        sag.subheader("Belge türleri")
        sag.bar_chart(kayit["document_type"].value_counts(), horizontal=True)
        st.subheader("En çok tebligat alan mükellefler")
        st.bar_chart(kayit["taxpayer_name"].value_counts().head(10), horizontal=True)
        tablo = kayit[["taxpayer_name", "institution", "unit", "document_type", "document_no", "sent_at", "delivery_at", "first_seen_at"]]
        tablo.columns = ["Mükellef", "Kurum", "Alt birim", "Belge türü", "Belge no", "Gönderme", "Tebliğ", "İlk görülme"]
    else:
        st.info("Grafikler ilk taramadan sonra görünür.")

    st.subheader("7 gündür başarıyla kontrol edilmeyenler")
    st.dataframe(geciken, width="stretch", hide_index=True)

    ozet = pd.DataFrame({"Gösterge": ["Rapor zamanı", "Mükellef", "Kayıtlı tebligat", "7 günü geçen"],
                         "Değer": [datetime.now().strftime("%d.%m.%Y %H:%M"), len(mukellefler), len(kayit), len(geciken)]})
    st.download_button("Excel raporunu indir", _excel({"Özet": ozet, "Tebligatlar": tablo, "Kontrol bekleyen": geciken}),
                       file_name=f"tebligat_raporu_{datetime.now():%Y%m%d}.xlsx")
    if st.button("Veritabanını yedekle"):
        klasor = app.DATA_DIR / "yedekler"
        klasor.mkdir(exist_ok=True)
        hedef = klasor / f"etebligat_{datetime.now():%Y%m%d_%H%M%S}.db"
        with closing(app.get_connection()) as kaynak, closing(sqlite3.connect(hedef)) as yeni:
            kaynak.backup(yeni)
        st.success(f"Yedek alındı: {hedef}")
