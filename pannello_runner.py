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

SUMATRA_PATH = r"C:\automazioneordini\SumatraPDF.exe"
EDGE_PATH = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
PROFILE_DIR = r"C:\actions-runner\chrome-profilo"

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
        else:
            cmd.extend(["-print-settings", "fit,paper=A4,portrait"])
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
        if scarica_ldv_spedisci_api(cid, ldv_path):
            print(f"[SPEDISCI API] LDV valida scaricata per ordine {cid}: {ldv_path}")
            return True
        if os.path.exists(ldv_path):
            os.remove(ldv_path)
        print(f"[SPEDISCI API] PDF LDV non valido per ordine {cid}: stampa bloccata.")
        return False
    except Exception as e:
        if os.path.exists(ldv_path):
            os.remove(ldv_path)
        print(f"[SPEDISCI API] Download PDF non riuscito per ordine {cid}: {e}")
        return False
    finally:
        try:
            checkbox.uncheck(force=True)
        except Exception:
            pass

def _get_spedisci_token():
    client_id = os.environ.get("SPEDISCI_CLIENT_ID", "").strip()
    client_secret = os.environ.get("SPEDISCI_CLIENT_SECRET", "").strip()
    if not (client_id and client_secret):
        raise RuntimeError("Credenziali SPEDISCI_CLIENT_ID / SPEDISCI_CLIENT_SECRET mancanti")

    r_tok = requests.post(
        f"{BASE_SPEDISCI}/oauth/token",
        data={
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
            "scope": "client-api",
        },
        headers={"Accept": "application/json"},
        timeout=20,
    )
    r_tok.raise_for_status()
    return r_tok.json()["access_token"]


def scarica_ldv_spedisci_api(cid, ldv_path, tracking_diretto=""):
    """Scarica la LDV in PDF direttamente dalle API ufficiali di Spedisci.online."""
    token = _get_spedisci_token()
    base_api = f"{BASE_SPEDISCI}/api/2026-09"
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    tracking_ldv = tracking_diretto
    corriere_ldv = ""

    if not tracking_ldv:
        r_ship = requests.get(
            f"{base_api}/shipments",
            params={"reference": str(cid)},
            headers=headers,
            timeout=20,
        )
        r_ship.raise_for_status()
        lista = r_ship.json().get("data", [])
        if not lista:
            raise RuntimeError(f"Nessuna spedizione trovata su Spedisci API per ordine {cid}")
        tracking_ldv = lista[0].get("trackingNumber", "")
        corriere_ldv = lista[0].get("carrier", "") or lista[0].get("courier", "")

    if not tracking_ldv:
        raise RuntimeError(f"TrackingNumber mancante per ordine {cid}")

    salva_tracking_locale(cid, tracking_ldv, corriere_ldv)

    r_lbl = requests.get(
        f"{base_api}/shipments/{tracking_ldv}/label",
        params={"format": "pdf"},
        headers=headers,
        timeout=20,
    )
    r_lbl.raise_for_status()
    pdf_b64 = r_lbl.json().get("pdf")
    if not pdf_b64:
        raise RuntimeError(f"PDF non disponibile via API per LDV {tracking_ldv}")

    with open(ldv_path, "wb") as f:
        f.write(base64.b64decode(pdf_b64))

    return pdf_file_valido(ldv_path)

def crea_spedizione_spedisci_api(order):
    """Crea la spedizione su Spedisci.online via API partendo dall'ordine Shopify."""
    cid = order.get("name", "").replace("#", "").strip()
    token = _get_spedisci_token()
    base_api = f"{BASE_SPEDISCI}/api/2026-09"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }

    # Controlla se la spedizione esiste già su Spedisci per evitare duplicati
    r_check = requests.get(
        f"{base_api}/shipments",
        params={"reference": str(cid)},
        headers=headers,
        timeout=20,
    )
    if r_check.status_code == 200 and r_check.json().get("data"):
        esistente = r_check.json()["data"][0]
        trk = esistente.get("trackingNumber", "")
        corr_obj = esistente.get("carrier") or {}
        corr = corr_obj.get("name", "") if isinstance(corr_obj, dict) else str(corr_obj)
        if trk:
            salva_tracking_locale(cid, trk, corr)
            print(f"[SPEDISCI API] Spedizione già esistente per #{cid} -> Tracking: {trk}")
            return trk, corr

    c = order.get("shipping_address") or order.get("billing_address") or {}
    nome = f"{c.get('first_name', '')} {c.get('last_name', '')}".strip() or "Cliente"
    indirizzo = f"{c.get('address1', '')} {c.get('address2', '')}".strip()
    cap = str(c.get("zip", "")).strip()
    citta = str(c.get("city", "")).strip()
    provincia = str(c.get("province_code", "")).strip()
    nazione = str(c.get("country_code", "IT")).strip().upper()
    telefono = str(c.get("phone") or order.get("phone") or "").strip()
    email_dest = str(order.get("email") or "").strip()

    peso_grammi = sum(float(i.get("grams") or 0) * int(i.get("quantity") or 1) for i in order.get("line_items", []))
    peso_kg = round(max(peso_grammi / 1000.0, 1.0), 2)

    is_contrassegno = (
        str(order.get("financial_status", "")).lower() == "pending"
        or "cod" in str(order.get("gateway", "")).lower()
        or "contrassegno" in str(order.get("gateway", "")).lower()
    )
    importo_cod = float(order.get("total_price") or 0) if is_contrassegno else 0.0

    carrier_code = os.environ.get("SPEDISCI_CARRIER", "gls").strip().lower()
    contract_code = os.environ.get("SPEDISCI_CONTRACT", "gls-GLS-5000-BA-PLAT").strip()

    payload = {
        "reference": str(cid),
        "carrierCode": carrier_code,
        "contractCode": contract_code,
        "shipper": {
            "name": os.environ.get("SPEDISCI_SENDER_NAME", "Mcmiss081"),
            "company": os.environ.get("SPEDISCI_SENDER_COMPANY", "Mcmiss081"),
            "phone": os.environ.get("SPEDISCI_SENDER_PHONE", ""),
            "email": os.environ.get("SPEDISCI_SENDER_EMAIL", ""),
            "address": {
                "street": os.environ.get("SPEDISCI_SENDER_STREET", "Via Napoli 1"),
                "city": os.environ.get("SPEDISCI_SENDER_CITY", "NAPOLI"),
                "province": os.environ.get("SPEDISCI_SENDER_PROVINCE", "NA"),
                "postalCode": os.environ.get("SPEDISCI_SENDER_ZIP", "80141"),
                "countryCode": "IT",
            },
        },
        "recipient": {
            "name": nome,
            "phone": telefono,
            "email": email_dest,
            "address": {
                "street": indirizzo,
                "city": citta,
                "postalCode": cap,
                "province": provincia,
                "countryCode": nazione,
            },
        },
        "packages": [
            {
                "weight": {
                    "value": peso_kg,
                    "units": "KG",
                },
                "dimensions": {
                    "length": int(os.environ.get("SPEDISCI_PKG_L", 25)),
                    "width": int(os.environ.get("SPEDISCI_PKG_W", 20)),
                    "height": int(os.environ.get("SPEDISCI_PKG_H", 15)),
                    "units": "CM",
                },
            }
        ],
        "notes": f"Ordine Shopify #{cid}",
    }

    if importo_cod > 0:
        payload["cashOnDelivery"] = {
            "amount": importo_cod,
            "method": "CONT",
        }
    print(f"[DEBUG #1045] Dest: {citta} ({provincia}) {cap} {nazione} | Peso: {peso_kg}kg | COD: {importo_cod}")
    r_rates = requests.post(f"{base_api}/rates", headers=headers, json=payload, timeout=20)
    print(f"[DEBUG RATES] HTTP {r_rates.status_code}: {r_rates.text[:800]}")

    r_create = requests.post(
        f"{base_api}/shipments",
        headers=headers,
        json=payload,
        timeout=30,
    )
    if r_create.status_code not in (200, 201):
        raise RuntimeError(f"Errore creazione spedizione API per #{cid} (HTTP {r_create.status_code}): {r_create.text}")

    dati_risposta = r_create.json().get("data") or r_create.json()
    trk = dati_risposta.get("trackingNumber", "")
    corr_obj = dati_risposta.get("carrier") or {}
    corr = corr_obj.get("name", "") if isinstance(corr_obj, dict) else (str(corr_obj) or "GLS")
    salva_tracking_locale(cid, trk, corr)
    print(f"[SPEDISCI API] Spedizione creata per #{cid} -> Corriere: {corr} | Tracking: {trk}")
    return trk, corr





    

    c = order.get("shipping_address") or order.get("billing_address") or {}
    nome = f"{c.get('first_name', '')} {c.get('last_name', '')}".strip() or "Cliente"
    indirizzo = f"{c.get('address1', '')} {c.get('address2', '')}".strip()
    cap = str(c.get("zip", "")).strip()
    citta = str(c.get("city", "")).strip()
    provincia = str(c.get("province_code", "")).strip()
    nazione = str(c.get("country_code", "IT")).strip().upper()
    telefono = str(c.get("phone") or order.get("phone") or "").strip()
    email_dest = str(order.get("email") or "").strip()

    peso_grammi = sum(float(i.get("grams") or 0) * int(i.get("quantity") or 1) for i in order.get("line_items", []))
    peso_kg = round(max(peso_grammi / 1000.0, 1.0), 2)

    is_contrassegno = (
        str(order.get("financial_status", "")).lower() == "pending"
        or "cod" in str(order.get("gateway", "")).lower()
        or "contrassegno" in str(order.get("gateway", "")).lower()
    )
    importo_cod = float(order.get("total_price") or 0) if is_contrassegno else 0.0


    corriere_default = os.environ.get("SPEDISCI_CARRIER", "gls").strip().lower()
    contratto_default = os.environ.get("SPEDISCI_CONTRACT", "GLS 5000 BA PLAT").strip()

    base_shipment = {
        "reference": str(cid),
        "recipient": {
            "name": nome,
            "phone": telefono,
            "email": email_dest,
            "address": {
                "street": indirizzo,
                "city": citta,
                "postalCode": cap,
                "province": provincia,
                "countryCode": nazione,
            },
        },
        "packages": [
            {
                "weight": {
                    "value": peso_kg,
                    "unit": "kg",
                },
                "dimensions": {
                    "length": int(os.environ.get("SPEDISCI_PKG_L", 25)),
                    "width": int(os.environ.get("SPEDISCI_PKG_W", 20)),
                    "height": int(os.environ.get("SPEDISCI_PKG_H", 15)),
                    "unit": "cm",
                },
            }
        ],
        "notes": f"Ordine Shopify #{cid}",
    }

    if importo_cod > 0:
        base_shipment["cashOnDelivery"] = importo_cod

    # 1. Chiedi all'API le tariffe/contratti validi per questa spedizione (/quotes)
    carrier_scelto = corriere_default
    contract_scelto = contratto_default
    try:
        r_quote = requests.post(
            f"{base_api}/quotes",
            headers=headers,
            json=base_shipment,
            timeout=20,
        )
        print(f"[SPEDISCI API] Quotes HTTP {r_quote.status_code}: {r_quote.text[:400]}")
        if r_quote.status_code in (200, 201):
            quotes_data = r_quote.json().get("data") or r_quote.json()
            if isinstance(quotes_data, list) and quotes_data:
                # Cerca prima GLS 5000 BA PLAT, altrimenti prende il primo contratto GLS disponibile
                scelta = next(
                    (q for q in quotes_data if "5000" in str(q) or "gls" in str(q).lower()),
                    quotes_data[0],
                )
                carrier_scelto = scelta.get("carrier") or carrier_scelto
                contract_scelto = scelta.get("contract") or scelta.get("contractCode") or contract_scelto
    except Exception as e_q:
        print(f"[SPEDISCI API] Avviso quotes: {e_q}")

    payload = dict(base_shipment)
    payload["carrier"] = carrier_scelto
    if contract_scelto:
        payload["contract"] = contract_scelto

    r_create = requests.post(
        f"{base_api}/shipments",
        headers=headers,
        json=payload,
        timeout=30,
    )



    
    if r_create.status_code not in (200, 201):
        raise RuntimeError(f"Errore creazione spedizione API per #{cid} (HTTP {r_create.status_code}): {r_create.text}")

    dati_risposta = r_create.json().get("data") or r_create.json()
    trk = dati_risposta.get("trackingNumber", "")
    corr = dati_risposta.get("carrier") or corriere_default
    salva_tracking_locale(cid, trk, corr)
    print(f"[SPEDISCI API] Spedizione creata per #{cid} -> Corriere: {corr} | Tracking: {trk}")
    return trk, corr


   



def _aggiorna_secret_github(secret_name, secret_value):
    gh_pat = os.environ.get("GH_PAT", "")
    if not gh_pat:
        return
    from nacl import encoding, public
    host_gh = ".".join(["api", "github", "com"])
    headers = {"Authorization": f"Bearer {gh_pat}", "Accept": "application/vnd.github+json"}
    key_res = requests.get(f"https://{host_gh}/repos/{REPO_NAME}/actions/secrets/public-key", headers=headers, timeout=15).json()
    pub_key = public.PublicKey(key_res["key"].encode("utf-8"), encoding.Base64Encoder())
    encrypted = base64.b64encode(public.SealedBox(pub_key).encrypt(secret_value.encode("utf-8"))).decode("utf-8")
    requests.put(
        f"https://{host_gh}/repos/{REPO_NAME}/actions/secrets/{secret_name}",
        headers=headers,
        json={"encrypted_value": encrypted, "key_id": key_res["key_id"]},
        timeout=15,
    )

def _get_tiktok_api_token():
    app_key = os.environ.get("TIKTOK_APP_KEY", "")
    app_secret = os.environ.get("TIKTOK_APP_SECRET", "")
    refresh_token = os.environ.get("TIKTOK_REFRESH_TOKEN", "")
    if not (app_key and app_secret and refresh_token):
        raise RuntimeError("Credenziali API TikTok (APP_KEY, APP_SECRET, REFRESH_TOKEN) mancanti nei Secrets")

    host_auth = ".".join(["auth", "tiktok-shops", "com"])
    res = requests.get(
        f"https://{host_auth}/api/v2/token/refresh",
        params={
            "app_key": app_key,
            "app_secret": app_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
        timeout=15,
    ).json()

    if res.get("code") != 0:
        raise RuntimeError(f"Errore rinnovo token TikTok: {res}")

    data = res["data"]
    nuovo_refresh = data.get("refresh_token")
    if nuovo_refresh and nuovo_refresh != refresh_token:
        os.environ["TIKTOK_REFRESH_TOKEN"] = nuovo_refresh
        _aggiorna_secret_github("TIKTOK_REFRESH_TOKEN", nuovo_refresh)
    return data["access_token"]

def leggi_ordini_tiktok_seller(page=None, con_esito=False):
    """Legge gli ordini (IT + Francia, Spagna, Germania, ecc.) interrogando tutti gli shops europei collegati."""
    import hmac
    import hashlib

    mappa_stati = {
        "UNPAID": "Non pagato",
        "ON_HOLD": "In sospeso",
        "AWAITING_SHIPMENT": "In attesa di spedizione",
        "PARTIALLY_SHIPPING": "In attesa di spedizione",
        "AWAITING_COLLECTION": "In attesa di ritiro",
        "IN_TRANSIT": "In transito",
        "DELIVERED": "Consegnati",
        "COMPLETED": "Consegnati",
        "CANCELLED": "Annullato",
    }

    mappa_paesi = {
        "IT": "Italia", "FR": "Francia", "DE": "Germania", "ES": "Spagna",
        "AT": "Austria", "BE": "Belgio", "NL": "Paesi Bassi", "PT": "Portogallo",
        "PL": "Polonia", "IE": "Irlanda", "GR": "Grecia", "RO": "Romania",
        "CH": "Svizzera", "GB": "Regno Unito", "UK": "Regno Unito"
    }

    ordini = {}
    esito_ok = False
    try:
        app_key = os.environ["TIKTOK_APP_KEY"]
        app_secret = os.environ["TIKTOK_APP_SECRET"]
        access_token = _get_tiktok_api_token()
        host_api = ".".join(["open-api", "tiktokglobalshop", "com"])

        def firma_api(path, params, body_str=""):
            sorted_keys = sorted(k for k in params.keys() if k not in ("sign", "access_token"))
            param_str = "".join(f"{k}{params[k]}" for k in sorted_keys)
            sign_string = f"{app_secret}{path}{param_str}{body_str}{app_secret}"
            return hmac.new(app_secret.encode("utf-8"), sign_string.encode("utf-8"), hashlib.sha256).hexdigest()

        # 1. Recupera TUTTI gli shops (Italia, Francia, Spagna, ecc.) associati all'account
        path_shops = "/authorization/202309/shops"
        p_shops = {"app_key": app_key, "timestamp": str(int(time.time()))}
        p_shops["sign"] = firma_api(path_shops, p_shops)
        res_shops = requests.get(
            f"https://{host_api}{path_shops}",
            params=p_shops,
            headers={"x-tts-access-token": access_token},
            timeout=15,
        ).json()

        shops_list = res_shops.get("data", {}).get("shops", [])
        if not shops_list and os.environ.get("TIKTOK_SHOP_CIPHER"):
            shops_list = [{"cipher": os.environ["TIKTOK_SHOP_CIPHER"], "region": "IT"}]

        path_orders = "/order/202309/orders/search"

        def esegui_ricerca_shop(cipher, body_dict, page_size):
            params = {
                "app_key": app_key,
                "timestamp": str(int(time.time())),
                "shop_cipher": cipher,
                "page_size": str(page_size),
                "sort_field": "create_time",
                "sort_order": "DESC",
            }
            body_str = json.dumps(body_dict, separators=(",", ":"))
            params["sign"] = firma_api(path_orders, params, body_str)
            res = requests.post(
                f"https://{host_api}{path_orders}",
                params=params,
                headers={"Content-Type": "application/json", "x-tts-access-token": access_token},
                data=body_str,
                timeout=20,
            ).json()
            if res.get("code") != 0:
                print(f"[TIKTOK API] Avviso shop {cipher[:10]}...: {res.get('message')}")
                return []
            return res.get("data", {}).get("orders", [])

        tutti_raw = []
        tot_da_spedire = 0
                # Diagnostica diretta su ordine Spagna 577022630360553926
        p_det = {
            "app_key": app_key,
            "timestamp": str(int(time.time())),
            "shop_cipher": shops_list[0]["cipher"],
            "ids": "577022630360553926",
        }
        p_det["sign"] = firma_api("/order/202309/orders", p_det)
        res_det = requests.get(
            f"https://{host_api}/order/202309/orders",
            params=p_det,
            headers={"x-tts-access-token": access_token},
            timeout=15,
        ).json()
        print("[DEBUG ORDINE SPAGNA]:", json.dumps(res_det, ensure_ascii=False))

        # 2. Interroga ogni mercato europeo (IT, FR, ES, ecc.)
        for sh in shops_list:
            cipher = sh.get("cipher")
            sh_region = str(sh.get("region") or "").upper()
            if not cipher:
                continue
            da_sped = esegui_ricerca_shop(cipher, {"order_status": "AWAITING_SHIPMENT"}, 50)
            tot_da_spedire += len(da_sped)
            recenti = esegui_ricerca_shop(cipher, {}, 25)
            for item in da_sped + recenti:
                item["_shop_region"] = sh_region
                item["_shop_cipher"] = cipher
                tutti_raw.append(item)

        # Ordina tutti gli ordini (Italia + Estero) dal più recente al più vecchio
        tutti_raw.sort(key=lambda x: x.get("create_time", 0), reverse=True)

        # Metti sempre in cima quelli in attesa di spedizione
        ordinati = [x for x in tutti_raw if str(x.get("status") or "").upper() in ("AWAITING_SHIPMENT", "PARTIALLY_SHIPPING")] + \
                   [x for x in tutti_raw if str(x.get("status") or "").upper() not in ("AWAITING_SHIPMENT", "PARTIALLY_SHIPPING")]

        for o in ordinati:
            cid = str(o.get("id", "")).strip()
            if not cid or cid in ordini:
                continue

            items = o.get("line_items", [])
            num_art = sum(item.get("quantity", 1) for item in items)
            addr = o.get("recipient_address", {})
            reg_code = str(addr.get("region_code") or o.get("_shop_region") or "").strip().upper()
            paese = mappa_paesi.get(reg_code, reg_code or "Estero")

            stato_raw = str(o.get("status") or "").upper()
            stato_it = mappa_stati.get(stato_raw, stato_raw)
            ts = o.get("create_time")
            data_ord = datetime.fromtimestamp(ts).strftime("%d/%m/%Y %H:%M") if ts else ""
            trk = str(o.get("tracking_number") or "").strip()
            corr = str(o.get("shipping_provider") or "").strip()

            ordini[cid] = {
                "id": cid,
                "data": data_ord,
                "cliente": o.get("buyer_user_id") or addr.get("name") or "Cliente TikTok",
                "articoli": f"{num_art} {'articolo' if num_art == 1 else 'articoli'}",
                "stato_tiktok": stato_it,
                "paese_destinazione": paese,
                "shop_cipher": o.get("_shop_cipher", ""),
                "tracking": trk,
                "corriere": corr,
                "evaso": stato_it in ("In attesa di ritiro", "In transito", "Consegnati"),
                "tipo_spedizione": str(o.get("shipping_type") or o.get("delivery_option_type") or "").strip().upper(),

            }

        esito_ok = True
        print(f"[TIKTOK API] Acquisiti {len(ordini)} ordini su {len(shops_list)} mercati ({tot_da_spedire} da spedire in priorità).")
    except Exception as e:
        print(f"[TIKTOK API] Errore lettura ordini: {e}")

    risultato = list(ordini.values())
    return (risultato, esito_ok) if con_esito else risultato


def evadi_tiktok_estero_api(cid, shop_cipher_ordine="", is_ristampa=False, tipo_stampa="tutto"):
    """Evade un ordine TikTok Estero (Spagna, Francia, ecc.) via API TikTok Shop senza passare da Spedisci.online."""
    import hmac
    import hashlib

    ldv_path = os.path.join(ARCHIVE_DIR, f"ldv_{cid}.pdf")
    ddt_path = os.path.join(ARCHIVE_DIR, f"ddt_tt_{cid}.pdf")

    try:
        app_key = os.environ["TIKTOK_APP_KEY"]
        app_secret = os.environ["TIKTOK_APP_SECRET"]
        access_token = _get_tiktok_api_token()
        host_api = ".".join(["open-api", "tiktokglobalshop", "com"])

        def firma_api(path, params, body_str=""):
            sorted_keys = sorted(k for k in params.keys() if k not in ("sign", "access_token"))
            param_str = "".join(f"{k}{params[k]}" for k in sorted_keys)
            sign_string = f"{app_secret}{path}{param_str}{body_str}{app_secret}"
            return hmac.new(app_secret.encode("utf-8"), sign_string.encode("utf-8"), hashlib.sha256).hexdigest()

        # Se non abbiamo il shop_cipher dell'ordine, lo cerchiamo tra tutti i mercati
        ciphers_da_provare = [shop_cipher_ordine] if shop_cipher_ordine else []
        if not ciphers_da_provare:
            p_sh = {"app_key": app_key, "timestamp": str(int(time.time()))}
            p_sh["sign"] = firma_api("/authorization/202309/shops", p_sh)
            r_sh = requests.get(f"https://{host_api}/authorization/202309/shops", params=p_sh, headers={"x-tts-access-token": access_token}, timeout=15).json()
            ciphers_da_provare = [s["cipher"] for s in r_sh.get("data", {}).get("shops", []) if s.get("cipher")]

        order_data = None
        cipher_valido = ""
        path_order = "/order/202309/orders"
        for cp in ciphers_da_provare:
            p_ord = {"app_key": app_key, "timestamp": str(int(time.time())), "shop_cipher": cp, "ids": str(cid)}
            p_ord["sign"] = firma_api(path_order, p_ord)
            res_ord = requests.get(f"https://{host_api}{path_order}", params=p_ord, headers={"x-tts-access-token": access_token}, timeout=20).json()
            if res_ord.get("code") == 0 and res_ord.get("data", {}).get("orders"):
                order_data = res_ord["data"]["orders"][0]
                cipher_valido = cp
                break

        if not order_data:
            raise RuntimeError(f"Ordine estero {cid} non trovato su nessun mercato europeo")

        packages = order_data.get("packages", [])
        if not packages or not packages[0].get("id"):
            raise RuntimeError(f"Nessun package_id trovato per ordine estero {cid}")
        package_id = str(packages[0]["id"])

        # Prenota la spedizione su TikTok (Ship Package) se non è ristampa
        stato_attuale = str(order_data.get("status") or "").upper()
        if not is_ristampa and stato_attuale in ("AWAITING_SHIPMENT", "PARTIALLY_SHIPPING"):
            path_ship = f"/fulfillment/202309/packages/{package_id}/ship"
            p_ship = {"app_key": app_key, "timestamp": str(int(time.time())), "shop_cipher": cipher_valido}
            body_ship = json.dumps({"handover_method": "PICKUP"}, separators=(",", ":"))
            p_ship["sign"] = firma_api(path_ship, p_ship, body_ship)
            res_ship = requests.post(
                f"https://{host_api}{path_ship}",
                params=p_ship,
                headers={"Content-Type": "application/json", "x-tts-access-token": access_token},
                data=body_ship,
                timeout=20,
            ).json()
            if res_ship.get("code") != 0:
                raise RuntimeError(f"Errore creazione etichetta TikTok {cid}: {res_ship}")
            print(f"[TIKTOK ESTERO] Etichetta creata via API per {cid} (package_id={package_id}).")
            time.sleep(2)

        def scarica_doc_tiktok(doc_type, dest_path):
            path_doc = f"/fulfillment/202309/packages/{package_id}/shipping_documents"
            p_doc = {
                "app_key": app_key,
                "timestamp": str(int(time.time())),
                "shop_cipher": cipher_valido,
                "document_type": doc_type,
                "document_size": "A6",

            }
            p_doc["sign"] = firma_api(path_doc, p_doc)
            res_doc = requests.get(f"https://{host_api}{path_doc}", params=p_doc, headers={"x-tts-access-token": access_token}, timeout=20).json()
            if res_doc.get("code") != 0:
                raise RuntimeError(f"Errore download {doc_type}: {res_doc}")
            doc_url = res_doc.get("data", {}).get("doc_url")
            pdf_bytes = requests.get(doc_url, timeout=30).content
            if len(pdf_bytes) <= 500 or not pdf_bytes.startswith(b"%PDF-"):
                raise RuntimeError(f"PDF {doc_type} non valido per {cid}")
            with open(dest_path, "wb") as f:
                f.write(pdf_bytes)
            return True

        ldv_ok = False
        if tipo_stampa in ("tutto", "ldv"):
            if scarica_doc_tiktok("SHIPPING_LABEL", ldv_path):
                ldv_ok = stampa_pdf(ldv_path, is_ldv=True)

        bolla_ok = False
        if tipo_stampa in ("tutto", "bolla"):
            if tipo_stampa == "tutto" and not ldv_ok:
                print(f"[TIKTOK ESTERO] {cid}: LDV non stampata, bolla bloccata.")
            elif scarica_doc_tiktok("PACKING_SLIP", ddt_path):
                bolla_ok = stampa_pdf(ddt_path, is_ldv=False)

        return {"id": cid, "ldv_stampata": ldv_ok, "bolla_stampata": bolla_ok}

    except Exception as e:
        print(f"[TIKTOK ESTERO] Errore evasione ordine {cid}: {e}")
        return {"id": cid, "ldv_stampata": False, "bolla_stampata": False}

import os  # Assicurati che sia importato in cima al file

def crea_distinte_spedisci():
    """Chiude la distinta su Angel Spedisci.online per tutti i contratti attivi (Interno, GLS, ecc.) affinché trasmetta i tracking."""
    distinte_create = 0
    cartella_download = os.path.join(os.path.expanduser("~"), "Downloads")

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp("http://localhost:9222")
        
        # Copia i cookie dal Chrome già aperto e crea un contesto che autorizza i download
        cookies = browser.contexts[0].cookies()
        context = browser.new_context(accept_downloads=True)
        context.add_cookies(cookies)
        page = context.new_page()

        # Autorizza forzatamente i download via CDP nella cartella reale dell'utente
        cdp = context.new_cdp_session(page)
        cdp.send("Browser.setDownloadBehavior", {
            "behavior": "allow",
            "downloadPath": cartella_download,
            "eventsEnabled": True
        })

        try:
            page.goto(f"{BASE_SPEDISCI}/shippinglists/create", wait_until="networkidle")
            page.wait_for_timeout(2500)
            if not assicura_login_spedisci(page):
                raise RuntimeError("Login Spedisci.online non riuscito per creazione distinta")
            if "/shippinglists/create" not in page.url:
                page.goto(f"{BASE_SPEDISCI}/shippinglists/create", wait_until="networkidle")
                page.wait_for_timeout(2500)

            # Individua la select del filtro Contratto
            select_contratto = page.locator("select").nth(1)
            opzioni = select_contratto.locator("option")
            valori_contratti = []
            for i in range(opzioni.count()):
                val = opzioni.nth(i).get_attribute("value") or ""
                txt = opzioni.nth(i).inner_text().strip()
                if val and txt and "tutti" not in txt.lower() and "seleziona" not in txt.lower():
                    valori_contratti.append((val, txt))

            print(f"[DISTINTA] Contratti rilevati: {[t for _, t in valori_contratti]}")

            for val, txt in valori_contratti:
                select_contratto.select_option(value=val)
                page.wait_for_timeout(2000)

                righe = page.locator("table tbody tr")
                num_righe = righe.count()
                if num_righe == 0 or "nessun" in righe.first.inner_text().lower():
                    print(f"[DISTINTA] Contratto '{txt}': nessuna spedizione da chiudere.")
                    continue

                # Clicca su "Seleziona 100" per selezionare tutte le LDV del contratto
                btn_sel100 = page.get_by_role("button", name="Seleziona 100")
                if btn_sel100.count() > 0:
                    btn_sel100.first.click()
                else:
                    chk_all = page.locator("table thead input[type='checkbox']").first
                    if chk_all.count() > 0:
                        chk_all.check(force=True)
                page.wait_for_timeout(1000)

                # Clicca sul pulsante blu "Crea Distinta"
                btn_crea = page.get_by_role("button", name="Crea Distinta")
                if btn_crea.count() > 0 and btn_crea.first.is_enabled():
                    btn_crea.first.click()
                    page.wait_for_timeout(2000)
                    # Conferma eventuale popup modale
                    for label_conf in ("Conferma", "Crea", "Sì", "OK"):
                        btn_ok = page.locator(".modal.show button, .swal2-confirm").filter(has_text=re.compile(label_conf, re.I))
                        if btn_ok.count() > 0 and btn_ok.first.is_visible():
                            btn_ok.first.click()
                            page.wait_for_timeout(2500)
                            break
                    distinte_create += 1
                    print(f"[DISTINTA] Distinta creata con successo per contratto '{txt}' ({num_righe} LDV).")
                    # Ricarica la pagina per passare puliti al secondo contratto
                    page.goto(f"{BASE_SPEDISCI}/shippinglists/create", wait_until="networkidle")
                    page.wait_for_timeout(2000)
                    select_contratto = page.locator("select").nth(1)

        finally:
            try:
                page.close()
                context.close()
            except Exception:
                pass
    return distinte_create





def assicura_chrome_debug():
    import socket
    def porta_aperta():
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(1)
            return s.connect_ex(("127.0.0.1", 9222)) == 0

    if porta_aperta():
        return

    
    print("[AVVIO] Porta 9222 chiusa: chiudo eventuali istanze Chrome senza debug e riavvio...")
    subprocess.run(["taskkill", "/F", "/IM", "chrome.exe"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2)

    subprocess.Popen([
        EDGE_PATH,
        "--remote-debugging-port=9222",
        "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={PROFILE_DIR}",
        "--no-first-run",
        "--no-default-browser-check",
        "https://tiktok.com"
    ])

    for _ in range(40):
        if porta_aperta():
            time.sleep(1)
            print("[AVVIO] Chrome pronto sulla porta 9222.")
            return
        time.sleep(0.5)

    raise RuntimeError("Chrome non ha aperto la porta 9222 entro 20s. Chiudi eventuali finestre Chrome bloccate e riprova.")


def elabora_spedizioni(orders_shopify, target_singolo=None, is_ristampa=False, tipo_stampa="tutto", forza_tt_api=False):
    if isinstance(target_singolo, dict) and (target_singolo.get("financial_status") == "refunded" or target_singolo.get("cancelled_at")):
        print("[SHOPIFY] Ordine rimborsato o annullato: nessuna evasione avviata.")
        return []

    tiktok_elaborati = []
    shopify_elaborati = []

    # --- 1. LATO TIKTOK API (ZERO CHROME, ZERO PORTA 9222) ---
    if not target_singolo or isinstance(target_singolo, str):
        ordini_tt_api, _ = leggi_ordini_tiktok_seller(None, con_esito=True)
        mappa_tt_api = {str(x["id"]): x for x in ordini_tt_api}

        if isinstance(target_singolo, str):
            info_tt = mappa_tt_api.get(str(target_singolo), {})
            paese_tt = str(info_tt.get("paese_destinazione", "")).strip().lower()
            tipo_sped = str(info_tt.get("tipo_spedizione", "")).strip().upper()
            if forza_tt_api or (paese_tt and paese_tt not in ("italia", "italy", "non verificato")) or tipo_sped == "PLATFORM":
                print(f"[TIKTOK API] Ordine {target_singolo} ({paese_tt}): evasione diretta via API TikTok (zero Chrome).")
                esito_est = evadi_tiktok_estero_api(
                    target_singolo,
                    shop_cipher_ordine=info_tt.get("shop_cipher", ""),
                    is_ristampa=is_ristampa,
                    tipo_stampa=tipo_stampa,
                )
                tiktok_elaborati.append(esito_est)
                target_singolo = "__GIA_ELABORATO__"

        elif target_singolo is None and not is_ristampa:
            for info_tt in ordini_tt_api:
                paese_tt = str(info_tt.get("paese_destinazione", "")).strip().lower()
                stato_tt = str(info_tt.get("stato_tiktok", "")).strip().lower()
                tipo_sped = str(info_tt.get("tipo_spedizione", "")).strip().upper()
                if stato_tt == "in attesa di spedizione" and (forza_tt_api or (paese_tt and paese_tt not in ("italia", "italy", "non verificato")) or tipo_sped == "PLATFORM"):
                    print(f"[TIKTOK API] Elaborazione automatica ordine {info_tt['id']} ({paese_tt}) via API TikTok (zero Chrome).")
                    esito_est = evadi_tiktok_estero_api(
                        info_tt["id"],
                        shop_cipher_ordine=info_tt.get("shop_cipher", ""),
                        is_ristampa=False,
                        tipo_stampa=tipo_stampa,
                    )
                    tiktok_elaborati.append(esito_est)

    # --- 2. CONTROLLA SE SERVE IL BROWSER INVISIBILE (ZERO PORTA 9222, COSTO ZERO API) ---
    if tipo_stampa == "bolla" and isinstance(target_singolo, dict):
        shopify_elaborati.append(target_singolo)
        serve_shopify_browser = False
    else:
        ci_sono_shopify_da_evadere = any(
            o.get("fulfillment_status") != "fulfilled"
            and not o.get("cancelled_at")
            and o.get("financial_status") != "refunded"
            for o in orders_shopify
        )
        serve_shopify_browser = isinstance(target_singolo, dict) or (
            target_singolo is None and not is_ristampa and ci_sono_shopify_da_evadere
        )

    serve_tiktok_browser = (target_singolo is None and not forza_tt_api) or (
        isinstance(target_singolo, str) and target_singolo != "__GIA_ELABORATO__"
    )

    if serve_shopify_browser or serve_tiktok_browser:
        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                user_data_dir=PROFILE_DIR,
                executable_path=EDGE_PATH,
                headless=True,
                accept_downloads=True,
                args=["--no-first-run", "--no-default-browser-check"],
            )
            page = context.pages[0] if context.pages else context.new_page()

            try:
                if serve_shopify_browser:
                    try:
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
                                for o in shopify_elaborati:
                                    cid = o.get("name", "").replace("#", "").strip()
                                    ldv_p = os.path.join(ARCHIVE_DIR, f"ldv_{cid}.pdf")
                                    if os.path.exists(ldv_p) and pdf_contiene_ordine(ldv_p, cid):
                                        o["_ldv_stampata"] = stampa_pdf(ldv_p, is_ldv=True)
                                    else:
                                        ldv_tmp = os.path.join(ARCHIVE_DIR, f"ldv_{cid}.tmp.pdf")
                                        if os.path.exists(ldv_tmp):
                                            os.remove(ldv_tmp)
                                        try:
                                            scaricata = scarica_ldv_spedisci_api(cid, ldv_tmp)
                                        except Exception as e_api:
                                            print(f"[SHOPIFY API] Errore download LDV #{cid}: {e_api}")
                                            scaricata = False
                                        if scaricata and pdf_contiene_ordine(ldv_tmp, cid):
                                            os.replace(ldv_tmp, ldv_p)
                                            o["_ldv_stampata"] = stampa_pdf(ldv_p, is_ldv=True)
                                        else:
                                            if os.path.exists(ldv_tmp):
                                                os.remove(ldv_tmp)
                                            o["_ldv_stampata"] = False
                                            print(f"[SHOPIFY] {cid}: LDV non verificata, bolla non avviata.")
                    except Exception as e_shop:
                        print(f"[SHOPIFY] Errore elaborazione ramo Shopify (proseguo con TikTok): {e_shop}")
                # --- LATO TIKTOK ITALIA SU ANGEL ---
                if serve_tiktok_browser:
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
                        paesi_non_italiani = (
                            "germany", "deutschland", "germania", "france", "francia",
                            "españa", "spain", "spagna", "belgium", "belgio", "netherlands",
                            "paesi bassi", "austria", "portugal", "portogallo", "poland",
                            "polonia", "switzerland", "svizzera", "romania", "greece",
                            "grecia", "ireland", "irlanda", "united kingdom", "regno unito",
                            "croatia", "croazia"
                        )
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
                                print(f"[TIKTOK] Ordine {info['id']} escluso da Angel: destinazione estera.")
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

                        if selezionati and tipo_stampa in ("tutto", "ldv"):
                            for info in selezionati:
                                cid = info["id"]
                                ldv_path = os.path.join(ARCHIVE_DIR, f"ldv_{cid}.pdf")
                                ldv_tmp = os.path.join(ARCHIVE_DIR, f"ldv_{cid}.tmp.pdf")
                                if os.path.exists(ldv_tmp):
                                    os.remove(ldv_tmp)
                                try:
                                    scaricata = scarica_ldv_spedisci_api(cid, ldv_tmp)
                                except Exception:
                                    scaricata = False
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
                    context.close()
                except Exception:
                    pass





    
    for o in shopify_elaborati:
        cid = o.get("name", "").replace("#", "").strip()
        if tipo_stampa == "bolla" or (tipo_stampa == "tutto" and o.get("_ldv_stampata")):
            crea_e_stampa_ddt_shopify(o, cid)
        if not is_ristampa and tipo_stampa == "tutto":
            trk, corr = leggi_tracking_locale(cid)
            evadi_ordine_shopify(o["id"], trk, corr)

    return tiktok_elaborati

def bandiera_nazione(codice_o_nome):
    val = str(codice_o_nome or "").strip()
    mappa_nomi = {
        "italia": "IT", "italy": "IT",
        "francia": "FR", "france": "FR",
        "spagna": "ES", "spain": "ES", "españa": "ES",
        "germania": "DE", "germany": "DE", "deutschland": "DE",
        "austria": "AT", "belgio": "BE", "belgium": "BE",
        "paesi bassi": "NL", "netherlands": "NL",
        "portogallo": "PT", "portugal": "PT",
        "polonia": "PL", "poland": "PL",
        "irlanda": "IE", "ireland": "IE",
        "grecia": "GR", "greece": "GR",
        "romania": "RO", "svizzera": "CH", "switzerland": "CH",
        "regno unito": "GB", "united kingdom": "GB",
    }
    iso = mappa_nomi.get(val.lower(), val.upper())
    if len(iso) == 2 and iso.isalpha():
        return "".join(chr(0x1F1E6 + ord(ch) - ord("A")) for ch in iso)
    return "🌍"




def sincronizza_dashboard_web(orders_shopify):
    if not GITHUB_TOKEN:
        return

    lista_tt = []
    visti_tt = set()
    lettura_seller_ok = False

    # Aggiorna lista è una sincronizzazione di sola lettura via API (senza browser).
    try:
        ord_seller_list, lettura_seller_ok = leggi_ordini_tiktok_seller(None, con_esito=True)
        for ord_seller in ord_seller_list:
            if ord_seller["id"] not in visti_tt:
                visti_tt.add(ord_seller["id"])
                lista_tt.append(ord_seller)
    except Exception as e:
        print(f"[SYNC] Errore lettura TikTok API: {e}")

    lista_shop = []
    for o in orders_shopify:
        if o.get("cancelled_at"):
            continue
        cid = o.get("name", "").replace("#", "").strip()
        c = o.get("shipping_address") or o.get("billing_address") or {}
        cod_paese = str(c.get("country_code") or "IT").strip().upper()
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
            "paese_destinazione": str(c.get("country_code") or "IT").strip().upper(),
            "ldv_creata": evaso_shop,
            "evaso": evaso_shop,
            "rimborsato": o.get("financial_status") == "refunded",
            "stato_pagamento": o.get("financial_status") or "",
            "tracking": trk,
            "corriere": corr,
            "paese_destinazione": cod_paese,
            "bandiera": bandiera_nazione(cod_paese),

        })

    headers = {"Authorization": f"Bearer {GITHUB_TOKEN}", "Accept": "application/vnd.github+json"}
    g = requests.get(GITHUB_API_URL, headers=headers, timeout=15)
    g.raise_for_status()
    dati_precedenti = g.json()
    sha = dati_precedenti.get("sha")
    ordini_precedenti = []
    try:
        contenuto_precedente = base64.b64decode(dati_precedenti.get("content", "")).decode("utf-8-sig").strip()
        dati_json_precedenti = json.loads(contenuto_precedente) if contenuto_precedente else {"orders": []}
        if not isinstance(dati_json_precedenti, dict):
            raise ValueError("Il JSON precedente non contiene un oggetto")
        ordini_precedenti = dati_json_precedenti.get("orders", [])
        if not isinstance(ordini_precedenti, list):
            raise ValueError("Il campo 'orders' del JSON precedente non è una lista")
    except Exception as e:
        print(f"[SYNC] Impossibile leggere l'elenco precedente: {e}")

    def record_tiktok_minimo(o):
        return {
            "id": str(o.get("id", "")),
            "data": str(o.get("data", "")),
            "cliente": str(o.get("cliente", "")),
            "articoli": str(o.get("articoli", "")),
            "stato_tiktok": str(o.get("stato_tiktok", "")),
            "paese_destinazione": str(o.get("paese_destinazione", "")),
            "shop_cipher": str(o.get("shop_cipher", "")),
            "tracking": str(o.get("tracking", "") or "").strip(),
            "corriere": str(o.get("corriere", "") or "").strip(),
            "bandiera": bandiera_nazione(o.get("paese_destinazione", "")),

        }

    if lettura_seller_ok:
        lista_tt_completa = [record_tiktok_minimo(o) for o in lista_tt]
    else:
        precedenti_tt = [o for o in ordini_precedenti if str(o.get("id", "")).startswith("57")]
        lista_tt_completa = [record_tiktok_minimo(o) for o in precedenti_tt]

    print(f"[SYNC TIKTOK] Acquisiti={len(lista_tt)}; salvati={len(lista_tt_completa)}; lettura_ok={lettura_seller_ok}")

    def chiave_data_ordine(ordine):
        valore = str(ordine.get("data") or "")
        for formato in ("%Y-%m-%d", "%d/%m/%Y %H:%M", "%d/%m/%Y"):
            try:
                candidato = valore[:16] if formato == "%d/%m/%Y %H:%M" else valore[:10]
                return datetime.strptime(candidato, formato)
            except ValueError:
                continue
        return datetime.min

    def is_da_evadere(ordine):
        if ordine.get("canale") == "Shopify":
            if ordine.get("rimborsato"):
                return False
            return not bool(ordine.get("evaso"))
        stato = str(ordine.get("stato_tiktok") or "").strip().lower()
        return stato in ("in attesa di spedizione", "in sospeso", "non pagato")

    da_evadere_tt = [o for o in lista_tt_completa if is_da_evadere(o)]
    gia_evasi_tt = [o for o in lista_tt_completa if not is_da_evadere(o)]

    lista_shop.sort(key=chiave_data_ordine, reverse=True)
    da_evadere_shop = [o for o in lista_shop if is_da_evadere(o)]
    gia_evasi_shop = [o for o in lista_shop if not is_da_evadere(o)]

    tutti_ordini = da_evadere_tt + da_evadere_shop + gia_evasi_tt + gia_evasi_shop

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
        return bool(ordine and str(ordine.get("stato_tiktok", "")).strip().lower() == "annullato")
    except Exception as e:
        print(f"[TIKTOK] Impossibile verificare lo stato annullato per {order_id}: {e}")
        return False










if __name__ == "__main__":
    arg_raw = sys.argv[1].strip() if len(sys.argv) > 1 else ""
    forza_tiktok_api = "|tt_api" in arg_raw.lower()
    comando = arg_raw.replace("|tt_api", "").replace("|TT_API", "").strip()
    comando = comando if comando else "nuovi"
    print(f"[AVVIO] Comando ricevuto: '{comando}' | TikTok API forzata: {forza_tiktok_api}")
    ordini_attuali = get_shopify_orders()

    if comando == "aggiorna":
        sincronizza_dashboard_web(ordini_attuali)
    elif comando == "nuovi":
        elabora_spedizioni(ordini_attuali, None, is_ristampa=False, tipo_stampa="tutto", forza_tt_api=forza_tiktok_api)
        time.sleep(4)
        sincronizza_dashboard_web(get_shopify_orders())
    elif comando == "distinta":
        assicura_chrome_debug()
        create_count = crea_distinte_spedisci()
        time.sleep(4)
        sincronizza_dashboard_web(get_shopify_orders())
        print(f"Distinte chiuse: {create_count}. Tracking sincronizzati.")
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
                elabora_spedizioni(ordini_attuali, cid_cercato, is_ristampa=is_ristampa, tipo_stampa=tipo_stampa, forza_tt_api=forza_tiktok_api)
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
            time.sleep(4)
            sincronizza_dashboard_web(get_shopify_orders())
