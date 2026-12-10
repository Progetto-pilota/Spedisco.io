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
from datetime import datetime, timedelta
from playwright.sync_api import sync_playwright

SHOPIFY_CLIENT_ID = os.environ["SHOPIFY_CLIENT_ID"]
SHOPIFY_CLIENT_SECRET = os.environ["SHOPIFY_CLIENT_SECRET"]
SPEDISCI_USER = os.environ.get("SPEDISCI_USER", "")
SPEDISCI_PASS = os.environ.get("SPEDISCI_PASS", "")
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")

EMAIL_USER = os.environ.get("EMAIL_USER", "")
EMAIL_APP_PASSWORD = os.environ.get("EMAIL_APP_PASSWORD", "")
EMAIL_IMAP_SERVER = "imap.gmail.com"

PRINTER_DDT = os.environ.get("PRINTER_DDT") or "Samsung M2020 Series (USB002)"
PRINTER_LDV = os.environ.get("PRINTER_LDV") or "Xprinter XP-420B"

BASE_SHOPIFY = "https://miacaramiss.myshopify.com"
BASE_SPEDISCI = "https://angel.spedisci.online"

REPO_NAME = os.environ.get("GITHUB_REPOSITORY", "Progetto-pilota/Spedisco.io")
GITHUB_API_URL = f"https://api.github.com/repos/{REPO_NAME}/contents/stato_ordini.json"

SUMATRA_PATH = r"C:\Users\Utente\AppData\Local\SumatraPDF\SumatraPDF.exe"
EDGE_PATH = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
PROFILE_DIR = r"C:\actions-runner\chrome_profilo"
ARCHIVE_DIR = os.path.join(os.path.expanduser("~"), "Desktop", "archivio_pdf")
os.makedirs(ARCHIVE_DIR, exist_ok=True)

CORRIERI_NOTI = ["GLS", "BRT", "SDA", "POSTE", "DHL", "UPS", "INPOST"]


def mostra_popup(testo):
    print(f"[AVVISO] {testo}")
    try:
        ctypes.windll.user32.MessageBoxTimeoutW(0, testo, "Gestione Spedizioni", 0x40 | 0x40000, 0, 8000)
    except Exception:
        pass


def risolvi_nome_stampante(is_ldv=False):
    target_env = (PRINTER_LDV if is_ldv else PRINTER_DDT).strip()
    keywords = ["xprinter", "420b", "xp-420", "420"] if is_ldv else ["samsung", "m2020"]
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", "Get-Printer | Select-Object -ExpandProperty Name"],
            text=True,
            timeout=10,
        )
        stampanti = [s.strip() for s in out.splitlines() if s.strip()]
        for kw in keywords:
            for s in stampanti:
                if kw in s.lower():
                    return s
        for s in stampanti:
            if s.lower() == target_env.lower():
                return s
    except Exception as e:
        print(f"[STAMPANTI] Impossibile elencare stampanti Windows: {e}")
    return target_env


def stampa_pdf(percorso_pdf, is_ldv=False):
    if not os.path.exists(percorso_pdf) or os.path.getsize(percorso_pdf) <= 500:
        print(f"[STAMPA] File mancante o non valido: {percorso_pdf}")
        return False
    try:
        with open(percorso_pdf, "rb") as f:
            if not f.read(5).startswith(b"%PDF-"):
                print(f"[STAMPA] Il file non è un PDF valido: {percorso_pdf}")
                return False
        nome_reale = risolvi_nome_stampante(is_ldv=is_ldv)
        print(f"[STAMPA] Invio {os.path.basename(percorso_pdf)} (is_ldv={is_ldv}) a '{nome_reale}'...")
        cmd = [SUMATRA_PATH, "-print-to", nome_reale]
        if is_ldv:
            cmd.extend(["-print-settings", "noscale,portrait"])
        cmd.extend(["-silent", percorso_pdf])
        risultato = subprocess.run(cmd, check=False, timeout=60)
        if risultato.returncode != 0:
            print(f"[STAMPA] SumatraPDF ha restituito codice {risultato.returncode}.")
            return False
        print("[STAMPA] Comando di stampa inviato correttamente (non equivale a conferma fisica di stampa).")
        return True
    except Exception as e:
        print(f"[STAMPA] Errore invio alla stampante: {e}")
        return False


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
    """Scarica tutti gli ordini Shopify disponibili tramite paginazione cursor-based."""
    token = get_shopify_token()
    headers = {"X-Shopify-Access-Token": token}
    url = f"{BASE_SHOPIFY}/admin/api/2025-01/orders.json?status=any&limit=250"
    ordini = []
    visti = set()
    pagine = 0

    while url:
        pagine += 1
        if pagine > 1000:
            raise RuntimeError("Interrotta paginazione Shopify: superato il limite di sicurezza.")
        r = requests.get(url, headers=headers, timeout=30)
        r.raise_for_status()
        for ordine in r.json().get("orders", []):
            oid = str(ordine.get("id") or "")
            if oid and oid not in visti:
                visti.add(oid)
                ordini.append(ordine)
        # Shopify restituisce il cursore della pagina successiva nell'header Link.
        url = r.links.get("next", {}).get("url")

    print(f"[SHOPIFY] Scaricati {len(ordini)} ordini in {pagine} pagina/e.")
    return ordini


def evadi_ordine_shopify(oid_num, tracking="", corriere=""):
    if not oid_num:
        return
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
    stampa_pdf(pdf_path, is_ldv=False)


def stampa_ddt_tiktok_seller(page, context, cid):
    ddt_pdf = os.path.join(ARCHIVE_DIR, f"ddt_tt_{cid}.pdf")
    if not os.path.exists(ddt_pdf):
        try:
            page.goto("https://seller-it.tiktok.com/order?selected_sort=6&tab=all", wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(4000)
        except Exception as e:
            print(f"[TIKTOK SELLER] Errore apertura pagina ordini: {e}")
            return

        if "login" in page.url.lower():
            mostra_popup("TikTok Seller disconnesso: effettua il login nel profilo Chrome del runner!")
            return

        search_inp = page.locator('input[placeholder*="Cerca ID ordine"], input[placeholder*="Cerca"]').first
        if search_inp.count() > 0:
            try:
                search_inp.fill(str(cid))
                search_inp.press("Enter")
                page.wait_for_timeout(3500)
            except Exception as e:
                print(f"[TIKTOK SELLER] Errore ricerca ordine {cid}: {e}")

        voce_stampa = page.locator(':text("Stampa documenti"), :text("Stampa il documento")').first
        pannelli_ordine = page.locator(f'div[data-log_main_order_id="{cid}"]')

        for idx_p in range(pannelli_ordine.count()):
            pan = pannelli_ordine.nth(idx_p)
            try:
                page.evaluate(
                    """(el) => {
                        el.style.display = 'block';
                        const btns = el.querySelectorAll('button, [role="button"], span, div');
                        if (btns.length > 0) {
                            const last = btns[btns.length - 1];
                            last.dispatchEvent(new MouseEvent('mouseenter', { bubbles: true }));
                            last.dispatchEvent(new MouseEvent('mouseover', { bubbles: true }));
                            last.click();
                        }
                    }""",
                    pan.element_handle(),
                )
                page.wait_for_timeout(1200)
            except Exception:
                pass

            voce_stampa = page.locator(':text("Stampa documenti"), :text("Stampa il documento")').first
            if voce_stampa.count() > 0:
                break

            if pan.is_visible():
                figli = pan.locator('button, [role="button"], span, svg')
                for idx_f in range(figli.count() - 1, -1, -1):
                    el_f = figli.nth(idx_f)
                    try:
                        el_f.hover(force=True)
                        page.wait_for_timeout(400)
                        el_f.click(force=True)
                        page.wait_for_timeout(900)
                        voce_stampa = page.locator(':text("Stampa documenti"), :text("Stampa il documento")').first
                        if voce_stampa.count() > 0:
                            break
                    except Exception:
                        continue
            if voce_stampa.count() > 0:
                break

        if voce_stampa.count() == 0:
            print(f"[TIKTOK SELLER] Apro pagina dettaglio ordine {cid} per stampare la bolla...")
            try:
                page.goto(f"https://seller-it.tiktok.com/order/detail?order_no={cid}", wait_until="domcontentloaded", timeout=25000)
                page.wait_for_timeout(3500)
                voce_stampa = page.locator(':text("Stampa documenti"), :text("Stampa il documento"), button:has-text("Stampa")').first
                if voce_stampa.count() == 0:
                    more_btn = page.locator('button:has-text("..."), button:has-text("Altro"), [aria-label*="more" i]').last
                    if more_btn.count() > 0:
                        more_btn.click(force=True)
                        page.wait_for_timeout(1200)
                        voce_stampa = page.locator(':text("Stampa documenti"), :text("Stampa il documento")').first
            except Exception as e:
                print(f"[TIKTOK SELLER] Errore apertura dettaglio {cid}: {e}")

        if voce_stampa.count() > 0:
            print("[TIKTOK SELLER] Voce 'Stampa documenti' trovata! Clic...")
            voce_stampa.click(force=True)
            page.wait_for_timeout(2000)

            modal = page.locator('div[role="dialog"], div:has-text("Stampa il documento")').last
            chk_bolla = modal.locator('input[type="checkbox"]').first
            if chk_bolla.count() > 0 and not chk_bolla.is_checked():
                try:
                    chk_bolla.check(force=True)
                except Exception:
                    pass

            btn_stampa = modal.locator('button:has-text("Stampa")').last
            if btn_stampa.count() == 0:
                btn_stampa = page.locator('button:has-text("Stampa"):visible').last

            try:
                with context.expect_page(timeout=15000) as nuova_pag_info:
                    btn_stampa.click(force=True)
                pdf_page = nuova_pag_info.value
                pdf_page.wait_for_load_state("domcontentloaded", timeout=15000)
                page.wait_for_timeout(2000)
                resp = context.request.get(pdf_page.url)
                if resp.status == 200:
                    with open(ddt_pdf, "wb") as f:
                        f.write(resp.body())
                    print(f"[TIKTOK SELLER] Bolla salvata: {ddt_pdf}")
                pdf_page.close()
            except Exception as e:
                print(f"[TIKTOK SELLER] Errore cattura PDF Bolla {cid}: {e}")
        else:
            print(f"[TIKTOK SELLER] Voce 'Stampa documenti' non trovata nemmeno nel dettaglio di {cid}")

    if os.path.exists(ddt_pdf):
        stampa_pdf(ddt_pdf, is_ldv=False)


def gestisci_2fa_email(page):
    print("[2FA] Rilevata verifica 2FA su Spedisci.online. Attesa inserimento o lettura email...")
    if EMAIL_USER and EMAIL_APP_PASSWORD:
        for _ in range(12):
            page.wait_for_timeout(5000)
            if "/two-factor" not in page.url:
                return True
            try:
                mail = imaplib.IMAP4_SSL(EMAIL_IMAP_SERVER)
                mail.login(EMAIL_USER, EMAIL_APP_PASSWORD)
                mail.select("inbox")
                _, data = mail.search(None, '(UNSEEN SUBJECT "codice")')
                ids = data[0].split()
                if ids:
                    _, msg_data = mail.fetch(ids[-1], "(RFC822)")
                    raw = email.message_from_bytes(msg_data[0][1])
                    corpo = str(raw)
                    m = re.search(r"\b(\d{6})\b", corpo)
                    if m:
                        codice = m.group(1)
                        inp = page.locator('input[type="text"], input[type="number"], input[name*="code"]').first
                        if inp.count() > 0:
                            inp.fill(codice)
                            page.locator('button[type="submit"]').first.click()
                            page.wait_for_timeout(4000)
                            mail.logout()
                            return "/two-factor" not in page.url
                mail.logout()
            except Exception:
                pass
    else:
        mostra_popup("Inserisci il codice 2FA di Spedisci.online nella finestra di Chrome entro 60 secondi!")
        for _ in range(12):
            page.wait_for_timeout(5000)
            if "/two-factor" not in page.url:
                return True
    return "/two-factor" not in page.url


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


def importa_ordini_spedisci(page, canale="shopify"):
    oggi = datetime.now()
    # TikTok "Da spedire" è la fonte degli ordini ancora da evadere.
    # La finestra più ampia evita di perdere ordini pendenti più vecchi di 3 giorni.
    giorni_importazione = 90 if canale.lower() == "tiktok" else 3
    data_inizio = oggi - timedelta(days=giorni_importazione)
    range_str = f"{data_inizio.strftime('%d/%m/%Y')} - {oggi.strftime('%d/%m/%Y')}"

    try:
        inp_data = page.locator('input#import_dateFrom, input[name*="import_date"]').first
        if inp_data.count() == 0:
            inp_data = page.locator('input[value*=" - "], input[placeholder*="/"]').first

        if inp_data.count() > 0:
            inp_data.click(force=True)
            page.wait_for_timeout(400)
            inp_data.fill(range_str)
            inp_data.press("Tab")
            page.wait_for_timeout(400)
            btn_apply = page.locator('.daterangepicker:visible button.applyBtn, .daterangepicker:visible button:has-text("Applica"), .daterangepicker:visible button:has-text("Apply")').first
            if btn_apply.count() > 0:
                btn_apply.click(force=True)
                page.wait_for_timeout(400)

        btn_imp = page.locator('button:has-text("Importa"), a:has-text("Importa"), input[value="Importa"]').first
        if btn_imp.count() > 0:
            print(f"[IMPORTA {canale.upper()}] Avvio importazione ordini ({range_str})...")
            btn_imp.click(force=True)
            page.wait_for_timeout(6000)
            try:
                page.wait_for_load_state("networkidle", timeout=15000)
            except Exception:
                pass
            print(f"[IMPORTA {canale.upper()}] Importazione completata.")
    except Exception as e:
        print(f"[IMPORTA {canale.upper()}] Avviso importazione: {e}")


def imposta_vista_tabella_spedisci(page):
    sel_len = page.locator('select[name*="length"], .dataTables_length select').first
    if sel_len.count() > 0:
        try:
            sel_len.select_option("100")
            page.wait_for_timeout(2500)
        except Exception:
            pass


def clicca_spedisci_selezionati(page, num_ordini=1):
    btn = page.locator('button:has-text("Spedisci selezionati"), a:has-text("Spedisci selezionati")').first
    if btn.count() > 0:
        attesa_ms = max(10000, num_ordini * 5000)
        print(f"[SPEDISCI] Clic su 'Spedisci selezionati' per {num_ordini} ordini (attesa {attesa_ms // 1000}s)...")
        btn.click()
        page.wait_for_timeout(attesa_ms)
        try:
            page.wait_for_load_state("networkidle", timeout=12000)
        except Exception:
            pass


def verifica_tiktok_spedito(page, cid, tentativi=5, attesa_ms=4000):
    """Conferma lato Seller Center che TikTok abbia ricevuto tracking/spedizione."""
    stati_ok = {"Spediti", "In attesa di ritiro"}
    for tentativo in range(1, tentativi + 1):
        ordini, lettura_ok = leggi_ordini_tiktok_seller(page, con_esito=True)
        if lettura_ok:
            ordine = next((o for o in ordini if str(o.get("id")) == str(cid)), None)
            if ordine and ordine.get("stato_tiktok") in stati_ok and ordine.get("evaso"):
                print(f"[TIKTOK] Ordine {cid} confermato come {ordine.get('stato_tiktok')} (tracking: {ordine.get('tracking') or 'non esposto nella riga'}).")
                return True
            if ordine:
                print(f"[TIKTOK] Verifica {tentativo}/{tentativi} per {cid}: stato ancora {ordine.get('stato_tiktok')}.")
            else:
                print(f"[TIKTOK] Verifica {tentativo}/{tentativi} per {cid}: ordine non trovato nelle schede operative.")
        else:
            print(f"[TIKTOK] Verifica {tentativo}/{tentativi} per {cid}: lettura Seller Center incompleta.")
        if tentativo < tentativi:
            page.wait_for_timeout(attesa_ms)
    print(f"[TIKTOK] ATTENZIONE: TikTok non ha confermato la spedizione dell'ordine {cid}. Non verrà ristampata né creata una nuova spedizione automaticamente.")
    return False


def estrai_dati_riga_tiktok(row):
    txt = row.inner_text().strip()
    if not txt or "nessun dato" in txt.lower() or "caricamento" in txt.lower():
        return None

    m_id = re.search(r"\b(\d{14,22})\b", txt)
    if not m_id:
        return None
    cid = m_id.group(1)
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

    trk, corr = "", ""
    if tds.count() >= 7:
        cella_sped = tds.nth(6).inner_text().strip()
        if "nessuna spedizione" not in cella_sped.lower():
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

    nessuna_sped = "nessuna spedizione" in txt_low
    ldv_esiste = os.path.exists(os.path.join(ARCHIVE_DIR, f"ldv_{cid}.pdf"))
    evaso = (not nessuna_sped) and (bool(trk) or ldv_esiste)

    return {
        "id": cid,
        "canale": "TikTok",
        "cliente": cliente or "Cliente TikTok",
        "data": data_ord,
        "totale": "",
        "evaso": evaso,
        "ldv_creata": evaso,
        "da_spedire": nessuna_sped or not evaso,
        "tracking": trk,
        "corriere": corr,
    }


def scarica_ldv_da_shippings(page, context, cid, cognome="", percorso_destinazione=None):
    ldv_path = percorso_destinazione or os.path.join(ARCHIVE_DIR, f"ldv_{cid}.pdf")
    imposta_vista_tabella_spedisci(page)
    righe = page.locator("table tbody tr")

    for idx in range(righe.count()):
        r_el = righe.nth(idx)
        r_txt = r_el.inner_text()

        match_id = re.search(rf"(?:^|\D|#){re.escape(str(cid))}(?:\D|$)", r_txt)

        # Mai associare una LDV tramite cognome: può appartenere a un altro ordine.
        if match_id:
            trk = ""
            tds = r_el.locator("td")
            if tds.count() >= 2:
                col_sped = tds.nth(1).inner_text().strip()
                m_col = re.search(r"\b([A-Z0-9]{8,25})\b", col_sped)
                if m_col and m_col.group(1) != str(cid):
                    trk = m_col.group(1)
            if not trk:
                m = re.search(r"\b([A-Z0-9]{10,25})\b", r_txt)
                if m and m.group(1) != str(cid):
                    trk = m.group(1)

            corr = ""
            for c_name in CORRIERI_NOTI:
                if c_name.lower() in r_txt.lower():
                    corr = c_name
                    break

            salva_tracking_locale(cid, trk, corr)
            print(f"[SHIPPINGS] Trovato ordine {cid} (Tracking: {trk}) -> Spunto riga e premo 'Stampa PDF'...")

            tutte_spunte = page.locator('table tbody input[type="checkbox"]:checked')
            for c_i in range(tutte_spunte.count()):
                try:
                    tutte_spunte.nth(c_i).uncheck()
                except Exception:
                    pass

            chk = r_el.locator('input[type="checkbox"]').first
            if chk.count() > 0:
                chk.check()
                page.wait_for_timeout(500)

                btn_stampa_pdf = page.locator('button:has-text("Stampa PDF"), a:has-text("Stampa PDF")').first
                if btn_stampa_pdf.count() > 0:
                    try:
                        with context.expect_page(timeout=8000) as nuova_pag_info:
                            btn_stampa_pdf.click()
                        pdf_page = nuova_pag_info.value
                        pdf_page.wait_for_load_state("domcontentloaded", timeout=15000)
                        page.wait_for_timeout(1500)
                        resp = context.request.get(pdf_page.url)
                        if resp.status == 200:
                            with open(ldv_path, "wb") as f:
                                f.write(resp.body())
                        pdf_page.close()
                        chk.uncheck()
                        if os.path.exists(ldv_path):
                            return True
                    except Exception:
                        pass

                    if not os.path.exists(ldv_path):
                        try:
                            with page.expect_download(timeout=8000) as dl_info:
                                btn_stampa_pdf.click()
                            dl_info.value.save_as(ldv_path)
                            chk.uncheck()
                            return True
                        except Exception as e:
                            print(f"[SHIPPINGS] Errore download PDF da 'Stampa PDF' per {cid}: {e}")

                try:
                    chk.uncheck()
                except Exception:
                    pass

            btn_azione = r_el.locator('td:last-child a, td:last-child button').first
            if btn_azione.count() > 0:
                try:
                    with context.expect_page(timeout=8000) as nuova_pag_info:
                        btn_azione.click()
                    pdf_page = nuova_pag_info.value
                    pdf_page.wait_for_load_state("domcontentloaded", timeout=15000)
                    page.wait_for_timeout(1500)
                    resp = context.request.get(pdf_page.url)
                    if resp.status == 200:
                        with open(ldv_path, "wb") as f:
                            f.write(resp.body())
                    pdf_page.close()
                    if os.path.exists(ldv_path):
                        return True
                except Exception:
                    href = btn_azione.get_attribute("href")
                    if href and href != "#":
                        full_url = href if href.startswith("http") else f"{BASE_SPEDISCI}{href}"
                        resp = context.request.get(full_url)
                        if resp.status == 200:
                            with open(ldv_path, "wb") as f:
                                f.write(resp.body())
                            return True
    return False


def leggi_ordini_tiktok_seller(page, con_esito=False):
    """Legge solo le schede operative TikTok Seller: Da spedire e Spediti.

    Da spedire = non evaso. Spediti = già evaso lato venditore, anche se
    il corriere deve ancora ritirare il pacco. Completati non viene letto.
    con_esito=True restituisce anche la conferma che entrambe le schede
    sono state raggiunte correttamente. Una scheda vuota è una lettura valida.
    """
    ordini = {}
    schede = [
        # Non applicare order_status[]=1: TikTok filtrava la scheda e restituiva
        # solo una parte degli ordini. La classificazione viene fatta riga per riga.
        ("to_ship", "Da spedire", "https://seller-it.tiktok.com/order?selected_sort=1&tab=to_ship", False),
        ("shipped", "Spediti", "https://seller-it.tiktok.com/order?selected_sort=6&tab=shipped", True),
    ]
    schede_lette = 0

    for tab, stato_label, url, gia_evaso in schede:
        try:
            print(f"[TIKTOK SELLER] Lettura scheda: {stato_label}")
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(3500)
            if "login" in page.url.lower():
                raise RuntimeError("sessione Seller Center non autenticata")
            if "seller-it.tiktok.com/order" not in page.url.lower():
                raise RuntimeError(f"URL inatteso: {page.url}")

            schede_lette += 1
            firme_pagina = set()
            for numero_pagina in range(1, 61):
                page.wait_for_timeout(1200)
                # TikTok usa righe HTML <tr> nella tabella ordini; fallback a
                # role=row per eventuali variazioni del markup React.
                righe = page.locator("tr:visible")
                if righe.count() == 0:
                    righe = page.locator('[role="row"]:visible')
                trovati_pagina = set()
                for idx in range(righe.count()):
                    riga = righe.nth(idx)
                    try:
                        if not riga.is_visible():
                            continue
                        testo = riga.inner_text().strip()
                    except Exception:
                        continue
                    match = re.search(r"\b(57\d{12,20})\b", testo)
                    if not match:
                        continue
                    cid = match.group(1)
                    trovati_pagina.add(cid)
                    linee = [x.strip() for x in testo.split("\n") if x.strip()]
                    data_match = re.search(r"\b\d{2}/\d{2}/\d{4}(?:\s+\d{2}:\d{2})?\b", testo)
                    totale_match = re.search(r"\d+[.,]\d{2}\s*€", testo)
                    trk = ""
                    for candidato in re.findall(r"\b[A-Z0-9]{8,25}\b", testo):
                        if candidato != cid and not re.fullmatch(r"\d{8,}", candidato):
                            trk = candidato
                            break
                    # Il campo Cliente non deve mai ricevere il numero ordine.
                    # TikTok può mostrare l'ID nella stessa riga/cella del nominativo:
                    # scartiamo quindi codici numerici e righe che contengono l'ID.
                    cliente = "Cliente TikTok"
                    candidati_cliente = []
                    for linea in linee:
                        pulita = re.sub(r"^(cliente|acquirente|buyer)\s*[:：-]\s*", "", linea, flags=re.I).strip()
                        normalizzata = re.sub(r"[#\s]", "", pulita)
                        if not pulita or normalizzata == cid:
                            continue
                        if re.search(r"\b57\d{12,20}\b|\d{8,}", pulita):
                            continue
                        if re.search(r"\d{2}/\d{2}/\d{4}|\d+[.,]\d{2}\s*€", pulita):
                            continue
                        if pulita.lower() in ("live", "1 articolo", "2 articoli", "cliente", "acquirente", "buyer"):
                            continue
                        if any(p in pulita.lower() for p in ("articol", "in transito", "completato", "attesa di spedizione", "nessuna spedizione", "da spedire", "spediti")):
                            continue
                        # Un nominativo deve contenere lettere; esclude numeri ordine
                        # e valori tecnici, mantenendo anche nomi parzialmente oscurati.
                        if len(pulita) >= 2 and re.search(r"[A-Za-zÀ-ÖØ-öø-ÿ*•]", pulita):
                            candidati_cliente.append(pulita)
                    if candidati_cliente:
                        # Preferisce il nominativo più corto e pulito rispetto
                        # a descrizioni prodotto o testi composti della riga.
                        cliente = min(candidati_cliente, key=lambda x: (len(x.split()) > 4, len(x)))
                    if trk:
                        salva_tracking_locale(cid, trk, "")
                    trk_locale, corr_locale = leggi_tracking_locale(cid)
                    trk = trk or trk_locale

                    # La scheda "Da spedire" di TikTok contiene anche ordini
                    # "In attesa di ritiro": sono già stati affidati al flusso
                    # logistico e NON devono generare una nuova LDV.
                    testo_lower = testo.lower()
                    if "in attesa di spedizione" in testo_lower:
                        stato_riga = "Da spedire"
                        da_spedire_effettivo = True
                        evaso_effettivo = False
                    elif "in attesa di ritiro" in testo_lower:
                        stato_riga = "In attesa di ritiro"
                        da_spedire_effettivo = False
                        evaso_effettivo = True
                    elif gia_evaso:
                        stato_riga = "Spediti"
                        da_spedire_effettivo = False
                        evaso_effettivo = True
                    else:
                        # Stato non riconosciuto: scelta prudenziale, mai evadere.
                        stato_riga = "Non verificato"
                        da_spedire_effettivo = False
                        evaso_effettivo = False

                    ordini[cid] = {
                        "id": cid, "canale": "TikTok", "cliente": cliente,
                        "data": data_match.group(0) if data_match else stato_label,
                        "totale": totale_match.group(0) if totale_match else "",
                        "evaso": evaso_effettivo, "ldv_creata": evaso_effettivo,
                        "da_spedire": da_spedire_effettivo, "stato_tiktok": stato_riga,
                        "fonte_stato": "TikTok Seller", "tracking": trk,
                        "corriere": corr_locale,
                    }
                firma = tuple(sorted(trovati_pagina))
                if not firma or firma in firme_pagina:
                    break
                firme_pagina.add(firma)
                prossimo = page.locator(
                    'button[aria-label*="next" i], button[title*="next" i], '
                    'button[aria-label*="successiva" i], button[title*="successiva" i], '
                    'a[aria-label*="next" i], a[aria-label*="successiva" i]'
                ).last
                if prossimo.count() == 0:
                    prossimo = page.get_by_role("button", name=re.compile(r"^(>|›|»|→|Avanti|Next)$", re.I)).last
                if prossimo.count() == 0:
                    break
                try:
                    if prossimo.is_disabled() or prossimo.get_attribute("aria-disabled") == "true":
                        break
                    prossimo.click(timeout=4000)
                    page.wait_for_timeout(1400)
                except Exception:
                    break
            conteggi_scheda = [o for o in ordini.values() if o.get("fonte_stato") == "TikTok Seller"]
            print(f"[TIKTOK SELLER] {stato_label}: pagina letta; totale ordini TikTok acquisiti finora {len(conteggi_scheda)}.")
        except Exception as e:
            print(f"[TIKTOK SELLER] Errore nella scheda {stato_label}: {e}")

    esito_ok = schede_lette == len(schede)
    if not esito_ok:
        print(f"[TIKTOK SELLER] Lettura INCOMPLETA: {schede_lette}/{len(schede)} schede verificate. Stati precedenti protetti.")
    risultato = list(ordini.values())
    return (risultato, esito_ok) if con_esito else risultato


def elabora_spedizioni(orders_shopify, target_singolo=None, is_ristampa=False, tipo_stampa="tutto"):
    if isinstance(target_singolo, dict) and (target_singolo.get("financial_status") == "refunded" or target_singolo.get("cancelled_at")):
        print("[SHOPIFY] Ordine rimborsato o annullato: nessuna evasione avviata.")
        return []

    tiktok_elaborati = []
    shopify_elaborati = []

    if os.path.exists(PROFILE_DIR):
        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                PROFILE_DIR,
                channel="chrome",
                headless=False,
                args=["--disable-gpu", "--no-sandbox", "--disable-dev-shm-usage"],
            )
            page = context.pages[0] if context.pages else context.new_page()

            # --- 1. LATO SHOPIFY (/shopify) ---
            if not target_singolo or isinstance(target_singolo, dict):
                if tipo_stampa == "bolla" and isinstance(target_singolo, dict):
                    shopify_elaborati.append(target_singolo)
                else:
                    page.goto(f"{BASE_SPEDISCI}/shopify", wait_until="networkidle")
                    page.wait_for_timeout(3000)

                    if assicura_login_spedisci(page):
                        if "/shopify" not in page.url:
                            page.goto(f"{BASE_SPEDISCI}/shopify", wait_until="networkidle")
                            page.wait_for_timeout(3000)

                        if not is_ristampa:
                            importa_ordini_spedisci(page, "shopify")

                        imposta_vista_tabella_spedisci(page)
                        righe_shop = page.locator("table tbody tr")
                        spuntati = 0
                        cids_da_spedire = set()

                        for idx in range(righe_shop.count()):
                            riga = righe_shop.nth(idx)
                            r_txt = riga.inner_text()
                            m_id = re.search(r"#(\d+)", r_txt)
                            if not m_id:
                                continue
                            cid = m_id.group(1)

                            if isinstance(target_singolo, dict):
                                target_cid = target_singolo.get("name", "").replace("#", "").strip()
                                if cid != target_cid:
                                    continue

                            if "nessuna spedizione" in r_txt.lower() and not is_ristampa:
                                chk = riga.locator('input[type="checkbox"]').first
                                if chk.count() > 0 and chk.is_enabled():
                                    chk.check()
                                    spuntati += 1
                                    cids_da_spedire.add(cid)
                            elif isinstance(target_singolo, dict):
                                print(f"[SHOPIFY] Ristampa ({tipo_stampa}) richiesta per #{cid}.")
                                cids_da_spedire.add(cid)

                        if isinstance(target_singolo, dict) and not cids_da_spedire:
                            cids_da_spedire.add(target_singolo.get("name", "").replace("#", "").strip())

                        print(f"[SHOPIFY] Ordini selezionati per elaborazione/ristampa: {list(cids_da_spedire)}")

                        if spuntati > 0:
                            clicca_spedisci_selezionati(page, spuntati)

                        for o in orders_shopify:
                            cid = o.get("name", "").replace("#", "").strip()
                            if cid in cids_da_spedire:
                                shopify_elaborati.append(o)

                        if shopify_elaborati and tipo_stampa in ("tutto", "ldv"):
                            page.goto(f"{BASE_SPEDISCI}/shippings", wait_until="networkidle")
                            page.wait_for_timeout(3000)
                            for o in shopify_elaborati:
                                cid = o.get("name", "").replace("#", "").strip()
                                c = o.get("shipping_address") or o.get("billing_address") or {}
                                cognome = c.get("last_name", "")
                                ldv_p = os.path.join(ARCHIVE_DIR, f"ldv_{cid}.pdf")
                                if not os.path.exists(ldv_p):
                                    scarica_ldv_da_shippings(page, context, cid, cognome)

            # --- 2. LATO TIKTOK (/tiktok) ---
            if not target_singolo or isinstance(target_singolo, str):
                if tipo_stampa == "bolla" and isinstance(target_singolo, str):
                    print(f"[TIKTOK] Stampa SOLO BOLLA richiesta per #{target_singolo}...")
                    stampa_ddt_tiktok_seller(page, context, target_singolo)
                    tiktok_elaborati.append({"id": target_singolo, "cliente": ""})
                else:
                    # TikTok Seller decide quali ordini sono ancora da evadere.
                    # Non elaborare in blocco righe Spedisci Online non confermate da "Da spedire".
                    ord_seller, seller_lettura_ok = leggi_ordini_tiktok_seller(page, con_esito=True)
                    ids_da_spedire_seller = {str(o["id"]) for o in ord_seller if o.get("stato_tiktok") == "Da spedire" and o.get("da_spedire") is True}

                    if isinstance(target_singolo, str) and not is_ristampa and (not seller_lettura_ok or target_singolo not in ids_da_spedire_seller):
                        motivo = "lettura TikTok Seller incompleta" if not seller_lettura_ok else "ordine non presente nella scheda 'Da spedire'"
                        print(f"[TIKTOK] Ordine {target_singolo}: {motivo}. Evasione bloccata.")
                        mostra_popup(f"Ordine TikTok {target_singolo}: {motivo}. Nessuna evasione avviata.")
                        context.close()
                        return []

                    page.goto(f"{BASE_SPEDISCI}/tiktok", wait_until="networkidle")
                    page.wait_for_timeout(3000)

                    if assicura_login_spedisci(page):
                        if "/tiktok" not in page.url:
                            page.goto(f"{BASE_SPEDISCI}/tiktok", wait_until="networkidle")
                            page.wait_for_timeout(3000)

                        if not is_ristampa:
                            importa_ordini_spedisci(page, "tiktok")

                        imposta_vista_tabella_spedisci(page)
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

                            if isinstance(target_singolo, str):
                                if info["id"] != target_singolo:
                                    continue
                                if info["da_spedire"] and not is_ristampa:
                                    chk = r_el.locator('input[type="checkbox"]').first
                                    if chk.count() > 0 and chk.is_enabled():
                                        chk.check()
                                        spuntati_tt += 1
                                da_spedire_tt.append(info)
                            else:
                                if info["da_spedire"] and info["id"] in ids_da_spedire_seller:
                                    chk = r_el.locator('input[type="checkbox"]').first
                                    if chk.count() > 0 and chk.is_enabled():
                                        chk.check()
                                        spuntati_tt += 1
                                        da_spedire_tt.append(info)

                        if isinstance(target_singolo, str) and not da_spedire_tt:
                            da_spedire_tt.append({"id": target_singolo, "cliente": ""})

                        print(f"[TIKTOK] Ordini selezionati per elaborazione/ristampa ({tipo_stampa}): {[x['id'] for x in da_spedire_tt]}")
                        if not is_ristampa and not ids_da_spedire_seller:
                            print("[TIKTOK] Nessun ordine confermato nella scheda Seller 'Da spedire': nessuna evasione automatica.")

                        if spuntati_tt > 0:
                            clicca_spedisci_selezionati(page, spuntati_tt)

                        if da_spedire_tt:
                            if tipo_stampa in ("tutto", "ldv"):
                                page.goto(f"{BASE_SPEDISCI}/shippings", wait_until="networkidle")
                                page.wait_for_timeout(3000)
                            for info in da_spedire_tt:
                                cid = info["id"]
                                # Le ristampe non devono avviare né verificare una nuova evasione.
                                if not is_ristampa:
                                    if not verifica_tiktok_spedito(page, cid):
                                        info["evaso"] = False
                                        info["stato_evasione"] = "Da verificare: TikTok non ha confermato il tracking"
                                        continue
                                    info["evaso"] = True
                                    info["stato_evasione"] = "Confermato da TikTok"

                                if tipo_stampa in ("tutto", "ldv"):
                                    page.goto(f"{BASE_SPEDISCI}/shippings", wait_until="networkidle")
                                    page.wait_for_timeout(2000)
                                    # Scarica prima su un file temporaneo: una LDV precedente resta intatta
                                    # se il nuovo download fallisce.
                                    ldv_p = os.path.join(ARCHIVE_DIR, f"ldv_{cid}.pdf")
                                    ldv_tmp = os.path.join(ARCHIVE_DIR, f"ldv_{cid}.tmp.pdf")
                                    if os.path.exists(ldv_tmp):
                                        os.remove(ldv_tmp)
                                    scaricata = scarica_ldv_da_shippings(page, context, cid, percorso_destinazione=ldv_tmp)
                                    pdf_valido = False
                                    if scaricata and os.path.exists(ldv_tmp) and os.path.getsize(ldv_tmp) > 500:
                                        with open(ldv_tmp, "rb") as f:
                                            pdf_valido = f.read(5).startswith(b"%PDF-")
                                    if pdf_valido:
                                        os.replace(ldv_tmp, ldv_p)
                                        info["ldv_scaricata"] = True
                                        info["stampa_inviata"] = stampa_pdf(ldv_p, is_ldv=True)
                                    else:
                                        if os.path.exists(ldv_tmp):
                                            os.remove(ldv_tmp)
                                        info["ldv_scaricata"] = False
                                        info["stampa_inviata"] = False
                                        print(f"[TIKTOK] LDV non valida/non scaricata per {cid}: stampa saltata.")
                                if tipo_stampa in ("tutto", "bolla"):
                                    stampa_ddt_tiktok_seller(page, context, cid)
                                tiktok_elaborati.append(info)

            context.close()

    for o in shopify_elaborati:
        cid = o.get("name", "").replace("#", "").strip()
        if tipo_stampa in ("tutto", "ldv"):
            ldv_path = os.path.join(ARCHIVE_DIR, f"ldv_{cid}.pdf")
            stampa_pdf(ldv_path, is_ldv=True)
        if tipo_stampa in ("tutto", "bolla"):
            crea_e_stampa_ddt_shopify(o, cid)
        if not is_ristampa and tipo_stampa == "tutto":
            trk, corr = leggi_tracking_locale(cid)
            evadi_ordine_shopify(o["id"], trk, corr)

    return tiktok_elaborati


def sincronizza_dashboard_web(orders_shopify):
    if not GITHUB_TOKEN:
        return

    lista_tt = []
    visti_tt = set()
    ids_non_evasi_shopify = set()
    lettura_seller_ok = False

    try:
        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                PROFILE_DIR,
                channel="chrome",
                headless=False,
                args=["--disable-gpu", "--no-sandbox", "--disable-dev-shm-usage"],
            )
            page = context.pages[0] if context.pages else context.new_page()

            ord_seller_list, lettura_seller_ok = leggi_ordini_tiktok_seller(page, con_esito=True)
            for ord_seller in ord_seller_list:
                if ord_seller["id"] not in visti_tt:
                    visti_tt.add(ord_seller["id"])
                    lista_tt.append(ord_seller)

            page.goto(f"{BASE_SPEDISCI}/tiktok", wait_until="networkidle")
            page.wait_for_timeout(3000)

            if assicura_login_spedisci(page):
                if "/tiktok" not in page.url:
                    page.goto(f"{BASE_SPEDISCI}/tiktok", wait_until="networkidle")
                    page.wait_for_timeout(3000)
                importa_ordini_spedisci(page, "tiktok")
                imposta_vista_tabella_spedisci(page)
                # Spedisci Online può aiutare a recuperare tracking e LDV,
                # ma non è una fonte attendibile per lo stato operativo TikTok.
                # Gli ordini TikTok presenti solo qui non vengono aggiunti alla dashboard.

            page.goto(f"{BASE_SPEDISCI}/shopify", wait_until="networkidle")
            page.wait_for_timeout(3000)
            if assicura_login_spedisci(page):
                if "/shopify" not in page.url:
                    page.goto(f"{BASE_SPEDISCI}/shopify", wait_until="networkidle")
                    page.wait_for_timeout(3000)
                importa_ordini_spedisci(page, "shopify")
                imposta_vista_tabella_spedisci(page)
                righe_sp = page.locator("table tbody tr")
                for idx in range(righe_sp.count()):
                    r_txt = righe_sp.nth(idx).inner_text()
                    m_id = re.search(r"#(\d+)", r_txt)
                    if m_id and "nessuna spedizione" in r_txt.lower():
                        ids_non_evasi_shopify.add(m_id.group(1))

            context.close()
    except Exception as e:
        print(f"[SYNC] Errore sincronizzazione browser: {e}")

    lista_shop = []
    for o in orders_shopify:
        if o.get("cancelled_at"):
            continue
        cid = o.get("name", "").replace("#", "").strip()
        c = o.get("shipping_address") or o.get("billing_address") or {}
        nome = f"{c.get('first_name', '')} {c.get('last_name', '')}".strip() or "Cliente Shopify"
        trk, corr = leggi_tracking_locale(cid)
        if not trk and o.get("fulfillments"):
            f0 = o["fulfillments"][-1]
            trk = f0.get("tracking_number") or ""
            corr = f0.get("tracking_company") or corr
        ldv_ok = os.path.exists(os.path.join(ARCHIVE_DIR, f"ldv_{cid}.pdf"))
        da_spedire_shop = cid in ids_non_evasi_shopify
        evaso_shop = (not da_spedire_shop) and (o.get("fulfillment_status") == "fulfilled" or ldv_ok or bool(trk))
        lista_shop.append({
            "id": cid,
            "canale": "Shopify",
            "cliente": nome,
            "data": (o.get("created_at") or "")[:10],
            "totale": f"{o.get('total_price', '')} {o.get('currency', 'EUR')}".strip(),
            "ldv_creata": evaso_shop,
            "evaso": evaso_shop,
            "rimborsato": o.get("financial_status") == "refunded",
            "stato_pagamento": o.get("financial_status") or "",
            "tracking": trk,
            "corriere": corr,
        })

    headers = {"Authorization": f"Bearer {GITHUB_TOKEN}", "Accept": "application/vnd.github+json"}
    g = requests.get(GITHUB_API_URL, headers=headers, timeout=15)
    g.raise_for_status()
    dati_precedenti = g.json()
    sha = dati_precedenti.get("sha")
    ordini_precedenti = []
    try:
        contenuto_precedente = base64.b64decode(dati_precedenti.get("content", "")).decode("utf-8")
        ordini_precedenti = json.loads(contenuto_precedente).get("orders", [])
    except Exception as e:
        print(f"[SYNC] Impossibile leggere l'elenco precedente: {e}")

    # Mantieni lo stato storico se un ordine non compare nelle letture correnti.
    # Non significa "evaso" il semplice fatto che l'ID non sia presente in Spedisci Online.
    # Se entrambe le schede TikTok sono state lette correttamente, l'elenco
    # corrente Seller è la fonte completa: gli ordini non più in Da spedire o
    # Spediti (es. Completati) vengono esclusi, non mantenuti come residui.
    # Se la lettura fallisce, invece, conserviamo lo storico senza sovrascriverlo.
    tiktok_per_id = {}
    if not lettura_seller_ok:
        for o in ordini_precedenti:
            if str(o.get("canale", "")).lower() == "tiktok" and o.get("id"):
                oid = str(o.get("id"))
                tiktok_per_id[oid] = o

    # Solo una lettura riuscita di ENTRAMBE le schede Seller aggiorna lo stato.
    # Le righe di Spedisci Online non decidono mai se TikTok è da evadere.
    for ordine_tt in lista_tt:
        oid = str(ordine_tt.get("id"))
        precedente = tiktok_per_id.get(oid, {})
        if ordine_tt.get("fonte_stato") == "TikTok Seller" and lettura_seller_ok:
            stato_seller = str(ordine_tt.get("stato_tiktok", "")).lower()
            ordine_tt["stato_verifica"] = (
                "verificato" if stato_seller in ("da spedire", "in attesa di ritiro", "spediti")
                else "non_verificato"
            )
            if stato_seller == "da spedire":
                ordine_tt["evaso"] = False
                ordine_tt["ldv_creata"] = False
                ordine_tt["da_spedire"] = True
            elif stato_seller == "spediti":
                ordine_tt["evaso"] = True
                ordine_tt["ldv_creata"] = True
                ordine_tt["da_spedire"] = False
        else:
            # Lettura incompleta o ordine presente solo su Spedisci: conserva lo storico.
            if precedente:
                ordine_tt["evaso"] = bool(precedente.get("evaso", False))
                ordine_tt["ldv_creata"] = bool(precedente.get("ldv_creata", False))
                ordine_tt["da_spedire"] = bool(precedente.get("da_spedire", False))
                ordine_tt["stato_tiktok"] = precedente.get("stato_tiktok", "Non verificato")
            else:
                ordine_tt["evaso"] = False
                ordine_tt["ldv_creata"] = False
                ordine_tt["da_spedire"] = False
                ordine_tt["stato_tiktok"] = "Non verificato"
            ordine_tt["stato_verifica"] = "non_verificato"
        tiktok_per_id[oid] = ordine_tt

    lista_tt_completa = list(tiktok_per_id.values())
    tutti_ordini = lista_tt_completa + lista_shop

    def chiave_data_ordine(ordine):
        valore = str(ordine.get("data") or "")
        for formato in ("%Y-%m-%d", "%d/%m/%Y %H:%M", "%d/%m/%Y"):
            try:
                candidato = valore[:16] if formato == "%d/%m/%Y %H:%M" else valore[:10]
                return datetime.strptime(candidato, formato)
            except ValueError:
                continue
        return datetime.min

    # Un unico elenco misto Shopify + TikTok, dal più recente al meno recente.
    tutti_ordini.sort(key=chiave_data_ordine, reverse=True)

    content_b64 = base64.b64encode(
        json.dumps({"orders": tutti_ordini, "tiktok_seller_sync_ok": lettura_seller_ok}, ensure_ascii=False, indent=2).encode("utf-8")
    ).decode()
    payload = {
        "message": "Aggiornamento elenco ordini Shopify + TikTok",
        "content": content_b64,
        "sha": sha,
    }
    salva = requests.put(GITHUB_API_URL, headers=headers, json=payload, timeout=15)
    salva.raise_for_status()
    print(f"Elenco Shopify + TikTok aggiornato ({len(lista_tt)} letti ora, {len(lista_tt_completa)} TikTok totali, {len(lista_shop)} Shopify).")


if __name__ == "__main__":
    arg_raw = sys.argv[1].strip() if len(sys.argv) > 1 else ""
    comando = arg_raw if arg_raw else "nuovi"
    print(f"[AVVIO] Comando ricevuto: '{comando}'")
    ordini_attuali = get_shopify_orders()

    if comando == "aggiorna":
        sincronizza_dashboard_web(ordini_attuali)
    elif comando == "nuovi":
        elabora_spedizioni(ordini_attuali, None, is_ristampa=False, tipo_stampa="tutto")
        sincronizza_dashboard_web(get_shopify_orders())
    else:
        cmd_low = comando.lower()
        tipo_stampa = "tutto"
        is_ristampa = False

        if cmd_low.startswith("ldv_"):
            tipo_stampa = "ldv"
            is_ristampa = True
        elif cmd_low.startswith("bolla_"):
            tipo_stampa = "bolla"
            is_ristampa = True
        elif cmd_low.startswith("ristampa"):
            is_ristampa = True

        cid_cercato = re.sub(r"(?i)^(ristampa|ldv|bolla)[:_\s-]*", "", comando).replace("#", "").strip()
        is_tiktok_id = cid_cercato.isdigit() and len(cid_cercato) >= 14
        print(f"[AVVIO] ID estratto: '{cid_cercato}' | TikTok: {is_tiktok_id} | Tipo stampa: {tipo_stampa}")

        if is_tiktok_id:
            elabora_spedizioni(ordini_attuali, cid_cercato, is_ristampa=is_ristampa, tipo_stampa=tipo_stampa)
        else:
            target_shop = next(
                (o for o in ordini_attuali if o.get("name", "").replace("#", "").strip() == cid_cercato),
                None,
            )
            if not target_shop:
                r_sing = requests.get(
                    f"{BASE_SHOPIFY}/admin/api/2025-01/orders.json?name=%23{cid_cercato}&status=any",
                    headers={"X-Shopify-Access-Token": get_shopify_token()},
                    timeout=15,
                )
                trovati = r_sing.json().get("orders", []) if r_sing.status_code == 200 else []
                target_shop = trovati[0] if trovati else {"id": 0, "name": f"#{cid_cercato}"}
            elabora_spedizioni(ordini_attuali, target_shop, is_ristampa=is_ristampa, tipo_stampa=tipo_stampa)

        if not is_ristampa:
            sincronizza_dashboard_web(get_shopify_orders())
