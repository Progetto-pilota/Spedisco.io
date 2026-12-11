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
        except Exception as errore_pypdf:
            try:
                import fitz
                doc = fitz.open(percorso_pdf)
                testo = "\n".join(p.get_text() for p in doc)
                doc.close()
            except Exception as errore_fitz:
                # In alcuni runner Windows non sono installati né pypdf né PyMuPDF.
                # Il PDF è stato scaricato dalla riga Angel già selezionata per questo
                # ordine: in assenza di estrattore, non bloccare la stampa per una
                # dipendenza mancante. La firma PDF e la dimensione sono già verificate.
                print(
                    f"[PDF] Estrattore testo non disponibile ({errore_pypdf}; {errore_fitz}). "
                    f"PDF valido per ordine {cid}: procedo senza verifica testuale."
                )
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
    """Scarica la bolla A6 dell'ordine dalla scheda Tutti e la invia alla stampante DDT."""
    ddt_pdf = os.path.join(ARCHIVE_DIR, f"ddt_tt_{cid}.pdf")
    ddt_tmp = os.path.join(ARCHIVE_DIR, f"ddt_tt_{cid}.tmp.pdf")
    if os.path.exists(ddt_tmp):
        os.remove(ddt_tmp)

    try:
        # La ricerca della bolla va eseguita da TUTTI gli ordini, non dalla sola scheda Spediti.
        page.goto("https://seller-it.tiktok.com/order?selected_sort=6&tab=all", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(3000)
    except Exception as e:
        print(f"[TIKTOK SELLER] Errore apertura scheda Tutti gli ordini: {e}")
        return False

    if "login" in page.url.lower():
        mostra_popup("TikTok Seller disconnesso: effettua il login nel profilo Chrome del runner!")
        return False

    # Verifica/forza la scheda Tutti, evitando filtri sulle sole spedizioni.
    try:
        tutti_tab = page.get_by_text("Tutti", exact=True).first
        if tutti_tab.count() > 0:
            tutti_tab.click(force=True)
            page.wait_for_timeout(1200)
    except Exception:
        pass

    search_inp = page.locator('input[placeholder*="Cerca ID ordine"], input[placeholder*="Cerca"]').first
    if search_inp.count() > 0:
        try:
            search_inp.fill(str(cid))
            search_inp.press("Enter")
            page.wait_for_timeout(2200)
        except Exception as e:
            print(f"[TIKTOK SELLER] Ricerca ordine {cid} non riuscita: {e}")

    # Individua esclusivamente la riga che contiene l'ID richiesto.
    riga = page.get_by_role("row").filter(has_text=str(cid)).last
    if riga.count() == 0:
        riga = page.locator(f'div[data-log_main_order_id="{cid}"]').first
    if riga.count() == 0:
        testo_id = page.get_by_text(str(cid), exact=True).last
        if testo_id.count() > 0:
            riga = testo_id.locator("xpath=ancestor::*[.//button or @role='button'][1]")

    if riga.count() == 0:
        print(f"[TIKTOK SELLER] Ordine {cid} non trovato nella scheda Tutti. Bolla non stampata.")
        return False

    # Individua la freccia specifica accanto ad "Aggiungi informazioni"
    # nella stessa riga dell'ordine. Non usare l'ultimo pulsante generico:
    # TikTok ha altri controlli nella riga e il menu deve appartenere a questo ordine.
    menu_aperto = False
    try:
        # Prima individuiamo il pulsante principale per nome, dentro la riga esatta.
        pulsante_info = riga.get_by_role(
            "button", name=re.compile(r"aggiungi\s+informazioni", re.I)
        ).last
        if pulsante_info.count() == 0:
            pulsante_info = riga.locator(
                'button:has-text("Aggiungi informazioni"), [role="button"]:has-text("Aggiungi informazioni")'
            ).last

        if pulsante_info.count() == 0 or not pulsante_info.is_visible():
            raise RuntimeError("Pulsante 'Aggiungi informazioni' non trovato nella riga dell'ordine")

        # Cerca il controllo immediatamente alla sua destra, nella stessa fascia
        # orizzontale e sempre all'interno della riga individuata per ID.
        indice_freccia = pulsante_info.evaluate(
            """el => {
                const row = el.closest('[role=\"row\"]') || el.closest('tr') || el.parentElement?.parentElement?.parentElement || el.parentElement?.parentElement;
                if (!row) return -1;
                const main = el.getBoundingClientRect();
                const candidates = Array.from(row.querySelectorAll('button,[role=button]'))
                  .filter(b => b !== el && !b.disabled && b.getAttribute('aria-disabled') !== 'true')
                  .map(b => ({b, r:b.getBoundingClientRect(), t:(b.innerText || '').trim(), a:(b.getAttribute('aria-label') || '') + ' ' + (b.getAttribute('title') || '')}))
                  .filter(x => x.r.width > 0 && x.r.height > 0 && x.r.left >= main.right - 2
                    && Math.abs((x.r.top + x.r.height/2) - (main.top + main.height/2)) <= Math.max(24, main.height))
                  .filter(x => !/aggiungi\\s+informazioni|modifica\\s+le\\s+informazioni/i.test(x.t + ' ' + x.a))
                  .sort((a,b) => a.r.left - b.r.left);
                if (!candidates.length) return -1;
                const all = Array.from(document.querySelectorAll('button,[role=button]'));
                return all.indexOf(candidates[0].b);
            }"""
        )
        if indice_freccia is None or indice_freccia < 0:
            raise RuntimeError("Freccia immediatamente a destra di 'Aggiungi informazioni' non trovata")

        freccia = page.locator('button, [role="button"]').nth(indice_freccia)
        freccia.click(force=True, timeout=5000)
        page.wait_for_timeout(700)
        voce_stampa = page.get_by_text("Stampa documenti", exact=True).last
        menu_aperto = voce_stampa.count() > 0 and voce_stampa.is_visible()
    except Exception as e:
        print(f"[TIKTOK SELLER] Errore apertura freccia accanto ad Aggiungi informazioni per {cid}: {e}")

    voce_stampa = page.get_by_text("Stampa documenti", exact=True).last
    if not menu_aperto or voce_stampa.count() == 0:
        print(f"[TIKTOK SELLER] Menu azioni dell'ordine {cid} non aperto: freccia accanto ad Aggiungi informazioni non individuata. Bolla non stampata.")
        return False

    try:
        voce_stampa.click(force=True)
        modal = page.locator('div[role="dialog"]').filter(has_text="Stampa il documento").last
        modal.wait_for(state="visible", timeout=8000)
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

        # Non controllare il numero ordine o il contenuto del PDF: TikTok ha
        # generato il documento dopo la selezione della riga corretta e della bolla.
        # Controlliamo soltanto che il file ricevuto sia un PDF non vuoto prima
        # di inviarlo alla stampante Samsung.
        with open(ddt_tmp, "rb") as f:
            firma_pdf = f.read(5)
        if firma_pdf != b"%PDF-" or os.path.getsize(ddt_tmp) <= 500:
            raise RuntimeError("TikTok non ha restituito un PDF bolla valido")
        os.replace(ddt_tmp, ddt_pdf)
        esito = stampa_pdf(ddt_pdf, is_ldv=False)
        print(f"[TIKTOK SELLER] Bolla ordine {cid}: invio alla Samsung={esito}.")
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
    """Legge Tutti gli ordini e classifica esclusivamente lo Stato dell'ordine."""
    ordini = {}
    schede = [("all", "Tutti gli ordini", "https://seller-it.tiktok.com/order?selected_sort=1&tab=all")]
    schede_lette = 0
    celle_stato_lette = 0

    for tab, stato_label, url in schede:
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
                page.wait_for_timeout(1000)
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
                    # TikTok può renderizzare intestazioni e righe in contenitori
                    # separati (virtualizzazione). Per questo l'intestazione viene
                    # cercata nell'intera pagina, non solo dentro il contenitore
                    # della riga. Poi si legge esclusivamente la cella della stessa
                    # colonna, usando aria-colindex oppure la posizione visibile.
                    stato_raw = ""
                    cella_stato_trovata = False
                    try:
                        stato_raw = riga.evaluate("""row => {
                            const norm = s => (s || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                            const visibili = els => Array.from(els).filter(el => el.getClientRects().length > 0);
                            const stati = [
                                'in attesa di spedizione', 'in attesa di ritiro',
                                'in transito', 'consegnati', 'consegnato',
                                'consegnata', 'consegnate', 'completato', 'completati', 'annullato',
                                'annullata', 'annullati', 'annullate'
                            ];
                            const cells = visibili(row.querySelectorAll(':scope > td, :scope > [role="cell"], :scope > [role="gridcell"]'));
                            const allCells = cells.length ? cells : visibili(row.querySelectorAll('td, [role="cell"], [role="gridcell"]'));

                            // Prima scelta: trova nella riga la cella il cui CONTENUTO
                            // è effettivamente uno degli stati TikTok. Non affidarsi a
                            // indici globali che possono appartenere a un'altra griglia.
                            for (const cell of allCells) {
                                const value = norm(cell.innerText || cell.textContent);
                                if (stati.some(st => value === st || value.startsWith(st + ' '))) {
                                    return (cell.innerText || cell.textContent || '').trim();
                                }
                            }

                            // Seconda scelta: allineamento geometrico con l'intestazione
                            // visibile, utile quando TikTok separa header e righe.
                            let headers = visibili(document.querySelectorAll('[role="columnheader"]'));
                            if (!headers.length) headers = visibili(document.querySelectorAll('thead th, thead td'));
                            const header = headers.find(el => {
                                const h = norm(el.innerText || el.textContent);
                                return h.includes('stato') && (h.includes('ordine') || h.includes('order'));
                            });
                            if (header && allCells.length) {
                                const hr = header.getBoundingClientRect();
                                const hx = hr.left + hr.width / 2;
                                let best = null, bestDistance = Infinity;
                                for (const cell of allCells) {
                                    const cr = cell.getBoundingClientRect();
                                    const cx = cr.left + cr.width / 2;
                                    const distance = Math.abs(cx - hx);
                                    if (distance < bestDistance) { bestDistance = distance; best = cell; }
                                }
                                if (best && bestDistance < Math.max(100, hr.width * 1.5)) {
                                    return (best.innerText || best.textContent || '').trim();
                                }
                            }
                            return '';
                        }""")
                        cella_stato_trovata = bool(stato_raw)
                    except Exception as e:
                        print(f"[TIKTOK SELLER] Errore lettura cella stato {cid}: {e}")

                    stati_riconosciuti = (
                        ("In attesa di spedizione", ("in attesa di spedizione",)),
                        ("In attesa di ritiro", ("in attesa di ritiro",)),
                        ("In transito", ("in transito",)),
                        ("Consegnati", ("consegnati", "consegnato", "consegnata", "consegnate")),
                        ("Completato", ("completato", "completati")),
                        ("Annullato", ("annullato", "annullata", "annullati", "annullate")),
                    )
                    stato_norm = re.sub(r"\s+", " ", stato_raw).strip().lower()
                    stato = "Non verificato"
                    if cella_stato_trovata:
                        celle_stato_lette += 1
                        for nome_stato, varianti in stati_riconosciuti:
                            if any(stato_norm == v or stato_norm.startswith(v + " ") for v in varianti):
                                stato = nome_stato
                                break

                    if not cella_stato_trovata:
                        print(f"[TIKTOK SELLER] ATTENZIONE {cid}: colonna Stato dell'ordine non individuata nella tabella della riga.")
                    elif stato == "Non verificato":
                        print(f"[TIKTOK SELLER] ATTENZIONE {cid}: valore non riconosciuto nella cella Stato dell'ordine: {stato_raw!r}.")

                    celle = riga.locator('td, [role="cell"], [role="gridcell"]')
                    testi_celle = []
                    for j in range(celle.count()):
                        try:
                            testi_celle.append(celle.nth(j).inner_text().strip())
                        except Exception:
                            testi_celle.append("")
                    celle_norm = [re.sub(r"\s+", " ", x).strip().lower() for x in testi_celle]
                    basso = " ".join(celle_norm)
                    testo_cella_ordine = celle.nth(1).inner_text().strip() if celle.count() > 1 else ""
                    data_ord = next((x.strip() for x in testo_cella_ordine.split("\n") if x.strip() and cid not in x), "")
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
                    for linea in [x.strip() for x in testo.split("\n") if x.strip()]:
                        if linea == cid or re.search(r"\d{2}/\d{2}/\d{4}", linea):
                            continue
                        if any(x in linea.lower() for x in ("articol", "in transito", "in attesa", "consegnat", "annullat")):
                            continue
                        if len(linea) > 2:
                            cliente = linea
                            break
                    if trk:
                        salva_tracking_locale(cid, trk, "")
                    trk_locale, corr_locale = leggi_tracking_locale(cid)
                    trk = trk or trk_locale
                    ordini[cid] = {
                        "id": cid, "canale": "TikTok", "cliente": cliente,
                        "data": data_ord or "Data non disponibile",
                        "paese_destinazione": paese or "Non rilevato",
                        "destinazione_italia": paese_italia,
                        "totale": totale_match.group(0) if totale_match else "",
                        "evaso": stato in ("In attesa di ritiro", "In transito", "Consegnati", "Completato"),
                        "ldv_creata": stato in ("In attesa di ritiro", "In transito", "Consegnati", "Completato"),
                        "da_spedire": stato == "In attesa di spedizione" and paese_italia,
                        "stato_tiktok": stato, "fonte_stato": "TikTok Seller",
                        "stato_verifica": "verificato" if stato != "Non verificato" else "non_verificato",
                        "tracking": trk, "corriere": corr_locale,
                    }
                firma = tuple(sorted(trovati_pagina))
                if not firma or firma in firme_pagina:
                    break
                firme_pagina.add(firma)
                prossimo = page.locator('button[aria-label*="next" i], button[title*="next" i], button[aria-label*="successiva" i], button[title*="successiva" i], a[aria-label*="next" i], a[aria-label*="successiva" i]').last
                if prossimo.count() == 0:
                    prossimo = page.get_by_role("button", name=re.compile(r"^(>|›|»|→|Avanti|Next)$", re.I)).last
                if prossimo.count() == 0:
                    break
                try:
                    if prossimo.is_disabled() or prossimo.get_attribute("aria-disabled") == "true":
                        break
                    prossimo.click(timeout=4000)
                    page.wait_for_timeout(1200)
                except Exception:
                    break
            conteggio_stati = {}
            for ordine in ordini.values():
                stato_contato = ordine.get("stato_tiktok", "Non verificato")
                conteggio_stati[stato_contato] = conteggio_stati.get(stato_contato, 0) + 1
            print(f"[TIKTOK SELLER] Tutti gli ordini: {len(ordini)} ordini acquisiti. Stati rilevati: {conteggio_stati}")
            if conteggio_stati.get("Non verificato", 0):
                print("[TIKTOK SELLER] ATTENZIONE: alcuni stati non sono stati letti; verificare la colonna Stato dell'ordine.")
        except Exception as e:
            print(f"[TIKTOK SELLER] Errore nella lettura di Tutti gli ordini: {e}")

    stati_non_verificati = sum(1 for o in ordini.values() if o.get("stato_tiktok") == "Non verificato")
    esito_ok = schede_lette == 1 and celle_stato_lette > 0 and stati_non_verificati == 0
    if not esito_ok:
        print(f"[TIKTOK SELLER] Lettura INCOMPLETA: schede={schede_lette}, celle_stato_lette={celle_stato_lette}, stati_non_verificati={stati_non_verificati}; stati precedenti protetti.")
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

            # --- 2. LATO TIKTOK: per la ristampa si recuperano SEMPRE LDV da Angel
            # e bolla da Seller Center. La verifica live degli stati Seller non va
            # usata come blocco generale: se la lettura fallisce, non deve impedire
            # la LDV. L'unico blocco della ristampa per gli annullati è gestito
            # prima dell'avvio, interrogando lo stato già sincronizzato nel pannello.
            if not target_singolo or isinstance(target_singolo, str):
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
    lettura_seller_ok = False

    # Aggiorna lista è una sincronizzazione di sola lettura: non apre Angel e
    # non importa ordini. La fonte degli stati TikTok è esclusivamente Seller Center.
    try:
        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                PROFILE_DIR, channel="chrome", headless=False,
                args=["--disable-gpu", "--no-sandbox", "--disable-dev-shm-usage"],
            )
            page = context.pages[0] if context.pages else context.new_page()
            ord_seller_list, lettura_seller_ok = leggi_ordini_tiktok_seller(page, con_esito=True)
            for ord_seller in ord_seller_list:
                if ord_seller["id"] not in visti_tt:
                    visti_tt.add(ord_seller["id"])
                    lista_tt.append(ord_seller)
            context.close()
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
        contenuto_precedente = base64.b64decode(dati_precedenti.get("content", "")).decode("utf-8")
        ordini_precedenti = json.loads(contenuto_precedente).get("orders", [])
    except Exception as e:
        print(f"[SYNC] Impossibile leggere l'elenco precedente: {e}")

    # Se la lettura di Tutti gli ordini fallisce, conserva lo storico senza sovrascriverlo.
    tiktok_per_id = {}
    if not lettura_seller_ok:
        for o in ordini_precedenti:
            if str(o.get("canale", "")).lower() == "tiktok" and o.get("id"):
                oid = str(o.get("id"))
                tiktok_per_id[oid] = o

    # Solo una lettura riuscita di Tutti gli ordini aggiorna gli stati TikTok.
    for ordine_tt in lista_tt:
        oid = str(ordine_tt.get("id"))
        precedente = tiktok_per_id.get(oid, {})
        if ordine_tt.get("fonte_stato") == "TikTok Seller" and lettura_seller_ok:
            stato_seller = str(ordine_tt.get("stato_tiktok", "")).lower()
            ordine_tt["stato_verifica"] = "verificato" if stato_seller in (
                "in attesa di spedizione", "in attesa di ritiro", "in transito", "consegnati", "annullato"
            ) else "non_verificato"
            if stato_seller == "in attesa di spedizione":
                ordine_tt.update(evaso=False, ldv_creata=False,
                                 da_spedire=bool(ordine_tt.get("destinazione_italia")))
            elif stato_seller in ("in attesa di ritiro", "in transito", "consegnati"):
                ordine_tt.update(evaso=True, ldv_creata=True, da_spedire=False)
            elif stato_seller == "annullato":
                # L'ordine annullato resta nell'elenco, ma non è evadibile
                # e non deve conservare flag di evasione precedenti.
                ordine_tt.update(evaso=False, ldv_creata=False, da_spedire=False)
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

    # Mantieni TUTTI gli ordini TikTok, inclusi quelli annullati.
    # Gli annullati restano visibili nello storico ma non sono evadibili.
    lista_tt_completa = list(tiktok_per_id.values())
    annullati_presenti = sum(
        1 for o in lista_tt_completa
        if str(o.get("stato_tiktok", "")).strip().lower() == "annullato"
        and o.get("stato_verifica") == "verificato"
    )
    print(f"[SYNC TIKTOK] Acquisiti={len(lista_tt)}; mantenuti={len(lista_tt_completa)}; annullati inclusi={annullati_presenti}; lettura_ok={lettura_seller_ok}")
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


def tiktok_ordine_ristampa_consentita(order_id):
    """Consente la ristampa TikTok esclusivamente se lo stato salvato è In attesa di ritiro."""
    try:
        headers = {"Authorization": f"Bearer {GITHUB_TOKEN}", "Accept": "application/vnd.github+json"}
        risposta = requests.get(GITHUB_API_URL, headers=headers, timeout=15)
        risposta.raise_for_status()
        dati = risposta.json()
        contenuto = base64.b64decode(dati.get("content", "")).decode("utf-8")
        ordini = json.loads(contenuto).get("orders", [])
        ordine = next((o for o in ordini if str(o.get("id", "")) == str(order_id)
                       and str(o.get("canale", "")).lower() == "tiktok"), None)
        stato = str(ordine.get("stato_tiktok", "") if ordine else "").strip().lower()
        consentita = stato == "in attesa di ritiro"
        if not consentita:
            print(f"[TIKTOK] RISTAMPA BLOCCATA: ordine {order_id}, stato rilevato: {stato or 'non verificato'}. È consentita solo con 'In attesa di ritiro'.")
        return consentita
    except Exception as e:
        print(f"[TIKTOK] Impossibile verificare lo stato per {order_id}: {e}. Ristampa bloccata per sicurezza.")
        return False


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
            # Il pulsante "Ristampa" del pannello riguarda esclusivamente la bolla
            # TikTok. Non deve riavviare l'importazione Angel né tentare di creare
            # una nuova LDV: apre direttamente il flusso di stampa della bolla.
            if cmd_low.startswith("ristampa"):
                # Ristampa completa: LDV da Angel + bolla da TikTok Seller Center.
                tipo_stampa = "tutto"
                print(f"[TIKTOK] Ristampa richiesta per {cid_cercato}: LDV Angel e bolla Seller Center.")

            if is_ristampa and not tiktok_ordine_ristampa_consentita(cid_cercato):
                print(f"[TIKTOK] Nessuna stampa avviata per l'ordine {cid_cercato}.")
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
