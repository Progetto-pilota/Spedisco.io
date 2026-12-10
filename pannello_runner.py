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


def trova_sumatra():
    """Trova SumatraPDF anche quando il runner Windows usa un profilo diverso."""
    candidati = [
        SUMATRA_PATH,
        os.path.join(os.path.expanduser("~"), "AppData", "Local", "SumatraPDF", "SumatraPDF.exe"),
        r"C:\Program Files\SumatraPDF\SumatraPDF.exe",
        r"C:\Program Files (x86)\SumatraPDF\SumatraPDF.exe",
    ]
    for candidato in candidati:
        if candidato and os.path.isfile(candidato):
            return candidato
    return ""


def stampa_pdf(percorso_pdf, is_ldv=False):
    tipo_documento = "LDV" if is_ldv else "BOLLA TIKTOK/ DDT"
    if not os.path.exists(percorso_pdf) or os.path.getsize(percorso_pdf) <= 500:
        print(f"[STAMPA] {tipo_documento}: file mancante o non valido: {percorso_pdf}")
        return False
    try:
        with open(percorso_pdf, "rb") as f:
            if not f.read(5).startswith(b"%PDF-"):
                print(f"[STAMPA] {tipo_documento}: il file non è un PDF valido: {percorso_pdf}")
                return False
        sumatra = trova_sumatra()
        if not sumatra:
            print(f"[STAMPA] ERRORE {tipo_documento}: SumatraPDF non trovato. Percorso profilo runner: {os.path.expanduser('~')}")
            return False
        nome_reale = risolvi_nome_stampante(is_ldv=is_ldv)
        print(f"[STAMPA] {tipo_documento}: invio '{os.path.basename(percorso_pdf)}' alla stampante '{nome_reale}' con '{sumatra}'...")
        cmd = [sumatra, "-print-to", nome_reale]
        if is_ldv:
            cmd.extend(["-print-settings", "noscale,portrait"])
        cmd.extend(["-silent", percorso_pdf])
        risultato = subprocess.run(cmd, check=False, timeout=90, capture_output=True, text=True)
        if risultato.returncode != 0:
            print(f"[STAMPA] ERRORE {tipo_documento}: SumatraPDF codice {risultato.returncode}; stdout={risultato.stdout[-500:]}; stderr={risultato.stderr[-500:]}")
            return False
        print(f"[STAMPA] OK {tipo_documento}: comando inviato alla stampante '{nome_reale}'. La stampa fisica va comunque verificata.")
        return True
    except Exception as e:
        print(f"[STAMPA] ERRORE {tipo_documento}: invio alla stampante fallito: {e}")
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
        try:
            from pypdf import PdfReader
            reader = PdfReader(percorso_pdf)
            testo = "\n".join((pagina.extract_text() or "") for pagina in reader.pages)
        except Exception:
            try:
                import fitz
                doc = fitz.open(percorso_pdf)
                testo = "\n".join(p.get_text() for p in doc)
                doc.close()
            except Exception as e:
                # Il download è stato richiesto dopo aver selezionato la riga
                # dell'ordine con ID esatto. Se il runner non ha librerie PDF,
                # non blocchiamo la stampa di un PDF strutturalmente valido.
                print(f"[PDF] Estrazione testo non disponibile ({e}); PDF valido scaricato dalla riga ordine {cid} selezionata.")
                return True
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
    """Scarica la bolla A6 del preciso ordine TikTok e la invia alla stampante DDT."""
    ddt_pdf = os.path.join(ARCHIVE_DIR, f"ddt_tt_{cid}.pdf")
    ddt_tmp = os.path.join(ARCHIVE_DIR, f"ddt_tt_{cid}.tmp.pdf")
    for path in (ddt_tmp,):
        if os.path.exists(path):
            os.remove(path)

    try:
        page.goto("https://seller-it.tiktok.com/order?selected_sort=6&tab=shipped", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(3500)
    except Exception as e:
        print(f"[TIKTOK SELLER] Errore apertura pagina ordini: {e}")
        return False

    if "login" in page.url.lower():
        mostra_popup("TikTok Seller disconnesso: effettua il login nel profilo Chrome del runner!")
        return False

    # Cerca l'ordine esatto, evitando di aprire il menu di un'altra riga.
    search_inp = page.locator('input[placeholder*="Cerca ID ordine"], input[placeholder*="Cerca"]').first
    if search_inp.count() > 0:
        try:
            search_inp.fill(str(cid))
            search_inp.press("Enter")
            page.wait_for_timeout(2500)
        except Exception as e:
            print(f"[TIKTOK SELLER] Ricerca ordine {cid} non riuscita: {e}")

    pannello = page.locator(f'div[data-log_main_order_id="{cid}"]').first
    if pannello.count() == 0:
        print(f"[TIKTOK SELLER] Ordine {cid} non trovato nella scheda Spediti. Bolla non stampata.")
        return False

    # Protezione ristampa: TikTok non consente più di ristampare la bolla
    # di accompagnamento quando l'ordine è già In transito.
    try:
        stato_ordine = (pannello.inner_text(timeout=5000) or "").lower()
        stato_ordine_norm = re.sub(r"\s+", " ", stato_ordine)
        if re.search(r"\bin\s+transito\b", stato_ordine_norm):
            print(f"[RISTAMPA] Ordine TikTok {cid} IN TRANSITO: ristampa bolla di accompagnamento bloccata. La LDV resta gestita separatamente.")
            return False
    except Exception as e:
        # Se non riusciamo a leggere lo stato, non rischiamo una ristampa
        # non autorizzata: la bolla viene bloccata, senza fermare la LDV.
        print(f"[RISTAMPA] Stato TikTok non verificabile per {cid}: bolla bloccata per sicurezza ({e}).")
        return False

    # Nel Seller Center il menu è il pulsante con freccia accanto a
    # "Modifica le informazioni". Se il markup cambia, non si clicca una riga casuale.
    menu_aperto = False
    if pannello.count() > 0:
        try:
            candidati = pannello.locator('button, [role="button"]')
            for i in range(candidati.count() - 1, -1, -1):
                el = candidati.nth(i)
                label = ((el.get_attribute("aria-label") or "") + " " + (el.inner_text() or "")).lower()
                if "modifica" in label or "altre" in label or "more" in label or "azioni" in label or i == candidati.count() - 1:
                    try:
                        el.click(force=True)
                        page.wait_for_timeout(700)
                        if page.get_by_text("Stampa documenti", exact=True).count() > 0:
                            menu_aperto = True
                            break
                    except Exception:
                        continue
        except Exception as e:
            print(f"[TIKTOK SELLER] Errore apertura menu ordine {cid}: {e}")

    voce_stampa = page.get_by_text("Stampa documenti", exact=True).last
    if voce_stampa.count() == 0:
        print(f"[TIKTOK SELLER] Comando 'Stampa documenti' non trovato per ordine {cid}.")
        return False

    try:
        voce_stampa.click(force=True)
        modal = page.locator('div[role="dialog"]').filter(has_text="Stampa il documento").last
        modal.wait_for(state="visible", timeout=8000)
        # Seleziona specificamente la bolla A6, non una checkbox generica.
        label_bolla = modal.get_by_text("Bolla di accompagnamento (A6)", exact=False).first
        if label_bolla.count() == 0:
            raise RuntimeError("Opzione 'Bolla di accompagnamento (A6)' non trovata")
        checkbox = label_bolla.locator("xpath=preceding::input[@type='checkbox'][1]")
        if checkbox.count() == 0:
            checkbox = modal.locator('input[type="checkbox"]').first
        if checkbox.count() == 0:
            raise RuntimeError("Checkbox della bolla non trovata")
        if not checkbox.is_checked():
            checkbox.check(force=True)

        # La schermata mostrata dall'utente genera un PDF in una nuova scheda.
        # Prima si cattura la nuova scheda, poi si scarica il PDF con i cookie del contesto.
        btn_stampa = modal.get_by_role("button", name="Stampa", exact=True).last
        with context.expect_page(timeout=20000) as nuova_pagina:
            btn_stampa.click(force=True)
        pdf_page = nuova_pagina.value
        try:
            pdf_page.wait_for_load_state("domcontentloaded", timeout=15000)
            pdf_url = pdf_page.url
            if not pdf_url or pdf_url == "about:blank":
                raise RuntimeError("TikTok non ha aperto il PDF della bolla")
            response = context.request.get(pdf_url, timeout=30000)
            if response.status != 200:
                raise RuntimeError(f"Download PDF TikTok fallito: HTTP {response.status}")
            with open(ddt_tmp, "wb") as f:
                f.write(response.body())
        finally:
            try:
                pdf_page.close()
            except Exception:
                pass

        if not pdf_contiene_ordine(ddt_tmp, cid):
            raise RuntimeError(f"PDF bolla non valido o ID ordine {cid} non presente: stampa annullata")
        os.replace(ddt_tmp, ddt_pdf)
        esito = stampa_pdf(ddt_pdf, is_ldv=False)
        print(f"[TIKTOK SELLER] Bolla ordine {cid}: PDF verificato, invio stampa={esito}.")
        return esito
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



def crea_distinte_tiktok(page):
    """Chiude le spedizioni in attesa di distinta, separando i due contratti."""
    url = f"{BASE_SPEDISCI}/shippinglists/create"
    risultati = {}
    for nome_contratto, token in (("Interno - interno", "interno"), ("GLS - GLS 5000 BA PLAT", "gls 5000 ba plat")):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            page.get_by_text("Crea Distinta", exact=False).first.wait_for(state="visible", timeout=15000)
            page.wait_for_timeout(1200)

            select_contratto = None
            opzione_scelta = None
            selects = page.locator("select:visible")
            for i in range(selects.count()):
                sel = selects.nth(i)
                try:
                    opzioni = sel.locator("option")
                    testi = [opzioni.nth(j).inner_text().strip() for j in range(opzioni.count())]
                    candidata = next((t for t in testi if token in t.lower()), None)
                    if candidata:
                        select_contratto, opzione_scelta = sel, candidata
                        break
                except Exception:
                    continue
            if select_contratto is None:
                raise RuntimeError(f"menu Contratto senza opzione riconoscibile per {nome_contratto}")

            select_contratto.select_option(label=opzione_scelta)
            page.wait_for_timeout(1800)

            # La tabella mostra soltanto spedizioni ancora in attesa di chiusura
            # per il contratto selezionato. Selezioniamo tutte le righe disponibili.
            tabella = page.locator("table:visible").last
            righe = tabella.locator("tbody tr")
            if righe.count() == 0 or "nessun dato" in tabella.inner_text().lower():
                risultati[nome_contratto] = 0
                print(f"[DISTINTA] Nessuna spedizione in attesa per {nome_contratto}.")
                continue

            intestazione = tabella.locator("thead input[type='checkbox']").first
            if intestazione.count() and intestazione.is_enabled():
                if not intestazione.is_checked():
                    intestazione.check(force=True)
            else:
                # Fallback: spunta tutte le checkbox delle righe, senza toccare
                # controlli esterni alla tabella.
                checks = tabella.locator("tbody input[type='checkbox']")
                for j in range(checks.count()):
                    chk = checks.nth(j)
                    if chk.is_enabled() and not chk.is_checked():
                        chk.check(force=True)

            checks_selezionate = tabella.locator("tbody input[type='checkbox']:checked").count()
            if checks_selezionate == 0:
                raise RuntimeError(f"nessuna spedizione selezionata per {nome_contratto}")

            btn = page.get_by_role("button", name=re.compile(r"^Crea Distinta$", re.I)).last
            if btn.count() == 0:
                btn = page.locator('button:has-text("Crea Distinta")').last
            if btn.count() == 0 or not btn.is_enabled():
                raise RuntimeError(f"pulsante Crea Distinta non disponibile per {nome_contratto}")

            print(f"[DISTINTA] {nome_contratto}: creazione distinta per {checks_selezionate} spedizioni.")
            btn.click()
            page.wait_for_timeout(1200)
            # Alcune versioni chiedono una conferma ulteriore. Clicchiamo solo
            # un pulsante di conferma esplicito, se compare.
            conferma = page.get_by_role("button", name=re.compile(r"^(Conferma|Sì|Si|Crea|Procedi)$", re.I)).last
            if conferma.count() and conferma.is_visible():
                try:
                    conferma.click(timeout=3000)
                except Exception:
                    pass
            page.wait_for_timeout(2500)
            testo = page.locator("body").inner_text().lower()
            errore = any(x in testo for x in ("errore durante la creazione", "impossibile creare la distinta", "si è verificato un errore"))
            if errore:
                raise RuntimeError(f"Angel segnala un errore creando la distinta {nome_contratto}")
            risultati[nome_contratto] = checks_selezionate
            print(f"[DISTINTA] {nome_contratto}: richiesta di creazione completata per {checks_selezionate} spedizioni.")
        except Exception as e:
            risultati[nome_contratto] = False
            print(f"[DISTINTA] ERRORE {nome_contratto}: {e}")
    return risultati

def verifica_tiktok_spedito(page, cid, tentativi=5, attesa_ms=4000):
    """Conferma che l'ordine sia nella scheda Spediti con stato In attesa di ritiro."""
    for tentativo in range(1, tentativi + 1):
        ordini, lettura_ok = leggi_ordini_tiktok_seller(page, con_esito=True)
        if lettura_ok:
            ordine = next((o for o in ordini if str(o.get("id")) == str(cid)), None)
            if ordine and ordine.get("stato_tiktok") == "In attesa di ritiro":
                print(f"[TIKTOK] Ordine {cid} confermato: Spediti / In attesa di ritiro.")
                return True
            if ordine:
                print(f"[TIKTOK] Verifica {tentativo}/{tentativi} per {cid}: stato {ordine.get('stato_tiktok')}, non ancora In attesa di ritiro.")
            else:
                print(f"[TIKTOK] Verifica {tentativo}/{tentativi} per {cid}: ordine non trovato nelle schede operative.")
        else:
            print(f"[TIKTOK] Verifica {tentativo}/{tentativi} per {cid}: lettura Seller Center incompleta.")
        if tentativo < tentativi:
            page.wait_for_timeout(attesa_ms)
    print(f"[TIKTOK] NON CONFERMATO: {cid} risulta ancora da spedire o non è verificabile. Non viene dichiarato evaso.")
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
        if not pdf_contiene_ordine(ldv_path, cid, m_tracking.group(1) if m_tracking else tracking):
            os.remove(ldv_path)
            print(f"[SHIPPINGS] PDF scaricato ma non contiene l'ID {cid}: stampa bloccata.")
            return False
        print(f"[SHIPPINGS] LDV ordine {cid} scaricata e verificata: {ldv_path}")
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
                    celle = riga.locator("td")
                    # La data mostrata sotto il numero ordine nella tabella Seller
                    # è il riferimento dell'ordine. Non cercare date nel testo
                    # completo: lì compaiono anche scadenza e annullamento.
                    testo_cella_ordine = celle.nth(1).inner_text().strip() if celle.count() > 1 else ""
                    righe_cella_ordine = [x.strip() for x in testo_cella_ordine.split("\n") if x.strip()]
                    data_ord = next((x for x in righe_cella_ordine if cid not in x), "")
                    # Nella tabella Seller la colonna 'Spedisci a' segue lo stato ordine.
                    # Se non riusciamo a leggere il paese, il valore resta vuoto e
                    # l'ordine non sarà autorizzato all'evasione automatica.
                    paese = celle.nth(5).inner_text().strip() if celle.count() > 5 else ""
                    paese_norm = re.sub(r"[^a-z]", "", paese.lower())
                    paese_italia = paese_norm in ("italia", "italy", "it")
                    totale_match = re.search(r"\d+[.,]\d{2}\s*€", testo)
                    trk = ""
                    for candidato in re.findall(r"\b[A-Z0-9]{8,25}\b", testo):
                        if candidato != cid and not re.fullmatch(r"\d{8,}", candidato):
                            trk = candidato
                            break
                    cliente = "Cliente TikTok"
                    for linea in linee:
                        if linea == cid or linea.lower() in ("live", "1 articolo", "2 articoli"):
                            continue
                        if re.search(r"\d{2}/\d{2}/\d{4}", linea):
                            continue
                        if any(p in linea.lower() for p in ("articol", "in transito", "completato", "attesa di spedizione")):
                            continue
                        if len(linea) > 2:
                            cliente = linea
                            break
                    if trk:
                        salva_tracking_locale(cid, trk, "")
                    trk_locale, corr_locale = leggi_tracking_locale(cid)
                    trk = trk or trk_locale

                    # La scheda "Da spedire" di TikTok contiene anche ordini
                    # "In attesa di ritiro": sono già stati affidati al flusso
                    # logistico e NON devono generare una nuova LDV.
                    testo_lower = testo.lower()
                    if "in transito" in testo_lower:
                        stato_riga = "In transito"
                        da_spedire_effettivo = False
                        evaso_effettivo = True
                    elif "in attesa di spedizione" in testo_lower:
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

                    # Solo destinazioni italiane sono ammesse al flusso automatico.
                    # Il paese vuoto/non riconosciuto è trattato in modo prudenziale.
                    da_spedire_italia = da_spedire_effettivo and paese_italia
                    if not paese_italia and da_spedire_effettivo:
                        print(f"[TIKTOK] Ordine {cid} escluso dall'evasione automatica: destinazione '{paese or 'non rilevata'}'.")
                    ordini[cid] = {
                        "id": cid, "canale": "TikTok", "cliente": cliente,
                        "data": data_ord or "Data non disponibile",
                        "paese_destinazione": paese or "Non rilevato",
                        "destinazione_italia": paese_italia,
                        "totale": totale_match.group(0) if totale_match else "",
                        "evaso": evaso_effettivo, "ldv_creata": evaso_effettivo,
                        "da_spedire": da_spedire_italia, "stato_tiktok": stato_riga,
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
                    page.goto(f"{BASE_SPEDISCI}/shopify", wait_until="domcontentloaded", timeout=60000)
                    page.wait_for_timeout(3000)

                    if assicura_login_spedisci(page):
                        if "/shopify" not in page.url:
                            page.goto(f"{BASE_SPEDISCI}/shopify", wait_until="domcontentloaded", timeout=60000)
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
                            page.goto(f"{BASE_SPEDISCI}/shippings", wait_until="domcontentloaded", timeout=60000)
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
                    print(f"[TIKTOK] Ristampa SOLO BOLLA richiesta per {target_singolo}: apertura diretta della scheda Spediti.")
                    esito_bolla = stampa_ddt_tiktok_seller(page, context, target_singolo)
                    tiktok_elaborati.append({"id": target_singolo, "cliente": "", "bolla_stampata": esito_bolla})
                else:
                    # Prima fonte di verità: TikTok Seller. Lavoriamo soltanto
                    # sugli ordini che risultano realmente nella scheda Da spedire.
                    ordini_seller_iniziali, seller_iniziale_ok = leggi_ordini_tiktok_seller(page, con_esito=True)
                    if not seller_iniziale_ok:
                        raise RuntimeError("Lettura iniziale TikTok Seller incompleta: evasione interrotta per sicurezza")
                    ids_tiktok_da_spedire = {str(o.get("id")) for o in ordini_seller_iniziali
                                             if o.get("stato_tiktok") == "Da spedire" and o.get("da_spedire")}

                    page.goto(f"{BASE_SPEDISCI}/tiktok", wait_until="domcontentloaded", timeout=60000)
                    page.wait_for_timeout(2500)
                    if not assicura_login_spedisci(page):
                        raise RuntimeError("Login Spedisci.online non riuscito: flusso TikTok interrotto")
                    if "/tiktok" not in page.url:
                        page.goto(f"{BASE_SPEDISCI}/tiktok", wait_until="domcontentloaded", timeout=60000)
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
                        # L'ordine viene seguito se TikTok lo mostra ancora Da spedire,
                        # anche quando Angel ha già creato la spedizione e quindi non
                        # presenta più la dicitura "nessuna spedizione".
                        if info["id"] not in ids_tiktok_da_spedire:
                            continue
                        if not info.get("da_spedire"):
                            info["_spedizione_gia_creata"] = True
                            selezionati.append(info)
                            print(f"[TIKTOK] {info['id']}: spedizione già presente su Angel; salto la creazione e passo alla distinta.")
                            continue
                        # La tabella Angel usa una checkbox nella prima colonna; in alcune
                        # versioni il controllo nativo è nascosto e viene attivato dal label
                        # o dal contenitore grafico. La riga è già stata identificata tramite
                        # ID ordine esatto, quindi operiamo esclusivamente sulla sua prima cella.
                        cella_check = riga.locator("td").first
                        chk = cella_check.locator('input[type="checkbox"]').first
                        selezionata = False
                        try:
                            if chk.count() > 0:
                                if chk.is_checked():
                                    selezionata = True
                                else:
                                    try:
                                        chk.check(force=True, timeout=3000)
                                    except Exception:
                                        # Input nascosto: attiva il label associato.
                                        lab = cella_check.locator("label").first
                                        if lab.count() > 0:
                                            lab.click(force=True, timeout=3000)
                                    if chk.is_checked():
                                        selezionata = True
                            else:
                                # Checkbox personalizzata: prova solo controlli grafici
                                # contenuti nella cella iniziale della riga dell'ordine.
                                custom = cella_check.locator(
                                    '[role="checkbox"], label, .form-check, .custom-checkbox, .checkbox'
                                ).first
                                if custom.count() > 0 and custom.is_visible():
                                    custom.click(force=True, timeout=3000)
                                    aria = custom.get_attribute("aria-checked")
                                    cls = (custom.get_attribute("class") or "").lower()
                                    selezionata = aria == "true" or any(x in cls for x in ("checked", "active", "selected"))
                                else:
                                    # Ultimo fallback: click sulla cella checkbox, mai sulla riga intera.
                                    cella_check.click(force=True, timeout=3000)
                                    inputs_dopo = cella_check.locator('input[type="checkbox"]')
                                    if inputs_dopo.count() > 0:
                                        selezionata = inputs_dopo.first.is_checked()
                                    else:
                                        aria = cella_check.get_attribute("aria-checked")
                                        cls = (cella_check.get_attribute("class") or "").lower()
                                        selezionata = aria == "true" or any(x in cls for x in ("checked", "active", "selected"))
                        except Exception as e_chk:
                            print(f"[TIKTOK] Errore selezione checkbox {info['id']}: {e_chk}")

                        if not selezionata:
                            try:
                                html_check = cella_check.evaluate("el => el.outerHTML")
                            except Exception:
                                html_check = "<cella non leggibile>"
                            print(f"[TIKTOK] Checkbox non confermata per {info['id']}: ordine NON spedito. Cella: {html_check[:900]}")
                            continue
                        info["_checkbox_selezionata"] = True
                        selezionati.append(info)
                        print(f"[TIKTOK] Checkbox selezionata e verificata per {info['id']}.")

                    # Se l'ordine è ancora Da spedire su TikTok ma non compare
                    # più nella tabella Importa Ordini di Angel, può avere già una
                    # spedizione creata. Lo includiamo per chiudere le distinte e
                    # verificare lo stato, senza generare una seconda etichetta.
                    ids_gia_presenti = {x["id"] for x in selezionati}
                    ids_da_considerare = ids_tiktok_da_spedire
                    if isinstance(target_singolo, str):
                        ids_da_considerare = {target_singolo} if target_singolo in ids_tiktok_da_spedire else set()
                    for cid_mancante in sorted(ids_da_considerare - ids_gia_presenti):
                        selezionati.append({
                            "id": cid_mancante, "canale": "TikTok", "cliente": "Cliente TikTok",
                            "da_spedire": True, "_spedizione_gia_creata": True,
                            "_non_presente_tabella_importazione": True
                        })
                        print(f"[TIKTOK] {cid_mancante}: ancora Da spedire su TikTok ma assente dalla tabella Angel; verifico le distinte senza creare una nuova etichetta.")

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
                            if info.get("_non_presente_tabella_importazione"):
                                print(f"[TIKTOK] {cid}: nessun nuovo download LDV, verifico la spedizione già esistente e la distinta.")
                                continue
                            ldv_path = os.path.join(ARCHIVE_DIR, f"ldv_{cid}.pdf")
                            ldv_tmp = os.path.join(ARCHIVE_DIR, f"ldv_{cid}.tmp.pdf")
                            if os.path.exists(ldv_tmp):
                                os.remove(ldv_tmp)
                            scaricata = scarica_ldv_da_shippings(page, context, cid, percorso_destinazione=ldv_tmp)
                            if scaricata and pdf_contiene_ordine(ldv_tmp, cid):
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

                    # RISTAMPA completa: dopo la LDV ristampa anche la bolla TikTok.
                    # Non ricrea spedizioni/distinte e non modifica lo stato dell'ordine.
                    if is_ristampa and tipo_stampa == "tutto":
                        ids_bolla = {x.get("id") for x in selezionati if x.get("id")}
                        if isinstance(target_singolo, str):
                            ids_bolla.add(target_singolo)
                        for cid_bolla in sorted(ids_bolla):
                            esito = stampa_ddt_tiktok_seller(page, context, cid_bolla)
                            for info in selezionati:
                                if info.get("id") == cid_bolla:
                                    info["bolla_stampata"] = esito
                            print(f"[RISTAMPA] Ordine TikTok {cid_bolla}: bolla {'inviata' if esito else 'NON stampata'}.")

                    # Le distinte sono il passaggio che comunica a TikTok la chiusura
                    # logistica. Chiudiamo separatamente i due contratti, anche quando
                    # l'etichetta era già stata creata in una precedente esecuzione.
                    esiti_distinte = {}
                    if selezionati and not is_ristampa and tipo_stampa in ("tutto", "ldv"):
                        esiti_distinte = crea_distinte_tiktok(page)

                    # Criterio unico di evasione: TikTok deve mostrare l'ordine in
                    # Spediti con stato esatto "In attesa di ritiro".
                    if selezionati and not is_ristampa and tipo_stampa in ("tutto", "ldv"):
                        for info in selezionati:
                            confermato = verifica_tiktok_spedito(page, info["id"], tentativi=5, attesa_ms=5000)
                            info["evaso_confermato_tiktok"] = confermato
                            info["stato_evasione"] = ("Spediti / In attesa di ritiro" if confermato
                                                       else "Da verificare: TikTok non risulta Spediti / In attesa di ritiro")
                            info["distinte_create"] = esiti_distinte
                            if tipo_stampa == "tutto" and confermato:
                                info["bolla_stampata"] = stampa_ddt_tiktok_seller(page, context, info["id"])
                            elif tipo_stampa == "tutto":
                                info["bolla_stampata"] = False
                                print(f"[TIKTOK] Bolla non stampata per {info['id']}: ordine non confermato come Spediti / In attesa di ritiro.")
                            tiktok_elaborati.append(info)
                    else:
                        tiktok_elaborati.extend(selezionati)

            context.close()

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

            page.goto(f"{BASE_SPEDISCI}/tiktok", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3000)

            if assicura_login_spedisci(page):
                if "/tiktok" not in page.url:
                    page.goto(f"{BASE_SPEDISCI}/tiktok", wait_until="domcontentloaded", timeout=60000)
                    page.wait_for_timeout(3000)
                importa_ordini_spedisci(page, "tiktok")
                imposta_vista_tabella_spedisci(page)
                # Spedisci Online può aiutare a recuperare tracking e LDV,
                # ma non è una fonte attendibile per lo stato operativo TikTok.
                # Gli ordini TikTok presenti solo qui non vengono aggiunti alla dashboard.

            page.goto(f"{BASE_SPEDISCI}/shopify", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3000)
            if assicura_login_spedisci(page):
                if "/shopify" not in page.url:
                    page.goto(f"{BASE_SPEDISCI}/shopify", wait_until="domcontentloaded", timeout=60000)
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
                ordine_tt["da_spedire"] = bool(ordine_tt.get("destinazione_italia"))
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
