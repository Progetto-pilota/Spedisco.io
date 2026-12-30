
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

  // 1. Ottieni la chiave pubblica del repository
  const keyRes = await fetch(`https://github.com{REPO}/actions/secrets/public-key`, { headers });
  const keyData = await keyRes.json();

  // 2. Cripta il nuovo token
  const binkey = sodium.from_base64(keyData.key, sodium.base64_variants.ORIGINAL);
  const binsec = sodium.from_string(secretValue);
  const encBytes = sodium.crypto_box_seal(binsec, binkey);
  const encryptedValue = sodium.to_base64(encBytes, sodium.base64_variants.ORIGINAL);

  // 3. Aggiorna il Secret su GitHub
  await fetch(`https://github.com{REPO}/actions/secrets/${secretName}`, {
    method: 'PUT',
    headers,
    body: JSON.stringify({
      encrypted_value: encryptedValue,
      key_id: keyData.key_id
    })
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
    console.log('Sessione TikTok rinnovata con successo.');
    return access_token;
  } else {
    throw new Error(`Errore rinnovo token: ${JSON.stringify(response)}`);
  }
}

function generateSignature(path, params, bodyStr) {
  // Ordina i parametri alfabeticamente escludendo 'sign' e 'access_token'
  const sortedKeys = Object.keys(params)
    .filter(k => k !== 'sign' && k !== 'access_token')
    .sort();

  const paramStr = sortedKeys.map(k => `${k}${params[k]}`).join('');
  const signString = `${APP_SECRET}${path}${paramStr}${bodyStr}${APP_SECRET}`;

  return crypto
    .createHmac('sha256', APP_SECRET)
    .update(signString)
    .digest('hex');
}

async function getAwaitingShipmentOrders(accessToken) {
  const path = '/order/202309/orders/search';
  const params = {
    app_key: APP_KEY,
    timestamp: Math.floor(Date.now() / 1000).toString(),
    shop_cipher: SHOP_CIPHER,
    page_size: '50'
  };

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

  if (response.code === 0) {
    const orders = response.data?.orders || [];
    console.log(`Trovati ${orders.length} ordini in attesa di spedizione:`);
    for (const order of orders) {
      console.log(`- ID Ordine: ${order.id} | Creato il: ${order.create_time}`);
    }
    return orders;
  } else {
    throw new Error(`Errore lettura ordini: ${JSON.stringify(response)}`);
  }
}

async function main() {
  const token = await refreshTiktokSession();
  await getAwaitingShipmentOrders(token);
}

main().catch(err => {
  console.error(err);
  process.exit(1);
});
