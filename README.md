# Spedisco.io

Gestionale ordini Shopify e TikTok con moduli operativi separati.

## Moduli

- `aggiorna_lista.py`: sincronizza Shopify e TikTok con `stato_ordini.json`; non importa ordini in Angel e non evade.
- `evadi_tiktok.py`: evade esclusivamente ordini TikTok. Accetta solo ordini italiani con stato Seller Center verificato `In attesa di spedizione`.
- `evadi_shopify.py`: evade esclusivamente ordini Shopify non annullati/rimborsati.
- `ristampa_tiktok.py`: ristampa i documenti TikTok per un ID ordine; conserva il flusso LDV Angel/Xprinter e bolla Seller Center/Samsung. Blocca annullati, stati non verificati e ordini in transito.
- `ristampa_shopify.py`: ristampa i documenti Shopify per numero ordine; non crea una nuova evasione.
- `comune.py`: funzioni condivise per leggere lo storico e verificare l'idoneità degli ordini.
- `pannello_runner.py`: motore condiviso delle integrazioni Playwright, Shopify, Angel e stampanti, oltre al dispatcher dei comandi.

## Comandi del pannello

- `aggiorna`
- `evadi_tiktok` oppure `evadi_tiktok_<ID_TIKTOK>`
- `evadi_shopify` oppure `evadi_shopify_<NUMERO_ORDINE>`
- `ristampa_tiktok_<ID_TIKTOK>`
- `ristampa_shopify_<NUMERO_ORDINE>`

Il workflow `pannello.yml` continua a eseguire l'aggiornamento periodico e riceve i comandi dal pannello web.
