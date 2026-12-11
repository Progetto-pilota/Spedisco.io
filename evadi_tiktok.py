"""Evasione esclusiva ordini TikTok tramite Angel/Spedisci."""
from pannello_runner import get_shopify_orders, elabora_spedizioni, sincronizza_dashboard_web
from comune import verifica_tiktok_evadibile


def main(order_id=None):
    ordini_shopify = get_shopify_orders()
    ids = None
    if order_id:
        verifica_tiktok_evadibile(order_id)
        ids = {str(order_id)}
    else:
        # Per il comando massivo, ammette soltanto ordini TikTok verificati,
        # italiani e in attesa di spedizione presenti nella lista sincronizzata.
        from comune import leggi_dashboard
        ids = {
            str(o.get("id")) for o in leggi_dashboard().get("orders", [])
            if str(o.get("canale", "")).casefold() == "tiktok"
            and o.get("fonte_stato") == "TikTok Seller"
            and o.get("stato_verifica") == "verificato"
            and str(o.get("stato_tiktok", "")).casefold() == "in attesa di spedizione"
            and o.get("destinazione_italia") is True
        }
    if not ids:
        print("[TIKTOK] Nessun ordine verificato e idoneo da evadere.")
        return
    elabora_spedizioni([], None, is_ristampa=False, tipo_stampa="tutto", canale="tiktok", ids_consentiti=ids)
    sincronizza_dashboard_web(get_shopify_orders())


if __name__ == "__main__":
    import sys
    main(sys.argv[1] if len(sys.argv) > 1 else None)
