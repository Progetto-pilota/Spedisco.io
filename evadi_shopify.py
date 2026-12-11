"""Evasione esclusiva ordini Shopify."""
from pannello_runner import get_shopify_orders, elabora_spedizioni, sincronizza_dashboard_web
from comune import verifica_shopify_attivo


def main(order_id=None):
    ordini = get_shopify_orders()
    if order_id:
        ordine = next((o for o in ordini if o.get("name", "").replace("#", "").strip() == str(order_id).replace("#", "")), None)
        verifica_shopify_attivo(ordine)
        elabora_spedizioni(ordini, ordine, is_ristampa=False, tipo_stampa="tutto", canale="shopify")
    else:
        # Il motore seleziona in Angel solo le righe Shopify ancora senza spedizione
        # e verifica ogni ID contro gli ordini Shopify non annullati/rimborsati.
        elabora_spedizioni(ordini, None, is_ristampa=False, tipo_stampa="tutto", canale="shopify")
    sincronizza_dashboard_web(get_shopify_orders())


if __name__ == "__main__":
    import sys
    main(sys.argv[1] if len(sys.argv) > 1 else None)
