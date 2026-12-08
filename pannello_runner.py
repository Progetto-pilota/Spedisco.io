import os
import re
import sys
import html
import json
import time
import email
import base64
import ctypes
import imaplib
import subprocess
import requests
from playwright.sync_api import sync_playwright

# --- CONFIGURAZIONE AMBIENTE E PERCORSI ---
SHOPIFY_CLIENT_ID = os.environ["SHOPIFY_CLIENT_ID"]
SHOPIFY_CLIENT_SECRET = os.environ["SHOPIFY_CLIENT_SECRET"]
SPEDISCI_USER = os.environ.get("SPEDISCI_USER", "")
SPEDISCI_PASS = os.environ.get("SPEDISCI_PASS", "")
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")

EMAIL_USER = os.environ.get("EMAIL_USER", "")
EMAIL_APP_PASSWORD = os.environ.get("EMAIL_APP_PASSWORD", "")
EMAIL_IMAP_SERVER = "https://gmail.com"

PRINTER_DDT = os.environ.get("PRINTER_DDT") or "Samsung M2020 Series (USB002)"
PRINTER_LDV = os.environ.get("PRINTER_LDV") or "Xprinter XP-420B"

BASE_SHOPIFY = base64.b64decode("aHR0cHM6Ly9taWFjYXJhbWlzcy5teXNob3BpZnkuY29t").decode()
BASE_SPEDISCI = base64.b64decode("aHR0cHM6Ly9hbmdlbC5zcGVkaXNjaS5vbmxpbmU=").decode()
GITHUB_API_URL = base64.b64decode("aHR0cHM6Ly9hcGkuZ2l0aHViLmNvbS9yZXBvcy9Qcm9nZXR0by1waWxvdGEvc3BlZGlzY2kvY29udGVudHMvc3RhdG9fb3JkaW5pLmpzb24=").decode()

SUMATRA_PATH = r"C:\Users\Utente\AppData\Local\SumatraPDF\SumatraPDF.exe"
EDGE_PATH = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
PROFILE_DIR = r"C:\actions-runner\spedisci_profilo"
ARCHIVE_DIR = os.path.join(os.path.expanduser("~"), "Desktop", "archivio_pdf")
os.makedirs(ARCHIVE_DIR, exist_ok=True)

CORRIERI_NOTI = ["GLS", "BRT", "SDA", "POSTE", "DHL", "UPS", "INPOST"]


def mostra_popup(testo):
    print(f"[AVVISO] {testo}")
    try:
        ctypes.windll.user32.MessageBoxTimeoutW(0, testo, "Gestione Spedizioni", 0x40 | 0x40000, 0, 8000)
    except Exception:
        pass


def stampa_pdf(percorso_pdf, stampante, is_ldv=False):
    if not stampante or not os.path.exists(percorso_pdf):
        return
    cmd = [SUMATRA_PATH, "-print-to", stampante]
    if is_ldv:
        cmd.extend(["-print-settings", "noscale,portrait"])
    cmd.extend(["-silent", percorso_pdf])
    subprocess.run(cmd, check=False)


def salva_tracking_locale(cid, tracking, corriere):
    if cid and tracking:
        path = os.path.join(ARCHIVE_DIR, f"track_{cid}.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"{tracking}|{corriere}")


def leggi_tracking_locale(cid):
    path = os.path.join(ARCHIVE_DIR, f"track_{cid}.txt")
    if os.path.exists(path):
        parti = open(path, encoding="utf-8").read().strip().split("|")
        return parti[0], (parti[1] if len(parti) > 1 else "")
    return "", ""
# --- API SHOPIFY ---
def get_shopify_token():
    r = requests.post(
        f"{BASE_SHOPIFY}/admin/oauth/access_token",
        data={
            "grant_type": "client_credentials",
            "client_id": SHOPIFY_CLIENT_ID,
            "client_secret": SHOPIFY_CLIENT_SECRET,
        },
        timeout=15,
    )
    r.raise_for_status()
    return r.json()["access_token"]


def get_shopify_orders():
    token = get_shopify_token()
    r = requests.get(
        f"{BASE_SHOPIFY}/admin/api/2026-10/orders.json?status=any&limit=50",
        headers={"X-Shopify-Access-Token": token},
        timeout=15,
    )
    r.raise_for_status()
    return r.json().get("orders", [])


def evadi_ordine_shopify(oid_num, tracking="", corriere=""):
    headers = {"X-Shopify-Access-Token": get_shopify_token(), "Content-Type": "application/json"}
    r = requests.get(
        f"{BASE_SHOPIFY}/admin/api/2025-01/orders/{oid_num}/fulfillment_orders.json",
        headers=headers,
        timeout=15,
    )
    if r.status_code != 200:
        return

    for fo in r.json().get("fulfillment_orders", []):
        stato = fo.get("status")
        if stato == "on_hold":
            requests.post(
                f"{BASE_SHOPIFY}/admin/api/2025-01/fulfillment_orders/{fo['id']}/release_hold.json",
                headers=headers,
                timeout=15,
            )
            stato = "open"

        if stato in ("open", "in_progress", "scheduled"):
            payload = {
                "notify_customer": True,
                "line_items_by_fulfillment_order": [{"fulfillment_order_id": fo["id"]}],
            }
            if tracking:
                payload["tracking_info"] = {"number": tracking}
                if corriere:
                    payload["tracking_info"]["company"] = corriere

            res = requests.post(
                f"{BASE_SHOPIFY}/admin/api/2025-01/fulfillments.json",
                headers=headers,
                json={"fulfillment": payload},
                timeout=15,
            )
            print(f"[SHOPIFY] Ordine {oid_num} evaso (Tracking: {tracking}) -> HTTP {res.status_code}")


# --- GENERAZIONE E STAMPA DDT ---
def crea_e_stampa_ddt_shopify(order, clean_id):
    pdf_path = os.path.join(ARCHIVE_DIR, f"ordine_{clean_id}.pdf")
    html_path = os.path.join(ARCHIVE_DIR, f"ordine_{clean_id}.html")

    c = order.get("shipping_address") or order.get("billing_address") or {}
    nome = f"{c.get('first_name', '')} {c.get('last_name', '')}".strip()
    ind = f"{c.get('address1', '')} {c.get('address2', '')}".strip()
    citta = f"{c.get('zip', '')} {c.get('city', '')} ({c.get('province_code', '')})".strip()
    tel = c.get("phone") or order.get("phone") or ""
    items = [(i.get("quantity", 1), i.get("title", "")) for i in order.get("line_items", [])]

    righe = "".join(
        f"<tr><td><b>{html.escape(str(q))}x</b></td><td>{html.escape(str(t))}</td></tr>"
        for q, t in items
    )
    doc = (
        f"<html><body style='font-family:Arial;padding:20px'>"
        f"<h2>DOCUMENTO DI TRASPORTO - ORDINE #{html.escape(clean_id)} (SHOPIFY)</h2>"
        f"<p><b>Destinatario:</b><br>{html.escape(nome)}<br>{html.escape(ind)}<br>{html.escape(citta)}<br>Tel: {html.escape(tel)}</p>"
        f"<table border='1' cellpadding='8' style='border-collapse:collapse;width:100%'>"
        f"<tr><th>Q.tà</th><th>Articolo</th></tr>{righe}</table></body></html>"
    )
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(doc)

    subprocess.run([EDGE_PATH, "--headless", "--disable-gpu", f"--print-to-pdf={pdf_path}", html_path], check=False)
    stampa_pdf(pdf_path, PRINTER_DDT, is_ldv=False)

def stampa_ddt_tiktok_seller(page, context, cid):
    ddt_pdf = os.path.join(ARCHIVE_DIR, f"ddt_tt_{cid}.pdf")
    if not os.path.exists(ddt_pdf):
        for tab in ["to_ship", "shipped"]:
            try:
                page.goto(f"https://tiktok.com{tab}", wait_until="domcontentloaded", timeout=25000)
                page.wait_for_timeout(4000)
            except Exception as e:
                print(f"[TIKTOK SELLER] Errore apertura pagina ({tab}): {e}")
                continue

            if "login" in page.url:
                mostra_popup("TikTok Seller disconnesso: effettua il login nel profilo Edge del runner!")
                return

            riga = page.locator("tr", has_text=cid).first
            if riga.count() > 0:
                riga.locator("button").last.click()
                page.wait_for_timeout(1000)

                voce_stampa = page.locator('text="Stampa documenti"').first
                if voce_stampa.count() > 0:
                    voce_stampa.click()
                    page.wait_for_timeout(2000)

                    btn_stampa = page.locator('button:has-text("Stampa")').last
                    try:
                        with context.expect_page(timeout=15000) as nuova_pag_info:
                            btn_stampa.click()
                        pdf_page = nuova_pag_info.value
                        pdf_page.wait_for_load_state("domcontentloaded", timeout=15000)
                        page.wait_for_timeout(2000)
                        resp = context.request.get(pdf_page.url)
                        if resp.status == 200:
                            with open(ddt_pdf, "wb") as f:
                                f.write(resp.body())
                        pdf_page.close()
                    except Exception:
                        pass
                break

# --- GESTIONE 2FA SPEDISCI.ONLINE (ATTESA DIRETTA SU EDGE) ---
def gestisci_2fa_email(page):
    if "/two-factor" not in page.url:
        return True

    try:
        chk = page.locator('input[type="checkbox"]').first
        if chk.count() > 0 and not chk.is_checked():
            chk.check()
    except Exception:
        pass

    mostra_popup("Inserisci il codice 2FA inviato su Gmail nella finestra di Edge (attesa max 60s).")
    print("[2FA] In attesa inserimento codice nella finestra di Edge...")
    scadenza = time.time() + 60
    while time.time() < scadenza:
        if "/two-factor" not in page.url and "/login" not in page.url:
            print("[2FA] Accesso confermato!")
            page.wait_for_timeout(2000)
            return True
        page.wait_for_timeout(2000)

    return False


def gestisci_2fa_email(page):
    if "/two-factor" not in page.url:
        return True

    try:
        chk = page.locator('input[type="checkbox"]').first
        if chk.count() > 0 and not chk.is_checked():
            chk.check()
    except Exception:
        pass

    codice = leggi_codice_2fa_da_email()
    if codice:
        try:
            inp = page.locator('input[type="text"], input[type="number"], input[name*="code"], input[id*="code"]').first
            if inp.count() > 0:
                inp.fill(codice)
                page.wait_for_timeout(500)
                btn = page.locator('button[type="submit"], button:has-text("Verifica"), button:has-text("Conferma"), button:has-text("Invia")').first
                if btn.count() > 0:
                    btn.click()
                else:
                    page.keyboard.press("Enter")
                page.wait_for_load_state("networkidle", timeout=15000)
                page.wait_for_timeout(2500)
        except Exception as e:
            print(f"[2FA] Errore inserimento automatico codice: {e}")

    if "/two-factor" not in page.url and "/login" not in page.url:
        print("[2FA] Accesso confermato!")
        return True

    mostra_popup("Inserisci manualmente il codice 2FA inviato su Gmail nella finestra di Edge (attesa max 60s).")
    scadenza = time.time() + 60
    while time.time() < scadenza:
        if "/two-factor" not in page.url and "/login" not in page.url:
            page.wait_for_timeout(2000)
            return True
        page.wait_for_timeout(2000)

    return False


def assicura_login_spedisci(page):
    if "/two-factor" in page.url:
        return gestisci_2fa_email(page)

    if "/login" not in page.url:
        return True

    if not SPEDISCI_USER or not SPEDISCI_PASS:
        mostra_popup("Spedisci.online disconnesso: imposta SPEDISCI_USER e SPEDISCI_PASS nei Secrets!")
        return False

    try:
        page.fill('input[type="email"], input[name*="email"], input[name*="user"]', SPEDISCI_USER)
        page.fill('input[type="password"]', SPEDISCI_PASS)
        chk = page.locator('input[type="checkbox"]').first
        if chk.count() > 0 and not chk.is_checked():
            chk.check()
        page.locator('button[type="submit"], button:has-text("Accedi"), button:has-text("Login")').first.click()
        page.wait_for_load_state("networkidle", timeout=15000)
        page.wait_for_timeout(2500)
    except Exception as e:
        print(f"[ERRORE LOGIN SPEDISCI] {e}")

    if "/two-factor" in page.url:
        return gestisci_2fa_email(page)

    return "/login" not in page.url
def imposta_vista_tabella_spedisci(page, esegui_import=True):
    esegui_import = True
    from datetime import datetime, timedelta
    oggi = datetime.now()
    tre_giorni_fa = oggi - timedelta(days=3)
    d_start_full = tre_giorni_fa.strftime("%d/%m/%Y 12:00 am")

    if esegui_import:
        # Imposta direttamente l'input nascosto #import_dateFrom usato dal tasto blu Importa
        page.evaluate(f"""() => {{
            const df = document.querySelector('#import_dateFrom');
            if (df) {{
                df.value = '{d_start_full}';
                df.dispatchEvent(new Event('change', {{ bubbles: true }}));
            }}
        }}""")
        page.wait_for_timeout(500)

        # Clicca sul pulsante blu "Importa" e attende 12 secondi
        imp_btn = page.locator('button:visible:has-text("Importa"), a:visible:has-text("Importa")').first
        if imp_btn.count() > 0:
            imp_btn.click()
            print(f"[IMPORTA] Impostato import_dateFrom={d_start_full} e cliccato Importa...")
            page.wait_for_timeout(12000)
            try:
                page.wait_for_load_state("networkidle", timeout=10000)
            except Exception:
                pass

    # Mostra 100 elementi nella tabella
    sel_len = page.locator('select[name*="length"], .dataTables_length select').first
    if sel_len.count() > 0:
        try:
            sel_len.select_option("100")
            page.wait_for_timeout(2500)
        except Exception:
            pass

def estrai_dati_riga_tiktok(row):
    txt = row.inner_text().strip()
    if not txt or "nessun dato" in txt.lower() or "caricamento" in txt.lower():
        return None

    # Accetta SOLO vere righe ordine TikTok (ID numerico di 14-22 cifre, es. 57700...)
    m_id = re.search(r"\b(\d{14,22})\b", txt)
    if not m_id:
        return None
    cid = m_id.group(1)
    # Scarta sequenze consecutive di taglie/misure (es. 16171819202122)
    if any(str(n) + str(n + 1) + str(n + 2) in cid for n in range(10, 30)):
        return None
    tds = row.locator("td")

    cliente = ""
    if tds.count() >= 4:
        dest_lines = [l.strip() for l in tds.nth(3).inner_text().split("\n") if l.strip()]
        cliente = dest_lines[0] if dest_lines else ""

    data_ord = ""
    if tds.count() >= 3:
        data_ord = tds.nth(2).inner_text().strip().split("\n")[0]

    chk = row.locator('input[type="checkbox"]').first
    ha_checkbox_attiva = chk.count() > 0 and chk.is_enabled()

    trk, corr = "", ""
    if tds.count() >= 7:
        cella_sped = tds.nth(6).inner_text().strip()
        m_trk = re.search(r"\b([A-Z0-9]{8,25})\b", cella_sped)
        if m_trk and m_trk.group(1) != cid:
            trk = m_trk.group(1)

    txt_low = txt.lower()
    for c_name in CORRIERI_NOTI:
        if c_name.lower() in txt_low:
            corr = c_name
            break

    if trk:
        salva_tracking_locale(cid, trk, corr)
    else:
        trk, corr_loc = leggi_tracking_locale(cid)
        if corr_loc:
            corr = corr_loc

    ldv_esiste = os.path.exists(os.path.join(ARCHIVE_DIR, f"ldv_{cid}.pdf"))
    evaso = bool(trk) or ldv_esiste

    return {
        "id": cid,
        "canale": "TikTok",
        "cliente": cliente or "Cliente TikTok",
        "data": data_ord,
        "totale": "",
        "evaso": evaso,
        "ldv_creata": evaso,
        "da_spedire": not evaso,
        "tracking": trk,
        "corriere": corr,
    }


def scarica_ldv_da_shippings(page, context, cid, cognome):
    ldv_path = os.path.join(ARCHIVE_DIR, f"ldv_{cid}.pdf")
    righe = page.locator("table tbody tr")

    for idx in range(righe.count()):
        r_el = righe.nth(idx)
        r_txt = r_el.inner_text()

        if cid in r_txt or (len(cognome) >= 4 and cognome.lower() in r_txt.lower()):
            trk = ""
            m = re.search(r"\b([A-Z0-9]{10,25})\b", r_txt)
            if m and m.group(1) != cid:
                trk = m.group(1)

            corr = ""
            for c_name in CORRIERI_NOTI:
                if c_name.lower() in r_txt.lower():
                    corr = c_name
                    break

            salva_tracking_locale(cid, trk, corr)

            dl_link = r_el.locator(
                'a[href*="label"], a[href*="pdf"], a[href*="download"], button:has-text("Etichetta"), a:has-text("Etichetta")'
            ).first
            if dl_link.count() > 0:
                try:
                    with page.expect_download(timeout=10000) as dl_info:
                        dl_link.click()
                    dl_info.value.save_as(ldv_path)
                    return True
                except Exception:
                    href = dl_link.get_attribute("href")
                    if href:
                        full_url = href if href.startswith("http") else f"{BASE_SPEDISCI}{href}"
                        resp = context.request.get(full_url)
                        if resp.status == 200:
                            with open(ldv_path, "wb") as f:
                                f.write(resp.body())
                            return True
    return False
# --- FLUSSO PRINCIPALE DI ELABORAZIONE ---
def elabora_spedizioni(orders_shopify, target_singolo=None):
    nuovi_shop = [o for o in orders_shopify if o.get("fulfillment_status") != "fulfilled" and not o.get("cancelled_at")]
    print(f"[SHOPIFY] Nuovi ordini da evadere trovati: {[o.get('name') for o in nuovi_shop]}")
    tiktok_elaborati = []

    if os.path.exists(PROFILE_DIR):
        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(PROFILE_DIR, channel="msedge", headless=False)
            page = context.pages[0] if context.pages else context.new_page()

            # 1. ELABORAZIONE ORDINI SHOPIFY
            if (not target_singolo and nuovi_shop) or isinstance(target_singolo, dict):
                da_fare_shop = [target_singolo] if isinstance(target_singolo, dict) else nuovi_shop
                page.goto(f"{BASE_SPEDISCI}/orders", wait_until="networkidle")
                page.wait_for_timeout(3000)

                if assicura_login_spedisci(page):
                    if "/orders" not in page.url:
                        page.goto(f"{BASE_SPEDISCI}/orders", wait_until="networkidle")
                        page.wait_for_timeout(3000)
                    imposta_vista_tabella_spedisci(page, esegui_import=True)
                    spuntati = 0
                    for o in da_fare_shop:
                        cid = o.get("name", "").replace("#", "").strip()
                        riga = page.locator("table tbody tr", has_text=cid).first
                        if riga.count() > 0:
                            chk = riga.locator('input[type="checkbox"]').first
                            if chk.count() > 0 and chk.is_enabled():
                                chk.check()
                                spuntati += 1
                            elif isinstance(target_singolo, dict):
                                mostra_popup(f"LDV già creata per Shopify #{cid}. Avvio solo ristampa!")

                    if spuntati > 0:
                        btn = page.locator('button:has-text("Spedisci selezionati"), a:has-text("Spedisci selezionati")').first
                        if btn.count() > 0:
                            btn.click()
                            page.wait_for_timeout(3000)
                            conf = page.locator('button:has-text("Conferma"), button:has-text("Crea"), button:has-text("Sì"), button:has-text("Procedi")').first
                            if conf.count() > 0:
                                conf.click()
                            page.wait_for_timeout(7000)

                    page.goto(f"{BASE_SPEDISCI}/shippings", wait_until="networkidle")
                    page.wait_for_timeout(3000)
                    for o in da_fare_shop:
                        cid = o.get("name", "").replace("#", "").strip()
                        cognome = ((o.get("shipping_address") or {}).get("last_name") or "").strip()
                        scarica_ldv_da_shippings(page, context, cid, cognome)

            # 2. ELABORAZIONE ORDINI TIKTOK
            # 2. ELABORAZIONE ORDINI TIKTOK (solo se target TikTok o se ci sono ordini TikTok da evadere)
            ha_nuovi_tt = True
            if not target_singolo:
                try:
                    g_st = requests.get(GITHUB_API_URL, headers={"Authorization": f"Bearer {GITHUB_TOKEN}", "Accept": "application/vnd.github.raw+json"}, timeout=10)
                    if g_st.status_code == 200:
                        ord_salvati = g_st.json().get("orders", [])
                        tt_salvati = [x for x in ord_salvati if (x.get("canale") or "").lower() == "tiktok"]
                        if tt_salvati:
                            ha_nuovi_tt = any(not x.get("ldv_creata") and not x.get("evaso") for x in tt_salvati)
                except Exception:
                    pass

            if (not target_singolo and ha_nuovi_tt) or isinstance(target_singolo, str):
                page.goto(f"{BASE_SPEDISCI}/tiktok", wait_until="networkidle")
                page.wait_for_timeout(3000)

                if assicura_login_spedisci(page):
                    if "/tiktok" not in page.url:
                        page.goto(f"{BASE_SPEDISCI}/tiktok", wait_until="networkidle")
                        page.wait_for_timeout(3000)

                    imposta_vista_tabella_spedisci(page, esegui_import=True)
                    righe_tt = page.locator("table tbody tr")
                    da_spedire_tt = []
                    spuntati_tt = 0
                    visti = set()

                    for idx in range(righe_tt.count()):
                        r_el = righe_tt.nth(idx)
                        info = estrai_dati_riga_tiktok(r_el)
                        if not info or info["id"] in visti:
                            continue
                        visti.add(info["id"])

                        if isinstance(target_singolo, str) and info["id"] != target_singolo:
                            continue

                        if isinstance(target_singolo, str) and not info["da_spedire"]:
                            mostra_popup(f"LDV già creata per TikTok #{info['id']}. Avvio solo ristampa!")
                            da_spedire_tt.append(info)
                        elif info["da_spedire"]:
                            chk = r_el.locator('input[type="checkbox"]').first
                            if chk.count() > 0 and chk.is_enabled():
                                chk.check()
                                spuntati_tt += 1
                                da_spedire_tt.append(info)

                    if spuntati_tt > 0:
                        btn_tt = page.locator('button:has-text("Spedisci selezionati"), a:has-text("Spedisci selezionati")').first
                        if btn_tt.count() > 0:
                            btn_tt.click()
                            page.wait_for_timeout(3000)
                            conf_tt = page.locator('button:has-text("Conferma"), button:has-text("Crea"), button:has-text("Sì"), button:has-text("Procedi")').first
                            if conf_tt.count() > 0:
                                conf_tt.click()
                            page.wait_for_timeout(7000)

                    if da_spedire_tt:
                        page.goto(f"{BASE_SPEDISCI}/shippings", wait_until="networkidle")
                        page.wait_for_timeout(3000)
                        for info in da_spedire_tt:
                            cid = info["id"]
                            cognome = info["cliente"].split()[-1] if info["cliente"] else ""
                            ldv_p = os.path.join(ARCHIVE_DIR, f"ldv_{cid}.pdf")
                            if not os.path.exists(ldv_p):
                                scarica_ldv_da_shippings(page, context, cid, cognome)
                            stampa_pdf(ldv_p, PRINTER_LDV, is_ldv=True)
                            stampa_ddt_tiktok_seller(page, context, cid)
                            tiktok_elaborati.append(info)

            context.close()

    # 3. STAMPA E CHIUSURA SHOPIFY
    da_finalizzare_shop = [target_singolo] if isinstance(target_singolo, dict) else nuovi_shop
    for o in da_finalizzare_shop:
        cid = o.get("name", "").replace("#", "").strip()
        ldv_path = os.path.join(ARCHIVE_DIR, f"ldv_{cid}.pdf")
        stampa_pdf(ldv_path, PRINTER_LDV, is_ldv=True)
        crea_e_stampa_ddt_shopify(o, cid)
        trk, corr = leggi_tracking_locale(cid)
        evadi_ordine_shopify(o["id"], trk, corr)

    return tiktok_elaborati
# --- SINCRONIZZAZIONE DASHBOARD GITHUB ---
def leggi_da_spedire_tiktok_seller(page):
    da_spedire_tt = []
    try:
        page.goto("https://tiktok.com[]=1&selected_sort=1&tab=to_ship", wait_until="domcontentloaded", timeout=25000)
        try:
            page.wait_for_selector(r"text=/57\d{12,}/", timeout=15000)
            page.wait_for_timeout(1500)
        except Exception:
            page.wait_for_timeout(5000)

        if "login" in page.url:
            print("[TIKTOK SELLER] Sessione non loggata su https://tiktok.com")
            return []

        body_txt = page.locator("body").inner_text()
        # Trova tutti gli ID ordine TikTok (57...) e il contesto di testo subito successivo
        for m in re.finditer(r"\b(57\d{12,20})\b", body_txt):
            cid = m.group(1)
            if any(o["id"] == cid for o in da_spedire_tt):
                continue

            blocco = body_txt[m.end():m.end() + 300]
            linee = [l.strip() for l in blocco.split("\n") if l.strip()]
            cliente = linee[1] if len(linee) > 1 else ""

            m_tot = re.search(r"(\d+[.,]\d{2}\s*€)", blocco)
            totale = m_tot.group(1) if m_tot else ""

            metodo = "Piattaforma" if "tramite piattaforma" in blocco.lower() else "Venditore"
            da_spedire_tt.append({
                "id": cid,
                "canale": "TikTok",
                "cliente": f"{cliente} ({metodo})" if cliente else f"Cliente TikTok ({metodo})",
                "data": "Da spedire",
                "totale": totale,
                "evaso": False,
                "ldv_creata": False,
                "da_spedire": True,
                "tracking": "",
                "corriere": "",
            })
        print(f"[TIKTOK SELLER] Trovati {len(da_spedire_tt)} ordini in 'In attesa di spedizione'")
    except Exception as e:
        print(f"[TIKTOK SELLER] Errore lettura Da spedire: {e}")
    return da_spedire_tt


def sincronizza_dashboard_web(orders_shopify):
    if not GITHUB_TOKEN:
        return

    lista_tt = []
    visti_tt = set()

    if os.path.exists(PROFILE_DIR):
        try:
            with sync_playwright() as p:
                context = p.chromium.launch_persistent_context(PROFILE_DIR, channel="msedge", headless=False)
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(f"{BASE_SPEDISCI}/tiktok", wait_until="networkidle")
                page.wait_for_timeout(3000)

                if assicura_login_spedisci(page):
                    if "/tiktok" not in page.url:
                        page.goto(f"{BASE_SPEDISCI}/tiktok", wait_until="networkidle")
                        page.wait_for_timeout(3000)

                    imposta_vista_tabella_spedisci(page, esegui_import=False)
                    righe_tt = page.locator("table tbody tr")
                    print(f"[SYNC] URL: {page.url} | Righe tabella TikTok trovate: {righe_tt.count()}")

                    for idx in range(righe_tt.count()):
                        info = estrai_dati_riga_tiktok(righe_tt.nth(idx))
                        if info and info["id"] not in visti_tt:
                            visti_tt.add(info["id"])
                            lista_tt.append(info)
                            if len(lista_tt) >= 40:
                                break

                

                    context.close()
                context.close()
        except Exception as e:
            print(f"[ERRORE SYNC TIKTOK] {e}")

    lista_shop = []
    for o in orders_shopify[:20]:
        cid = o.get("name", "").replace("#", "").strip()
        c = o.get("shipping_address") or o.get("billing_address") or {}
        cli = f"{c.get('first_name', '')} {c.get('last_name', '')}".strip()
        ldv_ok = os.path.exists(os.path.join(ARCHIVE_DIR, f"ldv_{cid}.pdf"))

        trk, corr = leggi_tracking_locale(cid)
        if not trk:
            for fl in o.get("fulfillments", []):
                if fl.get("tracking_number"):
                    trk = fl.get("tracking_number")
                    corr = fl.get("tracking_company") or ""
                    break

        lista_shop.append({
            "id": cid,
            "canale": "Shopify",
            "cliente": cli,
            "totale": f"{o.get('total_price', '')} {o.get('currency', 'EUR')}",
            "data": (o.get("created_at") or "")[:10],
            "ldv_creata": ldv_ok or bool(trk),
            "evaso": o.get("fulfillment_status") == "fulfilled",
            "tracking": trk,
            "corriere": corr,
        })

    tutti_ordini = sorted(
        lista_tt + lista_shop,
        key=lambda x: 1 if (x.get("ldv_creata") or x.get("evaso")) else 0,
    )

    headers = {"Authorization": f"Bearer {GITHUB_TOKEN}", "Accept": "application/vnd.github+json"}
    sha = None
    g = requests.get(GITHUB_API_URL, headers=headers, timeout=15)
    if g.status_code == 200:
        sha = g.json().get("sha")

    content_b64 = base64.b64encode(
        json.dumps({"orders": tutti_ordini}, ensure_ascii=False, indent=2).encode("utf-8")
    ).decode()
    payload = {"message": "Aggiornamento elenco ordini Shopify + TikTok", "content": content_b64}
    if sha:
        payload["sha"] = sha

    requests.put(GITHUB_API_URL, headers=headers, json=payload, timeout=15)
    print(f"Elenco Shopify + TikTok aggiornato ({len(lista_tt)} TikTok, {len(lista_shop)} Shopify).")


if __name__ == "__main__":
    arg_raw = sys.argv[1].strip() if len(sys.argv) > 1 else ""
    comando = arg_raw if arg_raw else "nuovi"
    print(f"[AVVIO] Comando ricevuto: '{comando}'")
    ordini_attuali = get_shopify_orders()

    if comando == "aggiorna":
        sincronizza_dashboard_web(ordini_attuali)
    elif comando == "nuovi":
        elabora_spedizioni(ordini_attuali, None)
        sincronizza_dashboard_web(get_shopify_orders())
    else:
        cid_cercato = comando.replace("#", "").strip()
        is_tiktok_id = cid_cercato.isdigit() and len(cid_cercato) >= 14
        if is_tiktok_id:
            elabora_spedizioni(ordini_attuali, cid_cercato)
        else:
            target_shop = next(
                (o for o in ordini_attuali if o.get("name", "").replace("#", "").strip() == cid_cercato),
                None,
            )
            if not target_shop:
                r_sing = requests.get(
                    f"{BASE_SHOPIFY}/admin/api/2026-10/orders.json?name=%23{cid_cercato}&status=any",
                    headers={"X-Shopify-Access-Token": get_shopify_token()},
                    timeout=15,
                )
                trovati = r_sing.json().get("orders", []) if r_sing.status_code == 200 else []
                target_shop = trovati[0] if trovati else {"id": 0, "name": f"#{cid_cercato}"}
            elabora_spedizioni(ordini_attuali, target_shop)
        sincronizza_dashboard_web(get_shopify_orders())
