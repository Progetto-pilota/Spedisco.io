"""Funzioni condivise dai moduli operativi Spedisco.io."""
import base64
import json
import os
import requests

REPO_NAME = os.environ.get("GITHUB_REPOSITORY", "Progetto-pilota/Spedisco.io")
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
DASHBOARD_URL = f"https://api.github.com/repos/{REPO_NAME}/contents/stato_ordini.json"


def leggi_dashboard():
    if not GITHUB_TOKEN:
        raise RuntimeError("GITHUB_TOKEN non configurato")
    r = requests.get(
        DASHBOARD_URL,
        headers={"Authorization": f"Bearer {GITHUB_TOKEN}", "Accept": "application/vnd.github+json"},
        timeout=20,
    )
    r.raise_for_status()
    contenuto = base64.b64decode(r.json().get("content", "")).decode("utf-8")
    return json.loads(contenuto)


def _is_tiktok_id(value):
    value = str(value).replace("#", "").strip()
    return value.startswith("57") and len(value) >= 14


def _paese_italia(value):
    paese = str(value or "").strip().casefold()
    return paese in {"italia", "italy", "it", "italia (it)"}


def trova_ordine_dashboard(order_id, canale):
    canale = canale.casefold()
    for ordine in leggi_dashboard().get("orders", []):
        stesso_id = str(ordine.get("id", "")).replace("#", "") == str(order_id).replace("#", "")
        canale_ordine = "tiktok" if _is_tiktok_id(ordine.get("id", "")) else "shopify"
        if stesso_id and canale_ordine == canale:
            return ordine
    return None


def verifica_tiktok_evadibile(order_id):
    ordine = trova_ordine_dashboard(order_id, "tiktok")
    if not ordine:
        raise RuntimeError(f"Ordine TikTok {order_id} assente dalla lista aggiornata")
    stato = str(ordine.get("stato_tiktok", "")).strip().casefold()
    verificato = bool(stato and ordine.get("paese_destinazione"))
    if not verificato or stato != "in attesa di spedizione" or not _paese_italia(ordine.get("paese_destinazione")):
        raise RuntimeError(f"Ordine TikTok {order_id} non autorizzato all'evasione: stato={stato or 'non verificato'}, destinazione={ordine.get('paese_destinazione', 'non rilevata')}")
    return ordine


def verifica_tiktok_ristampabile(order_id):
    ordine = trova_ordine_dashboard(order_id, "tiktok")
    if not ordine:
        raise RuntimeError(f"Ordine TikTok {order_id} non trovato nello storico")
    stato = str(ordine.get("stato_tiktok", "")).strip().casefold()
    if stato == "annullato":
        raise RuntimeError(f"Ristampa bloccata: ordine TikTok {order_id} annullato")
    if stato == "in transito":
        raise RuntimeError(f"Ristampa bolla bloccata: ordine TikTok {order_id} già in transito")
    if not stato:
        raise RuntimeError(f"Ristampa bloccata: stato TikTok {order_id} non disponibile")
    return ordine


def verifica_shopify_attivo(ordine, ristampa=False):
    if not ordine:
        raise RuntimeError("Ordine Shopify non trovato")
    if ordine.get("cancelled_at") or ordine.get("financial_status") == "refunded":
        raise RuntimeError("Ordine Shopify annullato o rimborsato: operazione bloccata")
    return ordine
