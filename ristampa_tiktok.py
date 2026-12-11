"""Ristampa esclusiva documenti TikTok già associati alla spedizione."""
from pannello_runner import elabora_spedizioni
from comune import verifica_tiktok_ristampabile


def main(order_id):
    if not str(order_id).isdigit() or len(str(order_id)) < 14:
        raise RuntimeError("ID ordine TikTok non valido")
    verifica_tiktok_ristampabile(order_id)
    # Mantiene il flusso esistente: LDV Angel (Xprinter) e bolla Seller Center (Samsung).
    elabora_spedizioni([], str(order_id), is_ristampa=True, tipo_stampa="tutto", canale="tiktok")


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        raise SystemExit("Specificare l'ID ordine TikTok")
    main(sys.argv[1])
