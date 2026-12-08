name: Pannello Controllo Ordini

on:
  workflow_dispatch:
    inputs:
      comando:
        description: 'Comando da eseguire (nuovi, aggiorna o numero ordine)'
        required: true
        default: 'nuovi'
  schedule:
    - cron: '*/10 * * * *'

permissions:
  contents: write

jobs:
  esegui:
    runs-on: self-hosted
    steps:
      - uses: actions/checkout@v4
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

        run: py pannello_runner.py "${{ github.event.inputs.comando || 'aggiorna' }}"
