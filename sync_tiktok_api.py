name: Pannello Controllo Ordini

on:
  workflow_dispatch:
    inputs:
      comando:
        description: 'aggiorna, evadi_tiktok, evadi_shopify, ristampa_tiktok_ID, ristampa_shopify_NUMERO'
        required: true
        default: 'aggiorna'
  schedule:
    - cron: '*/10 * * * *'

permissions:
  contents: write

jobs:
  esegui:
    runs-on: self-hosted
    steps:
      - uses: actions/checkout@v4

      - name: Installa librerie necessarie
        run: C:\Python312\python.exe -m pip install pypdf PyMuPDF requests pynacl

      - name: Sincronizza Ordini TikTok (API senza browser)
        env:
          TIKTOK_APP_KEY: ${{ secrets.TIKTOK_APP_KEY }}
          TIKTOK_APP_SECRET: ${{ secrets.TIKTOK_APP_SECRET }}
          TIKTOK_REFRESH_TOKEN: ${{ secrets.TIKTOK_REFRESH_TOKEN }}
          TIKTOK_SHOP_CIPHER: ${{ secrets.TIKTOK_SHOP_CIPHER }}
          GH_PAT: ${{ secrets.GH_PAT }}
        run: C:\Python312\python.exe sync_tiktok_api.py

      - name: Esegui comando dal pannello web
        env:
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
          SHOPIFY_SHOP: ${{ secrets.SHOPIFY_SHOP }}
          SHOPIFY_CLIENT_ID: ${{ secrets.SHOPIFY_CLIENT_ID }}
          SHOPIFY_CLIENT_SECRET: ${{ secrets.SHOPIFY_CLIENT_SECRET }}
          SPEDISCI_USER: ${{ secrets.SPEDISCI_USER }}
          SPEDISCI_PASS: ${{ secrets.SPEDISCI_PASS }}
          PRINTER_DDT: ${{ secrets.PRINTER_DDT }}
          PRINTER_LDV: ${{ secrets.PRINTER_LDV }}
          EMAIL_USER: ${{ secrets.EMAIL_USER }}
          EMAIL_APP_PASSWORD: ${{ secrets.EMAIL_APP_PASSWORD }}
        run: C:\Python312\python.exe pannello_runner.py "${{ github.event.inputs.comando || 'aggiorna' }}"
