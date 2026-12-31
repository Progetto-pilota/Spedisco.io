import fs from 'fs';
import crypto from 'crypto';
import sodium from 'libsodium-wrappers';

const {
  TIKTOK_APP_KEY: APP_KEY,
  TIKTOK_APP_SECRET: APP_SECRET,
  TIKTOK_REFRESH_TOKEN: REFRESH_TOKEN,
  TIKTOK_SHOP_CIPHER: SHOP_CIPHER,
  GH_PAT,
  GITHUB_REPOSITORY: REPO
} = process.env;

async function updateGithubSecret(secretName, secretValue) {
  await sodium.ready;
  const headers = {
    'Authorization': `Bearer ${GH_PAT}`,
    'Accept': 'application/vnd.github+json',
    'Content-Type': 'application/json'
  };

  const keyRes = await fetch(`https://api.github.com/repos/${REPO}/actions/secrets/public-key`, { headers });
  const keyData = await keyRes.json();

  const binkey = sodium.from_base64(keyData.key, sodium.base64_variants.ORIGINAL);
  const binsec = sodium.from_string(secretValue);
  const encBytes = sodium.crypto_box_seal(binsec, binkey);
  const encryptedValue = sodium.to_base64(encBytes, sodium.base64_variants.ORIGINAL);

  await fetch(`https://api.github.com/repos/${REPO}/actions/secrets/${secretName}`, {
    method: 'PUT',
    headers,
    body: JSON.stringify({ encrypted_value: encryptedValue, key_id: keyData.key_id })
  });
}

async function refreshTiktokSession() {
  const params = new URLSearchParams({
    app_key: APP_KEY,
    app_secret: APP_SECRET,
    refresh_token: REFRESH_TOKEN,
    grant_type: 'refresh_token'
  });

  const res = await fetch(`https://tiktok-shops.com{params.toString()}`);
  const response = await res.json();

  if (response.code === 0) {
    const { access_token, refresh_token } = response.data;
    await updateGithubSecret('TIKTOK_REFRESH_TOKEN', refresh_token);
    return access_token;
  }
  throw new Error(`Errore rinnovo token: ${JSON.stringify(response)}`);
}

function generateSignature(path, params, bodyStr) {
  const sortedKeys = Object.keys(params)
    .filter(k => k !== 'sign' && k !== 'access_token')
    .sort();
  const paramStr = sortedKeys.map(k => `${k}${params[k]}`).join('');
  const signString = `${APP_SECRET}${path}${paramStr}${bodyStr}${APP_SECRET}`;
  return crypto.createHmac('sha256', APP_SECRET).update(signString).digest('hex');
}

async function fetchTiktokOrders(accessToken) {
  const path = '/order/202309/orders/search';
  const params = {
    app_key: APP_KEY,
    timestamp: Math.floor(Date.now() / 1000).toString(),
    shop_cipher: SHOP_CIPHER,
    page_size: '50'
  };

  // Leggiamo gli ordini in attesa di spedizione
  const bodyStr = JSON.stringify({ order_status: 'AWAITING_SHIPMENT' });
  params.sign = generateSignature(path, params, bodyStr);

  const query = new URLSearchParams(params).toString();
  const res = await fetch(`https://tiktokglobalshop.com${path}?${query}`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'x-tts-access-token': accessToken
    },
    body: bodyStr
  });

  const response = await res.json();
  if (response.code !== 0) {
    throw new Error(`Errore lettura ordini TikTok: ${JSON.stringify(response)}`);
  }

  return response.data?.orders || [];
}

function formattaOrdinePerPannello(ttOrder) {
  const numArticoli = (ttOrder.line_items || []).reduce((acc, item) => acc + (item.quantity || 1), 0);
  const paese = ttOrder.recipient_address?.region_code === 'IT' ? 'Italia' : (ttOrder.recipient_address?.region || 'Non verificato');
  const dataCreazione = ttOrder.create_time
    ? new Date(ttOrder.create_time * 1000).toLocaleString('it-IT', { dateStyle: 'short', timeStyle: 'short' })
    : 'Data N/D';

  return {
    id: String(ttOrder.id),
    cliente: ttOrder.buyer_user_id || ttOrder.recipient_address?.name || 'Cliente TikTok',
    articoli: `${numArticoli} ${numArticoli === 1 ? 'articolo' : 'articoli'}`,
    data: dataCreazione,
    stato_tiktok: 'in attesa di spedizione',
    paese_destinazione: paese,
    tracking: ttOrder.tracking_number || '',
    corriere: ttOrder.shipping_provider || ''
  };
}

async function main() {
  const filePath = 'stato_ordini.json';
  let statoAttuale = { tiktok_seller_sync_ok: true, orders: [] };

  if (fs.existsSync(filePath)) {
    statoAttuale = JSON.parse(fs.readFileSync(filePath, 'utf-8'));
  }

  try {
    const token = await refreshTiktokSession();
    const nuoviOrdiniTT = await fetchTiktokOrders(token);
    const mappaNuovi = new Map(nuoviOrdiniTT.map(o => [String(o.id), formattaOrdinePerPannello(o)]));

    // Mantiene gli ordini Shopify e aggiorna/aggiunge quelli TikTok senza sovrascrivere i tracking già creati
    const ordiniAggiornati = statoAttuale.orders.map(ordineEsistente => {
      if (mappaNuovi.has(String(ordineEsistente.id))) {
        const datiFreschi = mappaNuovi.get(String(ordineEsistente.id));
        mappaNuovi.delete(String(ordineEsistente.id));
        return { ...ordineEsistente, ...datiFreschi };
      }
      return ordineEsistente;
    });

    // Inserisce in cima gli ordini TikTok appena arrivati
    statoAttuale.orders = [...mappaNuovi.values(), ...ordiniAggiornati];
    statoAttuale.tiktok_seller_sync_ok = true;

    fs.writeFileSync(filePath, JSON.stringify(statoAttuale, null, 2), 'utf-8');
    console.log(`Sincronizzati ${nuoviOrdiniTT.length} ordini TikTok in stato_ordini.json`);
  } catch (err) {
    console.error(err);
    statoAttuale.tiktok_seller_sync_ok = false;
    fs.writeFileSync(filePath, JSON.stringify(statoAttuale, null, 2), 'utf-8');
    process.exit(1);
  }
}

main();
