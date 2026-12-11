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


def trova_ordine_dashboard(order_id, canale):
    canale = canale.casefold()
    for ordine in leggi_dashboard().get("orders", []):
        if str(ordine.get("id", "")).replace("#", "") == str(order_id).replace("#", "") and str(ordine.get("canale", "")).casefold() == canale:
            return ordine
    return None


def verifica_tiktok_evadibile(order_id):
    ordine = trova_ordine_dashboard(order_id, "tiktok")
    if not ordine:
        raise RuntimeError(f"Ordine TikTok {order_id} assente dalla lista aggiornata")
    stato = str(ordine.get("stato_tiktok", "")).strip().casefold()
    verificato = ordine.get("fonte_stato") == "TikTok Seller" and ordine.get("stato_verifica") == "verificato"
    if not verificato or stato != "in attesa di spedizione" or ordine.get("destinazione_italia") is not True:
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
    if ordine.get("stato_verifica") != "verificato":
        raise RuntimeError(f"Ristampa bloccata: stato TikTok {order_id} non verificato")
    return ordine


def verifica_shopify_attivo(ordine, ristampa=False):
    if not ordine:
        raise RuntimeError("Ordine Shopify non trovato")
    if ordine.get("cancelled_at") or ordine.get("financial_status") == "refunded":
        raise RuntimeError("Ordine Shopify annullato o rimborsato: operazione bloccata")
    return ordine
