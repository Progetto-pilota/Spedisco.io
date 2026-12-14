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
        except Exception:
            try:
                import fitz
                doc = fitz.open(percorso_pdf)
                testo = "\n".join(p.get_text() for p in doc)
                doc.close()
            except Exception as e:
                print(f"[PDF] Impossibile leggere il testo del PDF {percorso_pdf}: {e}")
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


def registra_risposte_pdf(context):
    """Registra le risposte PDF generate da Seller Center durante l'anteprima."""
    risposte = []

    def acquisisci(response):
        try:
            content_type = str(response.headers.get("content-type", "")).lower()
            url = str(response.url).lower()
            if "application/pdf" in content_type or ".pdf" in url:
                risposte.append(response)
        except Exception:
            pass

    context.on("response", acquisisci)
    return risposte, acquisisci


def recupera_pdf_anteprima(context, pagina_pdf, risposte_pdf, descrizione):
    """Recupera i byte PDF sia da URL diretta sia dalle risposte della preview Chrome."""
    try:
        pagina_pdf.wait_for_load_state("domcontentloaded", timeout=15000)
    except Exception:
        pass
    try:
        pagina_pdf.wait_for_timeout(900)
    except Exception:
        pass

    # Primo tentativo: URL PDF HTTP(S) direttamente accessibile con i cookie di sessione.
    url = ""
    try:
        url = pagina_pdf.url or ""
    except Exception:
        pass
    if url.startswith(("http://", "https://")):
        try:
            response = context.request.get(url, timeout=30000)
            if response.status == 200:
                dati = response.body()
                if len(dati) > 500 and dati.startswith(b"%PDF-"):
                    return dati
        except Exception as e:
            print(f"[TIKTOK SELLER] Recupero PDF da URL non riuscito ({descrizione}): {e}")

    # Secondo tentativo: usa la risposta PDF effettivamente caricata dal viewer.
    for response in reversed(risposte_pdf or []):
        try:
            dati = response.body()
            if len(dati) > 500 and dati.startswith(b"%PDF-"):
                return dati
        except Exception:
            continue

    raise RuntimeError(f"Anteprima TikTok non ha esposto i byte PDF per {descrizione}")


def stampa_ddt_tiktok_seller(page, context, cid):
    """TikTok Seller: seleziona l'ordine > Stampa il documento > bolla A6."""
    ddt_pdf = os.path.join(ARCHIVE_DIR, f"ddt_tt_{cid}.pdf")
    ddt_tmp = os.path.join(ARCHIVE_DIR, f"ddt_tt_{cid}.tmp.pdf")
    if os.path.exists(ddt_tmp):
        os.remove(ddt_tmp)

    try:
        page.goto("https://seller-it.tiktok.com/order?selected_sort=6&tab=all",
                  wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(3000)
        if "login" in page.url.lower():
            mostra_popup("TikTok Seller disconnesso: effettua il login nel profilo Chrome del runner!")
            return False

        campo = page.locator(
            'input[placeholder*="Cerca ID ordine" i], input[placeholder*="ID ordine" i], input[placeholder*="Cerca" i]'
        ).first
        if campo.count():
            campo.fill(str(cid))
            campo.press("Enter")
            page.wait_for_timeout(1800)

        id_text = page.get_by_text(str(cid), exact=True).last
        if id_text.count() == 0 or not id_text.is_visible():
            raise RuntimeError(f"Ordine {cid} non trovato in Seller Center")

        row = id_text.locator("xpath=ancestor::tr[1]")
        if row.count() == 0:
            row = id_text.locator("xpath=ancestor::*[@role='row'][1]")
        if row.count() == 0:
            raise RuntimeError(f"Riga dell'ordine {cid} non individuata")

        checkbox = row.locator('input[type="checkbox"]').first
        if checkbox.count() == 0:
            label = row.locator("label.p-checkbox, label:has(input[type='checkbox'])").first
            if label.count():
                checkbox = label.locator('input[type="checkbox"]').first
        if checkbox.count() == 0:
            raise RuntimeError(f"Checkbox dell'ordine {cid} non trovata")

        # Seleziona soltanto l'ordine richiesto.
        while page.locator('table tbody input[type="checkbox"]:checked').count():
            chk = page.locator('table tbody input[type="checkbox"]:checked').first
            try:
                chk.uncheck(force=True)
            except Exception:
                break
        if not checkbox.is_checked():
            try:
                checkbox.check(force=True)
            except Exception:
                checkbox.click(force=True)
        page.wait_for_timeout(350)
        if not checkbox.is_checked():
            raise RuntimeError(f"Ordine {cid} non risulta selezionato")

        btn_documento = page.get_by_role("button", name=re.compile(r"Stampa il documento", re.I)).last
        if btn_documento.count() == 0:
            btn_documento = page.get_by_text(re.compile(r"^Stampa il documento$", re.I)).last
        if btn_documento.count() == 0 or not btn_documento.is_visible():
            raise RuntimeError("Pulsante 'Stampa il documento' non trovato dopo la selezione")
        btn_documento.click(force=True)

        modal = page.locator('div[role="dialog"]:visible').last
        modal.wait_for(state="visible", timeout=8000)
        testo_a6 = modal.get_by_text(re.compile(r"Bolla di accompagnamento\s*\(\s*A6\s*\)", re.I)).last
        if testo_a6.count() == 0:
            raise RuntimeError("Opzione 'Bolla di accompagnamento (A6)' non trovata")

        label_a6 = testo_a6.locator("xpath=ancestor::label[1]")
        if label_a6.count() == 0:
            label_a6 = testo_a6.locator("xpath=ancestor::*[.//input[@type='checkbox']][1]")
        check_a6 = label_a6.locator('input[type="checkbox"]').first
        if check_a6.count() == 0:
            check_a6 = testo_a6.locator("xpath=preceding::input[@type='checkbox'][1]")
        if check_a6.count() == 0:
            raise RuntimeError("Checkbox della bolla A6 non individuata")

        # La bolla deve essere A6; se nello stesso popup è selezionata anche A5,
        # la deselezioniamo per non generare una stampa mista.
        if not check_a6.is_checked():
            if label_a6.count():
                label_a6.click(force=True)
            else:
                check_a6.check(force=True)
        testo_a5 = modal.get_by_text(re.compile(r"Etichetta di spedizione\s*\(\s*A5\s*\)", re.I)).last
        if testo_a5.count():
            label_a5 = testo_a5.locator("xpath=ancestor::label[1]")
            check_a5 = label_a5.locator('input[type="checkbox"]').first if label_a5.count() else testo_a5.locator("xpath=preceding::input[@type='checkbox'][1]")
            if check_a5.count() and check_a5.is_checked():
                if label_a5.count():
                    label_a5.click(force=True)
                else:
                    check_a5.uncheck(force=True)
        if not check_a6.is_checked():
            raise RuntimeError("Bolla A6 non risulta selezionata")

        btn_stampa = modal.get_by_role("button", name=re.compile(r"^Stampa$", re.I)).last
        if btn_stampa.count() == 0:
            raise RuntimeError("Pulsante Stampa della bolla A6 non trovato")

        risposte_pdf, listener_pdf = registra_risposte_pdf(context)
        try:
            with context.expect_page(timeout=20000) as nuova_pagina:
                btn_stampa.click(force=True)
            pdf_page = nuova_pagina.value
            try:
                dati = recupera_pdf_anteprima(context, pdf_page, risposte_pdf, f"bolla A6 {cid}")
                with open(ddt_tmp, "wb") as f:
                    f.write(dati)
            finally:
                try:
                    pdf_page.close()
                except Exception:
                    pass
        finally:
            context.remove_listener("response", listener_pdf)

        if not pdf_contiene_ordine(ddt_tmp, cid):
            raise RuntimeError(f"PDF bolla non valido o ID ordine {cid} assente: stampa annullata")
        os.replace(ddt_tmp, ddt_pdf)
        esito = stampa_pdf(ddt_pdf, is_ldv=False)
        print(f"[TIKTOK SELLER] Bolla A6 ordine {cid}: PDF verificato, invio Samsung={esito}.")
        return esito
    except Exception as e:
        if os.path.exists(ddt_tmp):
            os.remove(ddt_tmp)
        print(f"[TIKTOK SELLER] Errore stampa bolla A6 {cid}: {e}")
        return False


def stampa_ldv_tiktok_seller(page, context, cid):
    """TikTok Seller: seleziona ordine > Crea etichette > Crea e stampa etichetta > A5."""
    ldv_pdf = os.path.join(ARCHIVE_DIR, f"ldv_tt_{cid}.pdf")
    ldv_tmp = os.path.join(ARCHIVE_DIR, f"ldv_tt_{cid}.tmp.pdf")
    if os.path.exists(ldv_tmp):
        os.remove(ldv_tmp)

    try:
        page.goto("https://seller-it.tiktok.com/order?selected_sort=6&tab=all",
                  wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(3000)
        if "login" in page.url.lower():
            mostra_popup("TikTok Seller disconnesso: effettua il login nel profilo Chrome del runner!")
            return False

        campo = page.locator(
            'input[placeholder*="Cerca ID ordine" i], input[placeholder*="ID ordine" i], input[placeholder*="Cerca" i]'
        ).first
        if campo.count():
            campo.fill(str(cid))
            campo.press("Enter")
            page.wait_for_timeout(2000)

        id_text = page.get_by_text(str(cid), exact=True).last
        if id_text.count() == 0 or not id_text.is_visible():
            raise RuntimeError(f"Ordine {cid} non trovato in Seller Center")

        riga = id_text.locator("xpath=ancestor::tr[1]")
        if riga.count() == 0:
            riga = id_text.locator("xpath=ancestor::*[@role='row'][1]")
        if riga.count() == 0:
            raise RuntimeError(f"Riga HTML dell'ordine {cid} non individuata")

        checkbox = riga.locator('input[type="checkbox"]').first
        if checkbox.count() == 0:
            label = riga.locator("label.p-checkbox, label:has(input[type='checkbox'])").first
            if label.count():
                checkbox = label.locator('input[type="checkbox"]').first
        if checkbox.count() == 0:
            raise RuntimeError(f"Checkbox dell'ordine {cid} non trovata")

        # Deseleziona eventuali righe precedenti: la selezione deve essere univoca.
        for i in range(page.locator('table tbody input[type="checkbox"]:checked').count()):
            chk = page.locator('table tbody input[type="checkbox"]:checked').nth(0)
            try:
                chk.uncheck(force=True)
            except Exception:
                break
        if not checkbox.is_checked():
            try:
                checkbox.check(force=True)
            except Exception:
                checkbox.click(force=True)
        page.wait_for_timeout(400)
        if not checkbox.is_checked():
            raise RuntimeError(f"Ordine {cid} non risulta selezionato")

        crea = page.get_by_role("button", name=re.compile(r"^Crea etichett[ae]$", re.I)).last
        if crea.count() == 0:
            crea = page.get_by_text(re.compile(r"^Crea etichett[ae]$", re.I)).last
        if crea.count() == 0 or not crea.is_visible():
            raise RuntimeError("Pulsante 'Crea etichette' non trovato")
        crea.click(force=True)
        page.wait_for_timeout(900)

        crea_stampa = page.get_by_role("button", name=re.compile(r"Crea e stampa etichetta", re.I)).last
        if crea_stampa.count() == 0:
            crea_stampa = page.get_by_text(re.compile(r"^Crea e stampa etichetta$", re.I)).last
        try:
            crea_stampa.wait_for(state="visible", timeout=10000)
        except Exception:
            pass
        if crea_stampa.count() == 0 or not crea_stampa.is_visible():
            raise RuntimeError("Popup successivo: pulsante 'Crea e stampa etichetta' non trovato")
        crea_stampa.click(force=True)
        page.wait_for_timeout(1200)

        # Se TikTok presenta il popup di scelta documenti, seleziona soltanto la LDV A5.
        modal = page.locator('div[role="dialog"]:visible').last
        scope = modal if modal.count() else page
        testo_a5 = scope.get_by_text(re.compile(r"Etichetta di spedizione\s*\(\s*A5\s*\)", re.I)).last
        if testo_a5.count() == 0:
            testo_a5 = page.get_by_text(re.compile(r"Etichetta di spedizione\s*\(\s*A5\s*\)", re.I)).last
        try:
            testo_a5.wait_for(state="visible", timeout=10000)
        except Exception:
            pass
        if testo_a5.count() == 0:
            raise RuntimeError("Opzione 'Etichetta di spedizione (A5)' non trovata")

        label_a5 = testo_a5.locator("xpath=ancestor::label[1]")
        if label_a5.count() == 0:
            label_a5 = testo_a5.locator("xpath=ancestor::*[.//input[@type='checkbox']][1]")
        check_a5 = label_a5.locator('input[type="checkbox"]').first
        if label_a5.count() == 0 or check_a5.count() == 0:
            # Fallback per componenti checkbox custom: checkbox più vicina al testo A5.
            check_a5 = testo_a5.locator("xpath=preceding::input[@type='checkbox'][1]")
            label_a5 = check_a5.locator("xpath=ancestor::label[1]") if check_a5.count() else label_a5
        if check_a5.count() == 0:
            raise RuntimeError("Checkbox dell'etichetta A5 non individuata")

        if not check_a5.is_checked():
            area = label_a5.locator(".p-checkbox-box, .p-checkbox-mask").first if label_a5.count() else None
            if area and area.count() and area.is_visible():
                area.click(force=True)
            elif label_a5.count():
                label_a5.click(force=True)
            else:
                check_a5.check(force=True)
            page.wait_for_timeout(300)
        if not check_a5.is_checked():
            raise RuntimeError("Etichetta A5 non risulta selezionata")

        # La LDV va stampata da sola in A5: deseleziona la bolla A6 se preselezionata.
        testo_a6 = scope.get_by_text(re.compile(r"Bolla di accompagnamento\s*\(\s*A6\s*\)", re.I)).last
        if testo_a6.count():
            label_a6 = testo_a6.locator("xpath=ancestor::label[1]")
            if label_a6.count() == 0:
                label_a6 = testo_a6.locator("xpath=ancestor::*[.//input[@type='checkbox']][1]")
            check_a6 = label_a6.locator('input[type="checkbox"]').first if label_a6.count() else testo_a6.locator("xpath=preceding::input[@type='checkbox'][1]")
            if check_a6.count() and check_a6.is_checked():
                if label_a6.count():
                    label_a6.click(force=True)
                else:
                    check_a6.uncheck(force=True)
        if not check_a5.is_checked():
            raise RuntimeError("LDV A5 non risulta selezionata o il popup non mantiene la selezione")

        btn_stampa = scope.get_by_role("button", name=re.compile(r"^Stampa$", re.I)).last
        if btn_stampa.count() == 0:
            btn_stampa = page.get_by_role("button", name=re.compile(r"^Stampa$", re.I)).last
        if btn_stampa.count() == 0:
            raise RuntimeError("Pulsante 'Stampa' per la LDV A5 non trovato")

        # TikTok apre la pagina/anteprima PDF. La scarichiamo con i cookie della
        # sessione e la inviamo alla Xprinter, evitando un click cieco nel viewer Chrome.
        risposte_pdf, listener_pdf = registra_risposte_pdf(context)
        try:
            with context.expect_page(timeout=20000) as nuova_pagina:
                btn_stampa.click(force=True)
            pdf_page = nuova_pagina.value
            try:
                dati = recupera_pdf_anteprima(context, pdf_page, risposte_pdf, f"LDV A5 {cid}")
                with open(ldv_tmp, "wb") as f:
                    f.write(dati)
            finally:
                try:
                    pdf_page.close()
                except Exception:
                    pass
        finally:
            context.remove_listener("response", listener_pdf)

        if not pdf_contiene_ordine(ldv_tmp, cid):
            raise RuntimeError(f"PDF LDV non valido o ID ordine {cid} assente: stampa annullata")
        os.replace(ldv_tmp, ldv_pdf)
        esito = stampa_pdf(ldv_pdf, is_ldv=True)
        print(f"[TIKTOK SELLER] LDV A5 ordine {cid}: PDF verificato, invio Xprinter={esito}.")
        return esito
    except Exception as e:
        if os.path.exists(ldv_tmp):
            os.remove(ldv_tmp)
        print(f"[TIKTOK SELLER] Errore creazione/ristampa LDV A5 {cid}: {e}")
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


def leggi_errori_spedisci_da_tabella(page, ordini):
    """Legge il testo completo del tooltip di errore mostrato da Angel sulle righe ordine."""
    errori = {}
    ids_cercati = {str(o.get("id")) for o in ordini if o.get("id") is not None}
    righe = page.locator("table tbody tr")

    for idx in range(righe.count()):
        riga = righe.nth(idx)
        try:
            dati = estrai_dati_riga_tiktok(riga)
            if not dati or str(dati.get("id")) not in ids_cercati:
                continue

            # Angel può esporre il messaggio nel title nativo oppure negli attributi
            # usati dal tooltip Bootstrap/jQuery.
            elementi = riga.locator("[title], [data-original-title], [data-bs-original-title], [aria-label]")
            messaggi = []
            for el_idx in range(elementi.count()):
                el = elementi.nth(el_idx)
                for attr in ("data-bs-original-title", "data-original-title", "title", "aria-label"):
                    valore = el.get_attribute(attr)
                    if valore and valore.strip() and valore.strip() not in messaggi:
                        messaggi.append(valore.strip())

            testo_tooltip = " ".join(messaggi)
            if not re.search(r"client error|400 bad request|spedizione non generata|messo la spedizione in errore", testo_tooltip, re.I):
                # Alcuni tooltip vengono creati soltanto al passaggio del mouse.
                try:
                    icona = riga.locator('[title], [data-original-title], [data-bs-original-title], [aria-label]').last
                    if icona.count() and icona.is_visible():
                        icona.hover(timeout=1500)
                        page.wait_for_timeout(250)
                        tooltip = page.locator('.tooltip:visible, [role="tooltip"]:visible').last
                        if tooltip.count():
                            testo_visibile = tooltip.inner_text().strip()
                            if testo_visibile:
                                messaggi.append(testo_visibile)
                except Exception:
                    pass
                testo_tooltip = " ".join(messaggi)

            if re.search(r"client error|400 bad request|spedizione non generata|messo la spedizione in errore", testo_tooltip, re.I):
                errori[str(dati["id"])] = testo_tooltip.strip()
                print(f"[SPEDISCI] Errore restituito da Angel per ordine {dati['id']}: {testo_tooltip}")
        except Exception as e:
            print(f"[SPEDISCI] Lettura tooltip ordine non riuscita: {e}")

    return errori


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


def normalizza_paese_tiktok(valore):
    """Restituisce il paese TikTok leggibile, senza righe secondarie."""
    righe = [x.strip() for x in str(valore or "").splitlines() if x.strip()]
    return righe[0] if righe else ""


def paese_tiktok_italia(valore):
    paese = re.sub(r"[^a-z]", "", normalizza_paese_tiktok(valore).lower())
    return paese in {"italia", "italy", "it", "italiait", "italyit"}


def paese_tiktok_estero(valore):
    paese = normalizza_paese_tiktok(valore)
    if not paese or paese.lower() in {"non rilevato", "non disponibile", "n/d", "n/a", "unknown", "sconosciuto", "-", "—"}:
        return False
    return not paese_tiktok_italia(paese)


def leggi_ordine_singolo_tiktok_seller(page, cid):
    """Cerca un ordine specifico in Seller Center e legge le cinque colonne operative."""
    try:
        page.goto("https://seller-it.tiktok.com/order?selected_sort=6&tab=all",
                  wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(2500)
        if "login" in page.url.lower():
            raise RuntimeError("sessione Seller Center non autenticata")
        campo = page.locator(
            'input[placeholder*="Cerca ID ordine" i], input[placeholder*="ID ordine" i], input[placeholder*="Cerca" i]'
        ).first
        if campo.count() == 0:
            raise RuntimeError("campo ricerca ID ordine non trovato")
        campo.fill(str(cid))
        campo.press("Enter")
        page.wait_for_timeout(1800)

        id_text = page.get_by_text(str(cid), exact=True).last
        if id_text.count() == 0 or not id_text.is_visible():
            return None
        row = id_text.locator("xpath=ancestor::tr[1]")
        if row.count() == 0:
            row = id_text.locator("xpath=ancestor::*[@role='row'][1]")
        cells = row.locator("td, [role='cell'], [role='gridcell']")
        if row.count() == 0 or cells.count() < 5:
            raise RuntimeError("le cinque colonne dell'ordine non sono disponibili")

        def cell_text(i):
            return next((v.strip() for v in cells.nth(i).inner_text().splitlines() if v.strip()), "")

        stato = cell_text(3)
        paese = cell_text(4)
        if not stato or not paese:
            raise RuntimeError(f"stato o paese mancanti per {cid}")
        stato_norm = re.sub(r"\s+", " ", stato).strip().lower()
        in_attesa_spedizione = stato_norm.startswith(("in attesa di spedizione", "da evadere"))
        in_attesa_ritiro = stato_norm.startswith("in attesa di ritiro")
        in_transito = stato_norm.startswith("in transito")
        consegnato = stato_norm.startswith(("consegnat", "completat"))
        annullato = stato_norm.startswith("annullat")
        trk, corr = leggi_tracking_locale(cid)
        return {
            "id": str(cid),
            "canale": "TikTok",
            "cliente": cell_text(1),
            "articoli": cell_text(2),
            "paese_destinazione": paese,
            "destinazione_italia": paese_tiktok_italia(paese),
            "stato_tiktok": stato,
            "stato_tiktok_norm": stato_norm,
            "fonte_stato": "TikTok Seller",
            "stato_verifica": "verificato",
            "evaso": in_attesa_ritiro or in_transito or consegnato or stato_norm.startswith(("spediti", "spedizione creata", "distinta completata")),
            "ldv_creata": in_attesa_ritiro or in_transito or consegnato or stato_norm.startswith(("spediti", "spedizione creata", "distinta completata")),
            "da_spedire": in_attesa_spedizione,
            "tracking": trk,
            "corriere": corr,
        }
    except Exception as e:
        print(f"[TIKTOK SELLER] Ricerca singolo ordine {cid} fallita: {e}")
        return None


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
                elif "stato dell'ordine" in h or "stato dell’ordine" in h or "order status" in h:
                    indici["stato"] = i
                    if aria and aria.isdigit(): aria_indici["stato"] = int(aria)
                elif any(x in h for x in ("articol", "prodot", "item", "product", "quantit")):
                    indici["articoli"] = i
                    if aria and aria.isdigit(): aria_indici["articoli"] = int(aria)
                elif any(x in h for x in ("paese", "destinazione", "mercato", "country", "ship to", "spedisc")):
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

            celle = riga.locator('td, [role="cell"], [role="gridcell"]')

            def leggi_cella(nome):
                # Preferisce aria-colindex, se TikTok lo espone; altrimenti
                # usa l'indice ricavato dall'intestazione della tabella.
                aria_idx = aria_indici.get(nome)
                if aria_idx is not None:
                    loc = riga.locator(
                        f'[role="cell"][aria-colindex="{aria_idx}"], '
                        f'[role="gridcell"][aria-colindex="{aria_idx}"]'
                    ).first
                    if loc.count():
                        return loc.inner_text().strip()
                indice = indici.get(nome)
                if indice is not None and indice < celle.count():
                    return celle.nth(indice).inner_text().strip()
                # Fallback coerente con le colonne mostrate da Seller Center:
                # Ordine, Cliente, Articoli, Stato dell'ordine, Paese di destinazione.
                fallback = {"ordine": 0, "cliente": 1, "articoli": 2, "stato": 3, "paese": 4}.get(nome)
                if fallback is not None and fallback < celle.count():
                    return celle.nth(fallback).inner_text().strip()
                return ""

            cliente_raw = leggi_cella("cliente")
            articoli_raw = leggi_cella("articoli")
            stato_raw = leggi_cella("stato")
            paese_raw = leggi_cella("paese")
            # Si leggono soltanto le cinque colonne richieste da Seller Center:
            # ID ordine, cliente, articoli, stato e paese di destinazione.
            cliente = next((x.strip() for x in cliente_raw.splitlines() if x.strip()), "")
            articoli = next((x.strip() for x in articoli_raw.splitlines() if x.strip()), "")
            stato = next((x.strip() for x in stato_raw.splitlines() if x.strip()), "")
            paese = normalizza_paese_tiktok(paese_raw)

            if not cliente or not stato or not paese:
                print(
                    f"[TIKTOK SELLER] Lettura incompleta ordine {cid}: "
                    f"cliente={cliente!r}, stato={stato!r}, paese={paese!r}."
                )
                continue

            celle_stato_lette += 1
            righe_ordine_lette += 1
            stato_norm = re.sub(r"\s+", " ", stato).strip().lower()

            # Conserviamo la dicitura originale in stato_tiktok. La forma
            # normalizzata serve soltanto alle regole operative interne.
            in_attesa_spedizione = stato_norm.startswith(("in attesa di spedizione", "da evadere"))
            in_attesa_ritiro = stato_norm.startswith("in attesa di ritiro")
            in_transito = stato_norm.startswith("in transito")
            consegnato = stato_norm.startswith(("consegnat", "completat"))
            annullato = stato_norm.startswith("annullat")

            trk_locale, corr_locale = leggi_tracking_locale(cid)
            ordini[cid] = {
                "id": cid,
                "canale": "TikTok",
                "cliente": cliente,
                "articoli": articoli,
                "paese_destinazione": paese,
                "destinazione_italia": paese_tiktok_italia(paese),
                "totale": "",
                "evaso": in_attesa_ritiro or in_transito or consegnato or stato_norm.startswith(("spediti", "spedizione creata", "distinta completata")),
                "ldv_creata": in_attesa_ritiro or in_transito or consegnato or stato_norm.startswith(("spediti", "spedizione creata", "distinta completata")),
                "da_spedire": in_attesa_spedizione,
                "stato_tiktok": stato,
                "stato_tiktok_norm": stato_norm,
                "fonte_stato": "TikTok Seller",
                "stato_verifica": "verificato",
                "tracking": trk_locale,
                "corriere": corr_locale,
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
    esito_ok = bool(ordini) and celle_stato_lette == len(ordini)
    if not esito_ok:
        print(
            f"[TIKTOK SELLER] Lettura INCOMPLETA: ordini={len(ordini)}, "
            f"celle_stato_lette={celle_stato_lette}; storico precedente protetto."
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

            # --- 2. ORDINI TIKTOK ESTERI: evasione e ristampa gestite da Seller Center ---
            gestito_singolo_tiktok = False
            ids_tiktok_italia_verificati = set()
            ids_tiktok_italia_da_evadere = set()
            lettura_seller_ok = False

            if target_singolo is None:
                ordini_seller, lettura_seller_ok = leggi_ordini_tiktok_seller(page, con_esito=True)
                if lettura_seller_ok:
                    ids_tiktok_italia_verificati = {
                        str(o.get("id")) for o in ordini_seller
                        if paese_tiktok_italia(o.get("paese_destinazione"))
                    }
                    ids_tiktok_italia_da_evadere = {
                        str(o.get("id")) for o in ordini_seller
                        if paese_tiktok_italia(o.get("paese_destinazione")) and o.get("da_spedire")
                    }
                    esteri_da_evadere = [
                        o for o in ordini_seller
                        if paese_tiktok_estero(o.get("paese_destinazione"))
                        and str(o.get("stato_tiktok_norm") or o.get("stato_tiktok", "")).strip().lower()
                            .startswith("in attesa di spedizione")
                    ]
                    print(f"[TIKTOK ESTERO] Ordini esteri in attesa di spedizione: {[o['id'] for o in esteri_da_evadere]}")
                    for ordine_estero in esteri_da_evadere:
                        cid_estero = ordine_estero["id"]
                        print(f"[TIKTOK ESTERO] Avvio ordine {cid_estero} ({ordine_estero.get('paese_destinazione')}).")
                        ldv_ok = False
                        if tipo_stampa in ("tutto", "ldv"):
                            ldv_ok = stampa_ldv_tiktok_seller(page, context, cid_estero)
                        if tipo_stampa == "bolla" or (tipo_stampa == "tutto" and ldv_ok):
                            bolla_ok = stampa_ddt_tiktok_seller(page, context, cid_estero)
                        else:
                            bolla_ok = False
                        tiktok_elaborati.append({
                            "id": cid_estero,
                            "cliente": ordine_estero.get("cliente", ""),
                            "paese_destinazione": ordine_estero.get("paese_destinazione", ""),
                            "ldv_stampata": ldv_ok,
                            "bolla_stampata": bolla_ok,
                        })
                else:
                    print("[TIKTOK ESTERO] Lettura Seller Center incompleta: nessuna evasione estera automatica avviata.")

            elif isinstance(target_singolo, str):
                ordine_seller = leggi_ordine_singolo_tiktok_seller(page, target_singolo)
                # Un ID TikTok non viene mai inoltrato ad Angel se Seller Center
                # non consente di verificare paese e stato.
                gestito_singolo_tiktok = True
                if not ordine_seller:
                    print(f"[TIKTOK] Ordine {target_singolo}: impossibile verificare paese/stato su Seller Center. Operazione bloccata, nessun invio ad Angel.")
                elif paese_tiktok_estero(ordine_seller.get("paese_destinazione")):
                    stato_estero = str(ordine_seller.get("stato_tiktok_norm") or ordine_seller.get("stato_tiktok", "")).strip().lower()
                    if stato_estero.startswith(("annullat", "in transito", "consegnat", "completat")):
                        print(f"[TIKTOK ESTERO] Ordine {target_singolo}: stato '{stato_estero}', evasione/ristampa bloccata.")
                    else:
                        print(f"[TIKTOK ESTERO] Ordine {target_singolo} ({ordine_seller.get('paese_destinazione')}), stato '{stato_estero}': gestione diretta Seller Center.")
                        ldv_ok = False
                        if tipo_stampa in ("tutto", "ldv"):
                            # TikTok crea una nuova LDV se manca, oppure ristampa
                            # la copia dell'etichetta se la spedizione è già evasa.
                            ldv_ok = stampa_ldv_tiktok_seller(page, context, target_singolo)
                        if tipo_stampa == "bolla" or (tipo_stampa == "tutto" and ldv_ok):
                            bolla_ok = stampa_ddt_tiktok_seller(page, context, target_singolo)
                        else:
                            bolla_ok = False
                        tiktok_elaborati.append({
                            "id": target_singolo,
                            "cliente": ordine_seller.get("cliente", ""),
                            "paese_destinazione": ordine_seller.get("paese_destinazione", ""),
                            "ldv_stampata": ldv_ok,
                            "bolla_stampata": bolla_ok,
                        })
                elif not paese_tiktok_italia(ordine_seller.get("paese_destinazione")):
                    print(f"[TIKTOK] Ordine {target_singolo}: paese non riconosciuto ('{ordine_seller.get('paese_destinazione')}'), operazione bloccata.")
                else:
                    # Ordine italiano verificato da Seller Center: continua nel flusso Angel.
                    ids_tiktok_italia_verificati.add(str(target_singolo))
                    gestito_singolo_tiktok = False

            # --- 3. ORDINI TIKTOK ITALIANI: flusso Angel esistente, invariato ---
            if ((target_singolo is None and ids_tiktok_italia_da_evadere)
                    or (isinstance(target_singolo, str) and not gestito_singolo_tiktok)):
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
                for idx in range(righe_tt.count()):
                    riga = righe_tt.nth(idx)
                    info = estrai_dati_riga_tiktok(riga)
                    if not info or info["id"] in visti:
                        continue
                    visti.add(info["id"])
                    if isinstance(target_singolo, str) and info["id"] != target_singolo:
                        continue
                    if info["id"] not in ids_tiktok_italia_verificati:
                        print(f"[TIKTOK] Ordine {info['id']} ignorato da Angel: paese non verificato come Italia su Seller Center.")
                        continue
                    if target_singolo is None and info["id"] not in ids_tiktok_italia_da_evadere:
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

                print(f"[TIKTOK] Ordini italiani importati da Angel e selezionati: {[x['id'] for x in selezionati]}")
                if selezionati and not is_ristampa:
                    clicca_spedisci_selezionati(page, sum(1 for x in selezionati if x.get("_checkbox_selezionata")))
                    # Prima di aprire la pagina delle LDV, recupera gli eventuali
                    # messaggi completi mostrati dal punto esclamativo in Angel.
                    errori_spedisci = leggi_errori_spedisci_da_tabella(page, selezionati)
                    for info in selezionati:
                        errore = errori_spedisci.get(str(info.get("id")))
                        if errore:
                            info["errore_spedisci"] = errore
                            mostra_popup(f"Ordine {info['id']} - LDV NON GENERATA\n\n{errore}")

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
            # Lo stato mostrato nel pannello resta identico al testo TikTok;
            # la normalizzazione viene usata esclusivamente per le regole interne.
            stato_seller = str(ordine_tt.get("stato_tiktok_norm") or ordine_tt.get("stato_tiktok", "")).strip().lower()
            ordine_tt["stato_verifica"] = "verificato" if stato_seller else "non_verificato"
            if stato_seller.startswith(("in attesa di spedizione", "da evadere")):
                ordine_tt.update(evaso=False, ldv_creata=False, da_spedire=True)
            elif stato_seller.startswith(("in attesa di ritiro", "in transito", "consegnat", "completat", "spediti", "spedizione creata", "distinta completata")):
                ordine_tt.update(evaso=True, ldv_creata=True, da_spedire=False)
            elif stato_seller.startswith("annullat"):
                # L'ordine annullato resta visibile ma non è evadibile.
                ordine_tt.update(evaso=False, ldv_creata=False, da_spedire=False)
            else:
                # Gli altri stati restano riportati pari pari e non vengono
                # forzati in una categoria operativa non verificata.
                ordine_tt.setdefault("evaso", False)
                ordine_tt.setdefault("ldv_creata", False)
                ordine_tt.setdefault("da_spedire", False)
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

    # TikTok viene mantenuto nell'ordine originale della prima pagina Seller Center.
    # Shopify conserva il proprio ordinamento per data, senza leggere date TikTok.
    lista_shop.sort(key=chiave_data_ordine, reverse=True)
    tutti_ordini = lista_tt_completa + lista_shop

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
                       and str(o.get("canale", "")).lower() == "tiktok"), None)
        # Se un ordine risulta annullato nello storico, blocca ogni ristampa
        # anche quando l'ultimo aggiornamento non è riuscito a verificare la pagina.
        return bool(ordine and str(ordine.get("stato_tiktok", "")).strip().lower() == "annullato")
    except Exception as e:
        print(f"[TIKTOK] Impossibile verificare lo stato annullato per {order_id}: {e}")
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
