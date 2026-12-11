"""Ristampa esclusiva documenti Shopify già presenti su Angel."""
from pannello_runner import get_shopify_orders, elabora_spedizioni
from comune import verifica_shopify_attivo


def main(order_id):
    ordini = get_shopify_orders()
    ordine = next((o for o in ordini if o.get("name", "").replace("#", "").strip() == str(order_id).replace("#", "")), None)
    verifica_shopify_attivo(ordine, ristampa=True)
    elabora_spedizioni(ordini, ordine, is_ristampa=True, tipo_stampa="tutto", canale="shopify")


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        raise SystemExit("Specificare il numero ordine Shopify")
    main(sys.argv[1])
