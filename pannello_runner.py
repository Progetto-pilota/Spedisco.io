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
EDGE_PATH = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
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


def pdf_contiene_ordine(percorso_pdf, cid, riferimento_alternativo=""):
    """Verifica PDF e corrispondenza con ID ordine o tracking della riga selezionata."""
    if not os.path.exists(percorso_pdf) or os.path.getsize(percorso_pdf) <= 500:
        return False
    try:
        with open(percorso_pdf, "rb") as f:
            if not f.read(5).startswith(b"%PDF-"):
                return False
        testo = ""
        errori_lettura = []
        # Prima prova con pypdf, poi con PyMuPDF (modulo Python: fitz).
        try:
            from pypdf import PdfReader
            reader = PdfReader(percorso_pdf)
            testo = "\n".join((pagina.extract_text() or "") for pagina in reader.pages)
        except Exception as e:
            errori_lettura.append(f"pypdf: {e}")
        if not testo.strip():
            try:
                import fitz
                doc = fitz.open(percorso_pdf)
                testo = "\n".join(p.get_text() for p in doc)
                doc.close()
            except Exception as e:
                errori_lettura.append(f"PyMuPDF: {e}")
        if not testo.strip():
            print(f"[PDF] Impossibile estrarre testo dal PDF {percorso_pdf}. {'; '.join(errori_lettura)}")
            return False
        solo_cifre = re.sub(r"\D", "", testo)
        if str(cid) in solo_cifre:
            return True
        if riferimento_alternativo:
            riferimento = re.sub(r"\s+", "", str(riferimento_alternativo)).upper()
            testo_norm = re.sub(r"\s+", "", testo).upper()
            return len(riferimento) >= 8 and riferimento in testo_norm
        return False
    except Exception as e:
        print(f"[PDF] Verifica documento fallita per {cid}: {e}")
        return False


def stampa_ddt_tiktok_seller(page, context, cid):
    """Stampa la bolla TikTok seguendo il flusso Seller Center: seleziona ordine,
    apre il documento, sceglie A6 e conferma anche dalla pagina di anteprima."""
    ddt_pdf = os.path.join(ARCHIVE_DIR, f"ddt_tt_{cid}.pdf")
    ddt_tmp = os.path.join(ARCHIVE_DIR, f"ddt_tt_{cid}.tmp.pdf")
    if os.path.exists(ddt_tmp):
        os.remove(ddt_tmp)

    try:
        page.goto(
            "https://seller-it.tiktok.com/order?selected_sort=6&tab=all",
            wait_until="domcontentloaded", timeout=30000
        )
        page.wait_for_timeout(3500)
    except Exception as e:
        print(f"[TIKTOK SELLER] Errore apertura pagina ordini: {e}")
        return False

    if "login" in page.url.lower():
        mostra_popup("TikTok Seller disconnesso: effettua il login nel profilo Chrome del runner!")
        return False

    # Cerca l'ordine esatto, senza selezionare righe diverse.
    search_inp = page.locator(
        'input[placeholder*="Cerca ID ordine"], input[placeholder*="Cerca"]'
    ).first
    if search_inp.count():
        try:
            search_inp.fill(str(cid))
            search_inp.press("Enter")
            page.wait_for_timeout(2500)
        except Exception as e:
            print(f"[TIKTOK SELLER] Ricerca ordine {cid} non riuscita: {e}")

    # Individua la riga HTML esatta dell'ordine. TikTok usa una tabella con
    # checkbox PrimeVue: la checkbox della riga è nel primo td, dentro
    # label.p-checkbox. Non usare la checkbox dell'intestazione.
    id_text = page.get_by_text(str(cid), exact=True).last
    if id_text.count() == 0 or not id_text.is_visible():
        print(f"[TIKTOK SELLER] Ordine {cid} non trovato nella lista Tutti.")
        return False

    try:
        riga = id_text.locator("xpath=ancestor::tr[1]")
        if riga.count() == 0:
            raise RuntimeError("Riga tabella dell'ordine non individuata")

        # Struttura rilevata nel DOM: tr > td iniziale > label.p-checkbox
        checkbox_label = riga.locator("td:first-child label.p-checkbox").first
        if checkbox_label.count() == 0:
            # Fallback circoscritto alla stessa riga, mai all'intera tabella.
            checkbox_label = riga.locator("label.p-checkbox:has(input[type='checkbox'])").first
        if checkbox_label.count() == 0:
            raise RuntimeError("Checkbox PrimeVue non trovata nel primo campo della riga")

        checkbox_input = checkbox_label.locator("input[type='checkbox']").first
        if checkbox_input.count() and checkbox_input.is_checked():
            print(f"[TIKTOK SELLER] Checkbox della riga {cid} era già selezionata.")
        else:
            # Click sul label/area grafica visibile: l'input può essere nascosto.
            checkbox_label.click(force=True)
            page.wait_for_timeout(300)
            if checkbox_input.count() and not checkbox_input.is_checked():
                checkbox_label.locator(".p-checkbox-box, .p-checkbox-mask").first.click(force=True)

        if checkbox_input.count() and not checkbox_input.is_checked():
            raise RuntimeError("Click eseguito ma checkbox non risulta selezionata")
        page.wait_for_timeout(900)
        print(f"[TIKTOK SELLER] Checkbox della riga {cid} selezionata.")

        # 2) Dopo la selezione compare l'azione centrale per stampare il documento.
        # Si cerca prima il testo/azione esplicita nella pagina, non il menu della riga.
        azione = None
        for nome in ("Stampa documenti", "Stampa", "Documento", "Documenti"):
            candidati = page.get_by_text(nome, exact=True)
            for i in range(candidati.count()):
                candidato = candidati.nth(i)
                try:
                    if candidato.is_visible():
                        azione = candidato
                        break
                except Exception:
                    pass
            if azione is not None:
                break
        if azione is None:
            # Pulsanti e controlli che contengono le diciture della barra azioni.
            for sel in ('button:has-text("Stampa")', '[role="button"]:has-text("Stampa")',
                        'button:has-text("Documento")', '[role="button"]:has-text("Documento")'):
                loc = page.locator(sel)
                for i in range(loc.count()):
                    el = loc.nth(i)
                    try:
                        if el.is_visible():
                            azione = el
                            break
                    except Exception:
                        pass
                if azione is not None:
                    break
        if azione is None:
            raise RuntimeError("Dopo aver selezionato l'ordine non compare il comando centrale del documento")
        azione.click(force=True)
        page.wait_for_timeout(1200)

        # 3) Seleziona ESCLUSIVAMENTE la checkbox "Bolla di accompagnamento (A6)".
        # La dicitura A6 da sola non è una checkbox: occorre agire sul controllo
        # PrimeVue associato alla riga del documento e verificarne lo stato.
        contenitore = page.locator('[role="dialog"]').last
        if contenitore.count() == 0 or not contenitore.is_visible():
            contenitore = page.locator("body")

        testo_bolla = contenitore.get_by_text(
            re.compile(r"Bolla di accompagnamento\s*\(\s*A6\s*\)", re.I)
        ).last
        if testo_bolla.count() == 0:
            raise RuntimeError("Voce 'Bolla di accompagnamento (A6)' non trovata")

        etichetta_a6 = testo_bolla.locator("xpath=ancestor::label[1]")
        if etichetta_a6.count() == 0:
            # Alcune versioni del pannello non racchiudono il testo in label:
            # risaliamo al contenitore più vicino che contiene una checkbox.
            etichetta_a6 = testo_bolla.locator(
                "xpath=ancestor::*[.//input[@type='checkbox']][1]"
            )
        checkbox_a6 = etichetta_a6.locator("input[type='checkbox']").first
        if etichetta_a6.count() == 0 or checkbox_a6.count() == 0:
            raise RuntimeError("Checkbox della Bolla di accompagnamento A6 non individuata")

        if not checkbox_a6.is_checked():
            # PrimeVue nasconde l'input nativo: NON cliccare l'input,
            # che può risultare fuori viewport. Porta a schermo la riga A6
            # e clicca la sua etichetta/area visibile.
            etichetta_a6.scroll_into_view_if_needed(timeout=5000)
            page.wait_for_timeout(250)
            area_spunta = etichetta_a6.locator(".p-checkbox-box").first
            if area_spunta.count() == 0:
                area_spunta = etichetta_a6.locator(".p-checkbox-mask").first
            if area_spunta.count() and area_spunta.is_visible():
                area_spunta.scroll_into_view_if_needed(timeout=5000)
                area_spunta.click(timeout=5000)
            else:
                etichetta_a6.click(timeout=5000)
            page.wait_for_timeout(500)
        if not checkbox_a6.is_checked():
            raise RuntimeError("Checkbox Bolla di accompagnamento (A6) non risulta selezionata")
        print(f"[TIKTOK SELLER] Checkbox Bolla di accompagnamento (A6) selezionata per {cid}.")
        page.wait_for_timeout(300)

        # 4) Primo tasto Stampa nella finestra TikTok: apre la pagina/anteprima.
        btn = contenitore.get_by_role("button", name=re.compile(r"^Stampa$", re.I)).last
        if btn.count() == 0:
            btn = page.get_by_role("button", name=re.compile(r"^Stampa$", re.I)).last
        if btn.count() == 0:
            raise RuntimeError("Pulsante Stampa del documento non trovato")
        try:
            with context.expect_page(timeout=15000) as nuova:
                btn.click(force=True)
            preview = nuova.value
        except Exception:
            # In alcuni account l'anteprima si apre nella stessa scheda.
            btn.click(force=True)
            page.wait_for_timeout(1500)
            preview = page

        # 5) Non simulare il click sulla toolbar PDF: scaricare il PDF
        # dall'URL firmato già aperto nel viewer e inviarlo direttamente
        # alla Samsung tramite la funzione di stampa esistente.
        preview.bring_to_front()
        preview.wait_for_timeout(700)
        pdf_url = preview.url
        if not pdf_url.lower().startswith(("http://", "https://")):
            raise RuntimeError(f"URL del PDF TikTok non valido: {pdf_url}")

        risposta_pdf = context.request.get(pdf_url, timeout=30000)
        if not risposta_pdf.ok:
            raise RuntimeError(f"Download anteprima PDF fallito: HTTP {risposta_pdf.status}")

        contenuto_pdf = risposta_pdf.body()
        if len(contenuto_pdf) <= 500 or not contenuto_pdf.startswith(b"%PDF-"):
            raise RuntimeError("Il contenuto scaricato dall'anteprima TikTok non è un PDF valido")

        with open(ddt_pdf, "wb") as file_pdf:
            file_pdf.write(contenuto_pdf)

        # is_ldv=False seleziona esclusivamente la Samsung M2020.
        # La funzione LDV/Xprinter non viene modificata né richiamata.
        if not stampa_pdf(ddt_pdf, is_ldv=False):
            raise RuntimeError("SumatraPDF non è riuscito a inviare la bolla alla Samsung M2020")

        print(f"[TIKTOK SELLER] Bolla TikTok {cid} scaricata dall'anteprima e inviata direttamente alla Samsung M2020.")
        page.wait_for_timeout(1200)
        print(f"[TIKTOK SELLER] Conferma stampa inviata per la bolla TikTok {cid}; verificare uscita fisica dalla stampante.")
        return True
    except Exception as e:
        if os.path.exists(ddt_tmp):
            os.remove(ddt_tmp)
        print(f"[TIKTOK SELLER] Errore stampa bolla {cid}: {e}")
        return False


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
    """Importa gli ordini dalla pagina Angel usando il popup data nativo.

    Sequenza richiesta: clic sulla casella Data, clic sul preset "Ultimi 3 giorni",
    clic sul pulsante blu Importa. Non compilare mai il pulsante submit.
    """
    try:
        page.wait_for_load_state("domcontentloaded", timeout=10000)
    except Exception:
        pass

    try:
        # La casella Data è un controllo grafico del riquadro superiore.
        # Primo tentativo: controlli data visibili con valore/testo che contiene un intervallo.
        controllo_data = None
        selettori_data = [
            'input[readonly][value*="/"]:visible',
            'input.form-control[ value*="/"]:visible',
            'input[id*="date" i]:visible',
            'input[name*="date" i]:visible',
            '[class*="date-range" i]:visible',
            '[class*="daterange" i]:visible',
            '[class*="dateRange" i]:visible',
            'button:visible',
            '[role="button"]:visible',
        ]
        for sel in selettori_data:
            loc = page.locator(sel)
            for i in range(min(loc.count(), 30)):
                el = loc.nth(i)
                try:
                    if not el.is_visible():
                        continue
                    descr = " ".join(filter(None, [
                        el.get_attribute("value"), el.inner_text(),
                        el.get_attribute("aria-label"), el.get_attribute("title"),
                        el.get_attribute("class")
                    ]))
                    if re.search(r"\d{1,2}/\d{1,2}/\d{4}", descr) or re.search(r"date|range|calendar", descr, re.I):
                        controllo_data = el
                        break
                except Exception:
                    continue
            if controllo_data is not None:
                break

        # Secondo tentativo, aderente alla struttura mostrata: trova l'etichetta
        # "Data" del riquadro "Seleziona sito e la data degli ordini da importare"
        # e clicca il controllo immediatamente associato.
        if controllo_data is None:
            etichette = page.locator("label").filter(has_text=re.compile(r"^\s*Data\s*$", re.I))
            if etichette.count() == 0:
                etichette = page.get_by_text("Data", exact=True)
            for i in range(min(etichette.count(), 10)):
                lab = etichette.nth(i)
                try:
                    if not lab.is_visible():
                        continue
                    candidati = [
                        lab.locator("xpath=following-sibling::*[1]"),
                        lab.locator("xpath=.."),
                        lab.locator("xpath=../following-sibling::*[1]"),
                        lab.locator("xpath=../.."),
                    ]
                    for contenitore in candidati:
                        if contenitore.count() == 0:
                            continue
                        # Preferisce il controllo figlio, ma se il widget è un div
                        # cliccabile usa il contenitore stesso.
                        figli = contenitore.locator('input:visible, button:visible, [role="button"]:visible, .form-control:visible')
                        if figli.count() > 0:
                            controllo_data = figli.first
                            break
                    if controllo_data is not None:
                        break
                except Exception:
                    continue

        if controllo_data is None:
            # Diagnostica mirata: permette di vedere nel log come Angel espone
            # etichetta e controlli del riquadro superiore, senza cliccare a caso.
            dettagli = page.locator("body *:visible").evaluate_all(r"""els => els
                .filter(e => /\bData\b|date|range|calendar/i.test(
                    [e.innerText, e.getAttribute('aria-label'), e.getAttribute('title'),
                     e.getAttribute('id'), e.className, e.value].join(' ')))
                .slice(0, 40).map(e => ({tag:e.tagName,id:e.id,cls:String(e.className||'').slice(0,100),
                    text:(e.innerText||'').trim().replace(/\s+/g,' ').slice(0,120),
                    value:e.value,aria:e.getAttribute('aria-label'),title:e.getAttribute('title')}))""")
            print(f"[IMPORTA {canale.upper()}] Diagnostica controllo Data: {dettagli}")
            raise RuntimeError("Casella Data del riquadro Importa non individuata")

        controllo_data.scroll_into_view_if_needed()
        controllo_data.click(timeout=7000, force=True)
        page.wait_for_timeout(700)

        # Il preset deve essere realmente visibile nel popup prima di proseguire.
        preset = page.get_by_text("Ultimi 3 giorni", exact=True).last
        if preset.count() == 0 or not preset.is_visible():
            testo = page.locator("body").inner_text()
            print(f"[IMPORTA {canale.upper()}] Popup calendario non aperto o preset assente. Testo: {testo[:1800]}")
            raise RuntimeError("Popup calendario non aperto: preset 'Ultimi 3 giorni' non visibile")

        preset.click(timeout=7000)
        page.wait_for_timeout(500)

        # Clic sul pulsante blu Importa, accanto alla casella Data.
        btn_imp = page.locator('input[type="submit"][value="Importa"]:visible').first
        if btn_imp.count() == 0:
            btn_imp = page.get_by_role("button", name=re.compile(r"^Importa$", re.I)).first
        if btn_imp.count() == 0 or not btn_imp.is_visible():
            btn_imp = page.locator('input[type="submit"][value="Importa"]').first
        if btn_imp.count() == 0:
            raise RuntimeError("Pulsante blu Importa non trovato")

        print(f"[IMPORTA {canale.upper()}] Popup aperto; selezionato 'Ultimi 3 giorni'. Clic su Importa.")
        btn_imp.scroll_into_view_if_needed()
        btn_imp.click(timeout=7000, force=True)
        page.wait_for_timeout(5000)
        try:
            page.wait_for_load_state("networkidle", timeout=12000)
        except Exception:
            pass
        print(f"[IMPORTA {canale.upper()}] Clic su Importa completato.")
        return True
    except Exception as e:
        print(f"[IMPORTA {canale.upper()}] ERRORE: {e}")
        return False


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


def pdf_file_valido(percorso_pdf):
    """Controlla che il download sia un PDF leggibile con almeno una pagina."""
    if not os.path.exists(percorso_pdf) or os.path.getsize(percorso_pdf) <= 500:
        return False
    try:
        with open(percorso_pdf, "rb") as f:
            if not f.read(5).startswith(b"%PDF-"):
                return False
        try:
            from pypdf import PdfReader
            reader = PdfReader(percorso_pdf)
            return len(reader.pages) > 0
        except Exception:
            import fitz
            doc = fitz.open(percorso_pdf)
            valido = len(doc) > 0
            doc.close()
            return valido
    except Exception as e:
        print(f"[PDF] File PDF non leggibile: {e}")
        return False


def scarica_ldv_da_shippings(page, context, cid, cognome="", percorso_destinazione=None):
    """Trova la spedizione per ID ordine, seleziona la riga e scarica la LDV."""
    ldv_path = percorso_destinazione or os.path.join(ARCHIVE_DIR, f"ldv_{cid}.pdf")
    if "/shippings" not in page.url:
        page.goto(f"{BASE_SPEDISCI}/shippings", wait_until="domcontentloaded", timeout=30000)
    page.get_by_text("Lista Spedizioni", exact=True).wait_for(state="visible", timeout=15000)
    imposta_vista_tabella_spedisci(page)

    # La tabella di Angel può cambiare ordine/numero di colonne. Individuiamo
    # "N. Ordine" dall'intestazione e verifichiamo comunque tutte le celle:
    # l'ID deve coincidere esattamente, non essere solo contenuto nel testo.
    id_target = re.sub(r"\D", "", str(cid))
    riga_target = None
    intestazioni_trovate = []
    deadline = time.time() + 25
    while time.time() < deadline and riga_target is None:
        tabelle = page.locator("table:visible")
        for t_idx in range(tabelle.count()):
            tabella = tabelle.nth(t_idx)
            headers = tabella.locator("thead tr").first.locator("th, td")
            if headers.count() == 0:
                headers = tabella.locator("tr").first.locator("th, td")
            testi_header = [re.sub(r"\s+", " ", headers.nth(i).inner_text()).strip().lower()
                            for i in range(headers.count())]
            if testi_header:
                intestazioni_trovate = testi_header
            idx_ordine = next((i for i, h in enumerate(testi_header)
                               if "ordine" in h and ("n." in h or "numero" in h or h.strip() == "ordine")), None)
            righe = tabella.locator("tbody tr")
            if righe.count() == 0:
                righe = tabella.locator("tr").filter(has=page.locator("td"))
            for r_idx in range(righe.count()):
                riga = righe.nth(r_idx)
                celle = riga.locator("td")
                if celle.count() == 0:
                    continue
                # Prima controlla la colonna riconosciuta dall'intestazione.
                indici = ([idx_ordine] if idx_ordine is not None and idx_ordine < celle.count() else [])
                # Poi controlla tutte le celle: layout responsive e colonne
                # nascoste possono spostare N. Ordine rispetto all'intestazione.
                indici += [i for i in range(celle.count()) if i not in indici]
                for c_idx in indici:
                    testo_cella = celle.nth(c_idx).inner_text().strip()
                    if re.sub(r"\D", "", testo_cella) == id_target:
                        riga_target = riga
                        break
                if riga_target is not None:
                    break
            if riga_target is not None:
                break
        if riga_target is None:
            page.wait_for_timeout(1000)

    if riga_target is None:
        print(f"[SHIPPINGS] Ordine {cid} non trovato dopo 25s. Intestazioni viste: {intestazioni_trovate}")
        return False

    celle = riga_target.locator("td")
    tracking = celle.nth(1).inner_text().strip() if celle.count() > 1 else ""
    m_tracking = re.search(r"\b([A-Z0-9]{8,25})\b", tracking)
    if m_tracking:
        salva_tracking_locale(cid, m_tracking.group(1), "")

    checkbox = riga_target.locator('input[type="checkbox"]').first
    if checkbox.count() == 0:
        print(f"[SHIPPINGS] Checkbox non trovata per ordine {cid}.")
        return False

    tutte = page.locator('table tbody input[type="checkbox"]:checked')
    for i in range(tutte.count()):
        try:
            tutte.nth(i).uncheck(force=True)
        except Exception:
            pass
    checkbox.check(force=True)

    btn = page.get_by_role("button", name=re.compile(r"^Stampa PDF$", re.I)).last
    if btn.count() == 0:
        btn = page.locator('button:has-text("Stampa PDF")').last
    if btn.count() == 0:
        checkbox.uncheck(force=True)
        print(f"[SHIPPINGS] Pulsante generale 'Stampa PDF' non trovato per {cid}.")
        return False

    try:
        with page.expect_download(timeout=20000) as download_info:
            btn.click(force=True)
        download = download_info.value
        download.save_as(ldv_path)
        # La riga Angel è già stata individuata tramite corrispondenza ESATTA
        # dell'ID ordine e selezionata prima del download. La LDV può riportare
        # il tracking senza stampare l'ID TikTok: non cercare quindi l'ID nel PDF.
        if not pdf_file_valido(ldv_path):
            os.remove(ldv_path)
            print(f"[SHIPPINGS] PDF LDV non valido o illeggibile per la riga ordine {cid}: stampa bloccata.")
            return False
        print(f"[SHIPPINGS] LDV valida scaricata dalla riga Angel verificata per ordine {cid}: {ldv_path}")
        return True
    except Exception as e:
        if os.path.exists(ldv_path):
            os.remove(ldv_path)
        print(f"[SHIPPINGS] Download PDF non riuscito per ordine {cid}: {e}")
        return False
    finally:
        try:
            checkbox.uncheck(force=True)
        except Exception:
            pass


def leggi_ordini_tiktok_seller(page, con_esito=False):
    """Legge solo i primi 25 ordini della scheda TUTTI, senza usare la ricerca."""
    ordini = {}
    celle_stato_lette = 0
    righe_ordine_lette = 0
    try:
        url = "https://seller-it.tiktok.com/order?selected_sort=6&tab=all"
        print("[TIKTOK SELLER] Apertura scheda TUTTI: lettura dei primi 25 ordini.")
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(3500)
        if "login" in page.url.lower():
            raise RuntimeError("sessione Seller Center non autenticata")
        if "seller-it.tiktok.com/order" not in page.url.lower():
            raise RuntimeError(f"URL inatteso: {page.url}")

        # Non cercare mai un singolo ordine: una ricerca restringe la tabella e
        # fa scomparire gli altri risultati. Se il campo contiene testo residuo,
        # lo svuotiamo prima di leggere la scheda TUTTI.
        campo_ricerca = page.locator(
            'input[placeholder*="Cerca ID ordine" i], '
            'input[placeholder*="ID ordine" i]'
        ).first
        if campo_ricerca.count():
            try:
                valore_ricerca = campo_ricerca.input_value(timeout=2000).strip()
                if valore_ricerca:
                    campo_ricerca.fill("")
                    page.wait_for_timeout(1200)
            except Exception as e:
                print(f"[TIKTOK SELLER] Campo ricerca non modificato: {e}")

        page.wait_for_timeout(1200)
        intestazioni = page.locator('[role="columnheader"]:visible')
        if intestazioni.count() == 0:
            intestazioni = page.locator('thead th:visible, thead td:visible')

        indici = {}
        aria_indici = {}
        for i in range(intestazioni.count()):
            try:
                h = re.sub(r"\s+", " ", intestazioni.nth(i).inner_text()).strip().lower()
                aria = intestazioni.nth(i).get_attribute("aria-colindex")
                if "ordine" in h or h == "order":
                    indici["ordine"] = i
                    if aria and aria.isdigit(): aria_indici["ordine"] = int(aria)
                elif "cliente" in h or "customer" in h:
                    indici["cliente"] = i
                    if aria and aria.isdigit(): aria_indici["cliente"] = int(aria)
                elif "articol" in h or "product" in h or "item" in h:
                    indici["articoli"] = i
                    if aria and aria.isdigit(): aria_indici["articoli"] = int(aria)
                elif "stato dell'ordine" in h or "stato dell’ordine" in h or "order status" in h:
                    indici["stato"] = i
                    if aria and aria.isdigit(): aria_indici["stato"] = int(aria)
                elif "spedisci a" in h or "ship to" in h or "destinazione" in h:
                    indici["paese"] = i
                    if aria and aria.isdigit(): aria_indici["paese"] = int(aria)
            except Exception:
                continue

        righe = page.locator("tr:visible")
        if righe.count() == 0:
            righe = page.locator('[role="row"]:visible')

        # Si scorre soltanto la tabella già caricata: nessun click su Avanti,
        # nessuna navigazione alle pagine successive. Massimo 25 ordini unici.
        for idx in range(righe.count()):
            if righe_ordine_lette >= 25:
                break
            riga = righe.nth(idx)
            try:
                if not riga.is_visible():
                    continue
                testo_riga = riga.inner_text().strip()
            except Exception:
                continue

            match = re.search(r"\b(57\d{12,20})\b", testo_riga)
            if not match:
                continue
            cid = match.group(1)
            if cid in ordini:
                continue

            # Evita il selettore combinato td + role=cell: in Seller Center
            # spesso la stessa cella soddisfa entrambi e viene contata due volte,
            # spostando gli indici (in particolare quello dello Stato).
            celle_role = riga.locator('[role="cell"], [role="gridcell"]')
            celle = celle_role if celle_role.count() else riga.locator('td')

            def leggi_cella(nome):
                # Abbina prima l'indice aria-colindex dell'intestazione alla
                # cella della stessa colonna. Il numero di colonna della griglia
                # può non coincidere con la posizione fisica della cella.
                aria_target = aria_indici.get(nome)
                if aria_target is not None:
                    try:
                        # Cerca l'indice ARIA solo nel tipo di cella scelto
                        # sopra, così la stessa cella non viene duplicata.
                        cella_aria = celle.locator(f'[aria-colindex="{aria_target}"]').first
                        if cella_aria.count():
                            valore = cella_aria.inner_text().strip()
                            if valore:
                                return valore
                    except Exception:
                        pass

                # Se Seller Center non espone aria-colindex sulle celle,
                # usa la posizione individuata leggendo le intestazioni.
                indice = indici.get(nome)
                if indice is None and nome == "stato":
                    # La colonna Stato di Seller Center in alcune versioni non
                    # espone un'intestazione leggibile. È comunque la cella
                    # immediatamente successiva ad Articoli e precedente a
                    # Spedisci a. La leggiamo come testo semplice, senza
                    # controllare o confrontare il contenuto.
                    indice_articoli = indici.get("articoli")
                    indice_paese = indici.get("paese")
                    candidati = []
                    if indice_articoli is not None:
                        candidati.append(indice_articoli + 1)
                    if indice_paese is not None:
                        candidati.append(indice_paese - 1)
                    for candidato in candidati:
                        if 0 <= candidato < celle.count():
                            valore = celle.nth(candidato).inner_text().strip()
                            if valore:
                                return valore
                if indice is not None and indice < celle.count():
                    return celle.nth(indice).inner_text().strip()
                return ""

            cliente_raw = leggi_cella("cliente")
            articoli_raw = leggi_cella("articoli")
            stato_raw = leggi_cella("stato")
            paese_raw = leggi_cella("paese")
            # Nelle celle Cliente/Stato possono esserci righe secondarie:
            # prendiamo la prima riga, cioè il valore principale visibile.
            cliente = next((x.strip() for x in cliente_raw.splitlines() if x.strip()), "")
            articoli = next((x.strip() for x in articoli_raw.splitlines() if x.strip()), "")
            stato = next((x.strip() for x in stato_raw.splitlines() if x.strip()), "")
            paese = next((x.strip() for x in paese_raw.splitlines() if x.strip()), "")

            # Lo stato viene acquisito come semplice testo, senza validarlo
            # durante la lettura. Le regole sugli stati sono applicate nel pannello.
            if not cliente or not articoli or not paese:
                print(
                    f"[TIKTOK SELLER] Lettura incompleta ordine {cid}: "
                    f"cliente={cliente!r}, articoli={articoli!r}, stato={stato!r}, paese={paese!r}."
                )
                continue

            m_data = re.search(
                r"\b(\d{1,2}[/-]\d{1,2}[/-]\d{2,4}(?:[,\s]+\d{1,2}:\d{2}(?::\d{2})?)?|\d{4}-\d{2}-\d{2}(?:[T\s]+\d{2}:\d{2}(?::\d{2})?)?)\b",
                testo_riga,
            )
            data_ordine = m_data.group(1).strip() if m_data else ""

            celle_stato_lette += 1
            righe_ordine_lette += 1
            ordini[cid] = {
                "id": cid,
                "data": data_ordine,
                "cliente": cliente,
                "articoli": articoli,
                "stato_tiktok": stato,
                "paese_destinazione": paese,
            }
           
        conteggio_stati = {}
        for ordine in ordini.values():
            stato_contato = ordine.get("stato_tiktok", "")
            conteggio_stati[stato_contato] = conteggio_stati.get(stato_contato, 0) + 1
        print(
            f"[TIKTOK SELLER] Prima pagina TUTTI: {len(ordini)}/25 ordini acquisiti. "
            f"Stati originali: {conteggio_stati}"
        )

    except Exception as e:
        print(f"[TIKTOK SELLER] Errore nella lettura di TUTTI: {e}")

    # TUTTI può mostrare meno di 25 ordini: 25 è il limite massimo di righe,
    # non il numero minimo richiesto. Una lettura è valida se la tabella è stata
    # attraversata e tutti gli ordini acquisiti hanno cliente e stato.
    # Una tabella vuota/non caricata o righe con dati essenziali mancanti
    # restano invece una lettura non valida, così lo storico non viene cancellato.
    esito_ok = bool(ordini) and righe_ordine_lette == len(ordini)
    if not esito_ok:
        print(
            f"[TIKTOK SELLER] Lettura INCOMPLETA: ordini={len(ordini)}, "
            f"righe_ordine_lette={righe_ordine_lette}; storico precedente protetto."
        )
    else:
        print(
            f"[TIKTOK SELLER] Lettura valida: acquisiti {len(ordini)} ordini "
            f"nella prima pagina (limite massimo 25)."
        )
    risultato = list(ordini.values())
    return (risultato, esito_ok) if con_esito else risultato


def elabora_spedizioni(orders_shopify, target_singolo=None, is_ristampa=False, tipo_stampa="tutto"):
    if isinstance(target_singolo, dict) and (target_singolo.get("financial_status") == "refunded" or target_singolo.get("cancelled_at")):
        print("[SHOPIFY] Ordine rimborsato o annullato: nessuna evasione avviata.")
        return []

    tiktok_elaborati = []
    shopify_elaborati = []
    if True:
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp("http://localhost:9222")
            context = browser.contexts[0]
            page = context.new_page()

            try:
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

                            if not is_ristampa and not importa_ordini_spedisci(page, "shopify"):
                                raise RuntimeError("Importazione Shopify su Angel non riuscita")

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
                                    if os.path.exists(ldv_p) and pdf_contiene_ordine(ldv_p, cid):
                                        o["_ldv_stampata"] = stampa_pdf(ldv_p, is_ldv=True)
                                    else:
                                        ldv_tmp = os.path.join(ARCHIVE_DIR, f"ldv_{cid}.tmp.pdf")
                                        if os.path.exists(ldv_tmp):
                                            os.remove(ldv_tmp)
                                        scaricata = scarica_ldv_da_shippings(page, context, cid, cognome, percorso_destinazione=ldv_tmp)
                                        if scaricata and pdf_contiene_ordine(ldv_tmp, cid):
                                            os.replace(ldv_tmp, ldv_p)
                                            o["_ldv_stampata"] = stampa_pdf(ldv_p, is_ldv=True)
                                        else:
                                            if os.path.exists(ldv_tmp):
                                                os.remove(ldv_tmp)
                                            o["_ldv_stampata"] = False
                                            print(f"[SHOPIFY] {cid}: LDV non verificata, bolla non avviata.")

                # --- 2. LATO TIKTOK: prima Angel, poi LDV, infine bolla Seller ---
                if not target_singolo or isinstance(target_singolo, str):
                    if tipo_stampa == "bolla" and isinstance(target_singolo, str):
                        print(f"[TIKTOK] Verifica stato Seller prima della ristampa bolla {target_singolo}.")
                        ordini_seller, lettura_ok = leggi_ordini_tiktok_seller(page, con_esito=True)
                        ordine_seller = next((x for x in ordini_seller if str(x.get("id")) == str(target_singolo)), None)
                        stato_corrente = str((ordine_seller or {}).get("stato_tiktok", "")).lower()
                        if not lettura_ok or not ordine_seller or stato_corrente in ("in transito", "annullato", "non verificato"):
                            print(f"[TIKTOK] RISTAMPA BOLLA BLOCCATA per {target_singolo}: stato attuale '{stato_corrente or 'non verificato'}'.")
                            esito_bolla = False
                        else:
                            esito_bolla = stampa_ddt_tiktok_seller(page, context, target_singolo)
                        tiktok_elaborati.append({"id": target_singolo, "cliente": "", "bolla_stampata": esito_bolla})
                    else:
                        page.goto(f"{BASE_SPEDISCI}/tiktok", wait_until="networkidle")
                        page.wait_for_timeout(2500)
                        if not assicura_login_spedisci(page):
                            raise RuntimeError("Login Spedisci.online non riuscito: flusso TikTok interrotto")
                        if "/tiktok" not in page.url:
                            page.goto(f"{BASE_SPEDISCI}/tiktok", wait_until="networkidle")
                            page.wait_for_timeout(2000)

                        if not is_ristampa:
                            if not importa_ordini_spedisci(page, "tiktok"):
                                raise RuntimeError("Importazione TikTok su Angel non riuscita")

                        imposta_vista_tabella_spedisci(page)
                        righe_tt = page.locator("table tbody tr")
                        selezionati = []
                        visti = set()
                        paesi_non_italiani = ("germany", "deutschland", "germania", "france", "francia", "españa", "spain", "spagna", "belgium", "belgio", "netherlands", "paesi bassi", "austria", "portugal", "portogallo", "poland", "polonia", "switzerland", "svizzera", "romania", "greece", "grecia", "ireland", "irlanda", "united kingdom", "regno unito", "croatia", "croazia")
                        for idx in range(righe_tt.count()):
                            riga = righe_tt.nth(idx)
                            info = estrai_dati_riga_tiktok(riga)
                            if not info or info["id"] in visti:
                                continue
                            visti.add(info["id"])
                            if isinstance(target_singolo, str) and info["id"] != target_singolo:
                                continue
                            testo_riga = riga.inner_text().lower()
                            if any(paese in testo_riga for paese in paesi_non_italiani):
                                print(f"[TIKTOK] Ordine {info['id']} escluso: destinazione estera rilevata nella riga Angel.")
                                continue
                            if is_ristampa:
                                selezionati.append(info)
                                continue
                            if not info.get("da_spedire"):
                                continue
                            chk = riga.locator('input[type="checkbox"]').first
                            if chk.count() == 0 or not chk.is_enabled():
                                print(f"[TIKTOK] Checkbox non disponibile per {info['id']}: ordine ignorato.")
                                continue
                            chk.check(force=True)
                            info["_checkbox_selezionata"] = True
                            selezionati.append(info)

                        print(f"[TIKTOK] Ordini importati da Angel e selezionati: {[x['id'] for x in selezionati]}")
                        if selezionati and not is_ristampa:
                            clicca_spedisci_selezionati(page, sum(1 for x in selezionati if x.get("_checkbox_selezionata")))
                        # Prima di scaricare/stampare la LDV, la spedizione deve esistere
                        # nella Lista Spedizioni con lo stesso ID ordine.
                        if selezionati and tipo_stampa in ("tutto", "ldv"):
                            page.goto(f"{BASE_SPEDISCI}/shippings", wait_until="domcontentloaded", timeout=30000)
                            page.wait_for_timeout(2500)
                            for info in selezionati:
                                cid = info["id"]
                                ldv_path = os.path.join(ARCHIVE_DIR, f"ldv_{cid}.pdf")
                                ldv_tmp = os.path.join(ARCHIVE_DIR, f"ldv_{cid}.tmp.pdf")
                                if os.path.exists(ldv_tmp):
                                    os.remove(ldv_tmp)
                                scaricata = scarica_ldv_da_shippings(page, context, cid, percorso_destinazione=ldv_tmp)
                                if scaricata and pdf_file_valido(ldv_tmp):
                                    os.replace(ldv_tmp, ldv_path)
                                    info["ldv_scaricata"] = True
                                    info["ldv_stampata"] = stampa_pdf(ldv_path, is_ldv=True)
                                else:
                                    if os.path.exists(ldv_tmp):
                                        os.remove(ldv_tmp)
                                    info["ldv_scaricata"] = False
                                    info["ldv_stampata"] = False
                                    info["stato_evasione"] = "Spedizione non trovata o LDV non verificata su Angel"
                                    print(f"[TIKTOK] {cid}: LDV non disponibile/verificata. Bolla TikTok NON avviata.")

                        # Soltanto dopo il completamento della fase Angel si apre TikTok,
                        # direttamente su Spediti, per stampare la bolla dell'ordine evaso.
                        if selezionati and tipo_stampa in ("tutto", "bolla"):
                            for info in selezionati:
                                if tipo_stampa == "tutto" and not info.get("ldv_stampata"):
                                    info["bolla_stampata"] = False
                                    tiktok_elaborati.append(info)
                                    continue
                                info["bolla_stampata"] = stampa_ddt_tiktok_seller(page, context, info["id"])
                                tiktok_elaborati.append(info)
                        else:
                            tiktok_elaborati.extend(selezionati)
            finally:
                try:
                    page.close()
                except Exception:
                    pass

    for o in shopify_elaborati:
        cid = o.get("name", "").replace("#", "").strip()
        # La LDV viene scaricata e inviata alla stampante durante la fase Angel.
        # La bolla Shopify parte soltanto dopo esito positivo della LDV.
        if tipo_stampa == "bolla" or (tipo_stampa == "tutto" and o.get("_ldv_stampata")):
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
    lettura_seller_ok = False

    # Aggiorna lista è una sincronizzazione di sola lettura: non apre Angel e
    # non importa ordini. La fonte degli stati TikTok è esclusivamente Seller Center.
    try:
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp("http://localhost:9222")
            context = browser.contexts[0]
            page = context.new_page()
            try:
                ord_seller_list, lettura_seller_ok = leggi_ordini_tiktok_seller(page, con_esito=True)
                for ord_seller in ord_seller_list:
                    if ord_seller["id"] not in visti_tt:
                        visti_tt.add(ord_seller["id"])
                        lista_tt.append(ord_seller)
            finally:
                try:
                    page.close()
                except Exception:
                    pass

    except Exception as e:
        print(f"[SYNC] Errore lettura TikTok Seller: {e}")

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
        da_spedire_shop = o.get("fulfillment_status") != "fulfilled" and not ldv_ok and not bool(trk)
        evaso_shop = not da_spedire_shop and (o.get("fulfillment_status") == "fulfilled" or ldv_ok or bool(trk))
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
        contenuto_precedente = base64.b64decode(dati_precedenti.get("content", "")).decode("utf-8-sig").strip()
        # Il file iniziale può essere vuoto o contenere solo newline: in quel
        # caso equivale a uno storico senza ordini, non a un errore bloccante.
        dati_json_precedenti = json.loads(contenuto_precedente) if contenuto_precedente else {"orders": []}
        if not isinstance(dati_json_precedenti, dict):
            raise ValueError("Il JSON precedente non contiene un oggetto")
        ordini_precedenti = dati_json_precedenti.get("orders", [])
        if not isinstance(ordini_precedenti, list):
            raise ValueError("Il campo 'orders' del JSON precedente non è una lista")
    except Exception as e:
        print(f"[SYNC] Impossibile leggere l'elenco precedente: {e}")

    # TikTok: nel JSON vengono salvati soltanto i cinque campi richiesti.
    # Se la lettura Seller Center fallisce, conserva i record TikTok precedenti,
    # ripulendoli comunque dai vecchi campi aggiuntivi.
    def record_tiktok_minimo(o):
        return {
            "id": str(o.get("id", "")),
            "cliente": str(o.get("cliente", "")),
            "articoli": str(o.get("articoli", "")),
            "stato_tiktok": str(o.get("stato_tiktok", "")),
            "paese_destinazione": str(o.get("paese_destinazione", "")),
        }

    if lettura_seller_ok:
        lista_tt_completa = [record_tiktok_minimo(o) for o in lista_tt]
    else:
        precedenti_tt = [o for o in ordini_precedenti
                         if str(o.get("id", "")).startswith("57")]
        lista_tt_completa = [record_tiktok_minimo(o) for o in precedenti_tt]

    print(f"[SYNC TIKTOK] Acquisiti={len(lista_tt)}; salvati={len(lista_tt_completa)}; lettura_ok={lettura_seller_ok}")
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

    # TikTok viene mantenuto nell'ordine originale della prima pagina Seller Center.
    # Shopify conserva il proprio ordinamento per data, senza leggere date TikTok.
    lista_shop.sort(key=chiave_data_ordine, reverse=True)
    tutti_ordini = lista_tt_completa + lista_shop

    content_b64 = base64.b64encode(
        json.dumps({"orders": tutti_ordini}, ensure_ascii=False, indent=2).encode("utf-8")
    ).decode()
    payload = {
        "message": "Aggiornamento elenco ordini Shopify + TikTok",
        "content": content_b64,
        "sha": sha,
    }
    salva = requests.put(GITHUB_API_URL, headers=headers, json=payload, timeout=15)
    salva.raise_for_status()
    print(f"Elenco Shopify + TikTok aggiornato ({len(lista_tt)} letti ora, {len(lista_tt_completa)} TikTok totali, {len(lista_shop)} Shopify).")


def tiktok_ordine_annullato_in_dashboard(order_id):
    """Restituisce True solo se l'ultimo stato salvato dell'ordine è Annullato."""
    try:
        headers = {"Authorization": f"Bearer {GITHUB_TOKEN}", "Accept": "application/vnd.github+json"}
        risposta = requests.get(GITHUB_API_URL, headers=headers, timeout=15)
        risposta.raise_for_status()
        dati = risposta.json()
        contenuto = base64.b64decode(dati.get("content", "")).decode("utf-8")
        ordini = json.loads(contenuto).get("orders", [])
        ordine = next((o for o in ordini if str(o.get("id", "")) == str(order_id)
                       and str(o.get("id", "")).startswith("57")), None)
        # Se un ordine risulta annullato nello storico, blocca ogni ristampa
        # anche quando l'ultimo aggiornamento non è riuscito a verificare la pagina.
        return bool(ordine and str(ordine.get("stato_tiktok", "")).strip().lower() == "annullato")
    except Exception as e:
        print(f"[TIKTOK] Impossibile verificare lo stato annullato per {order_id}: {e}")
        return False

if __name__ == "__main__":
    import socket, subprocess, time
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex(("127.0.0.1", 9222)) != 0:
            print("[AVVIO] Porta 9222 chiusa: avvio automatico di Microsoft Edge...")
            subprocess.Popen([
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                "--remote-debugging-port=9222",
                r"--user-data-dir=C:\edge-debug",
                "https://tiktok.com"
            ])
            time.sleep(5)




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
            if is_ristampa and tiktok_ordine_annullato_in_dashboard(cid_cercato):
                print(f"[TIKTOK] RISTAMPA BLOCCATA: l'ordine {cid_cercato} risulta Annullato. L'ordine resta visibile nello storico, ma non è consentita alcuna ristampa.")
            else:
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


