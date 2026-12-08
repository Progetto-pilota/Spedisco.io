import os, re, json, base64, requests
from playwright.sync_api import sync_playwright

SHOPIFY_CLIENT_ID = os.environ["SHOPIFY_CLIENT_ID"]
SHOPIFY_CLIENT_SECRET = os.environ["SHOPIFY_CLIENT_SECRET"]

BASE_SHOPIFY = base64.b64decode("aHR0cHM6Ly9taWFjYXJhbWlzcy5teXNob3BpZnkuY29t").decode()
BASE_SPEDISCI = base64.b64decode("aHR0cHM6Ly9hbmdlbC5zcGVkaXNjaS5vbmxpbmU=").decode()

PROFILE_DIR = r"C:\actions-runner\spedisci_profilo"
ARCHIVE_DIR = os.path.join(os.path.expanduser("~"), "Desktop", "archivio_pdf")
os.makedirs(ARCHIVE_DIR, exist_ok=True)


def get_token():
    r = requests.post(f"{BASE_SHOPIFY}/admin/oauth/access_token", data={
        "grant_type": "client_credentials",
        "client_id": SHOPIFY_CLIENT_ID,
        "client_secret": SHOPIFY_CLIENT_SECRET
    }, timeout=15)
    r.raise_for_status()
    return r.json()["access_token"]


def get_orders():
    r = requests.get(f"{BASE_SHOPIFY}/admin/api/2026-10/orders.json?status=any&limit=50",
                     headers={"X-Shopify-Access-Token": get_token()}, timeout=15)
    r.raise_for_status()
    return r.json().get("orders", [])


def parse_tiktok_row(row):
    txt = row.inner_text()
    m_id = re.search(r'\b(\d{15,22})\b', txt)
    cid = m_id.group(1) if m_id else ""
    m_dt = re.search(r'(\d{2}/\d{2}(?:/\d{2,4})?(?:\s+\d{2}:\d{2})?)', txt)
    data_str = m_dt.group(1) if m_dt else ""
    m_tot = re.search(r'(\d+[.,]\d{2}\s*€)', txt)
    tot_str = m_tot.group(1) if m_tot else ""

    tds = row.locator(":scope > td")
    dest_lines = []
    if tds.count() >= 4:
        dest_lines = [l.strip() for l in tds.nth(3).inner_text().splitlines() if l.strip()]
    nome = dest_lines[0] if len(dest_lines) > 0 else "Cliente TikTok"

    txt_low = txt.lower()
    evaso = any(k in txt_low for k in ["spedito", "evaso", "consegnato", "in transito", "etichetta creata", "generata"])
    ldv_ok = evaso or os.path.exists(os.path.join(ARCHIVE_DIR, f"ldv_{cid}.pdf"))

    trk, corr = "", ""
    m_trk = re.search(r'\b([A-Z0-9]{10,25})\b', txt)
    if m_trk and m_trk.group(1) != cid:
        trk = m_trk.group(1)
    for c_name in ["GLS", "BRT", "SDA", "POSTE", "DHL", "UPS", "INPOST"]:
        if c_name.lower() in txt_low:
            corr = c_name
            break

    return {
        "id": cid,
        "canale": "TikTok",
        "cliente": nome,
        "totale": tot_str,
        "data": data_str,
        "ldv_creata": ldv_ok,
        "evaso": evaso,
        "tracking": trk,
        "corriere": corr
    }


def aggiorna_stato_web():
    gh_token = os.environ.get("GITHUB_TOKEN", "")
    if not gh_token:
        print("GITHUB_TOKEN mancante.")
        return

    orders_shopify = get_orders()
    lista_tt = []
    visti_tt = set()

    if os.path.exists(PROFILE_DIR):
        try:
            with sync_playwright() as p:
                context = p.chromium.launch_persistent_context(PROFILE_DIR, channel="msedge", headless=False)
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(f"{BASE_SPEDISCI}/tiktok", wait_until="networkidle")
                if "/login" in page.url:
                    print("Spedisci.online disconnesso: rinnova il login nel profilo Edge.")
                else:
                    imp_btn = page.locator('button:has-text("Importa"), a:has-text("Importa")').first
                if imp_btn.count() > 0:
                    imp_btn.click()
                    page.wait_for_timeout(2000)
# Se dopo aver cliccato "Importa" si apre una finestra di conferma, clicca anche su quella
                    conf_imp = page.locator('.modal button:has-text("Importa"), .modal button:has-text("Conferma"), .swal2-confirm, button:has-text("Avvia"), button:has-text("Sincronizza")').first
                if conf_imp.count() > 0 and conf_imp.is_visible():
                   conf_imp.click()
# Attende il completamento dell'importazione da TikTok (8 secondi + networkidle)
                   page.wait_for_timeout(8000)
                try:
                   page.wait_for_load_state("networkidle", timeout=10000)
                except Exception:
        pass

                    page.wait_for_timeout(2000)

                    # Legge tutte le righe della tabella (sia da evadere sia già evase)
                    righe_tt = page.locator("table tbody tr")
                    for idx in range(min(righe_tt.count(), 40)):
                        info = parse_tiktok_row(righe_tt.nth(idx))
                        if info["id"] and info["id"] not in visti_tt:
                            visti_tt.add(info["id"])
                            tf = os.path.join(ARCHIVE_DIR, f"track_{info['id']}.txt")
                            if not info["tracking"] and os.path.exists(tf):
                                d = open(tf, encoding="utf-8").read().split("|")
                                info["tracking"], info["corriere"] = d[0], (d[1] if len(d) > 1 else "")
                            if info["tracking"]:
                                info["ldv_creata"] = True
                                info["evaso"] = True
                            lista_tt.append(info)
                context.close()
        except Exception as e:
            print(f"Sync TikTok errore: {e}")

    lista_shop = []
    for o in orders_shopify[:20]:
        cid = o.get("name", "").replace("#", "").strip()
        c = o.get("shipping_address") or o.get("billing_address") or {}
        cli = f"{c.get('first_name','')} {c.get('last_name','')}".strip()
        ldv_ok = os.path.exists(os.path.join(ARCHIVE_DIR, f"ldv_{cid}.pdf"))
        trk, corr = "", ""
        tf = os.path.join(ARCHIVE_DIR, f"track_{cid}.txt")
        if os.path.exists(tf):
            dati = open(tf, encoding="utf-8").read().split("|")
            trk, corr = dati[0], (dati[1] if len(dati) > 1 else "")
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
            "totale": f"{o.get('total_price','')} {o.get('currency','EUR')}",
            "data": (o.get("created_at") or "")[:10],
            "ldv_creata": ldv_ok or bool(trk),
            "evaso": o.get("fulfillment_status") == "fulfilled",
            "tracking": trk,
            "corriere": corr
        })

    api_url = base64.b64decode("aHR0cHM6Ly9hcGkuZ2l0aHViLmNvbS9yZXBvcy9Qcm9nZXR0by1waWxvdGEvc3BlZGlzY2kvY29udGVudHMvc3RhdG9fb3JkaW5pLmpzb24=").decode()
    hdr = {"Authorization": f"Bearer {gh_token}", "Accept": "application/vnd.github+json"}
    sha = None
    g = requests.get(api_url, headers=hdr, timeout=15)
    if g.status_code == 200:
        sha = g.json().get("sha")

    payload = {
        "message": "Aggiornamento elenco ordini Shopify + TikTok",
        "content": base64.b64encode(json.dumps({"orders": lista_tt + lista_shop}, ensure_ascii=False, indent=2).encode("utf-8")).decode()
    }
    if sha:
        payload["sha"] = sha

    put_res = requests.put(api_url, headers=hdr, json=payload, timeout=15)
    print(f"Aggiornamento stato_ordini.json ({len(lista_tt)} TikTok, {len(lista_shop)} Shopify): HTTP {put_res.status_code}")


if __name__ == "__main__":
    aggiorna_stato_web()
