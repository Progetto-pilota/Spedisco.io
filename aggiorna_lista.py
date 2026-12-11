"""Aggiorna esclusivamente la lista ordini. Non importa e non evade."""
from pannello_runner import get_shopify_orders, sincronizza_dashboard_web


def main():
    ordini_shopify = get_shopify_orders()
    sincronizza_dashboard_web(ordini_shopify)


if __name__ == "__main__":
    main()
