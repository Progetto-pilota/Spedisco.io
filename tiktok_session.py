import os
import time
import hmac
import hashlib
import json
import requests
from base64 import b64encode
from nacl import encoding, public

APP_KEY = os.environ["TIKTOK_APP_KEY"]
APP_SECRET = os.environ["TIKTOK_APP_SECRET"]
REFRESH_TOKEN = os.environ["TIKTOK_REFRESH_TOKEN"]
SHOP_CIPHER = os.environ["TIKTOK_SHOP_CIPHER"]
GH_PAT = os.environ["GH_PAT"]
REPO = os.environ["GITHUB_REPOSITORY"]

def update_github_secret(secret_name, secret_value):
    headers = {
        "Authorization": f"Bearer {GH_PAT}",
        "Accept": "application/vnd.github+json"
    }
    key_url = f"https://github.com{REPO}/actions/secrets/public-key"
    key_res = requests.get(key_url, headers=headers).json()
    
    public_key = public.PublicKey(key_res["key"].encode("utf-8"), encoding.Base64Encoder())
    sealed_box = public.SealedBox(public_key)
    encrypted = b64encode(sealed_box.encrypt(secret_value.encode("utf-8"))).decode("utf-8")
    
    secret_url = f"https://github.com{REPO}/actions/secrets/{secret_name}"
    requests.put(secret_url, headers=headers, json={
        "encrypted_value": encrypted,
        "key_id": key_res["key_id"]
    })

def refresh_tiktok_session():
    url = "https://tiktok-shops.com"
    params = {
        "app_key": APP_KEY,
        "app_secret": APP_SECRET,
        "refresh_token": REFRESH_TOKEN,
        "grant_type": "refresh_token"
    }
    response = requests.get(url, params=params).json()
    
    if response.get("code") == 0:
        data = response["data"]
        update_github_secret("TIKTOK_REFRESH_TOKEN", data["refresh_token"])
        return data["access_token"]
    else:
        raise Exception(f"Errore rinnovo token: {response}")

def generate_signature(path, params, body_str):
    # Ordina i parametri alfabeticamente escludendo 'sign' e 'access_token'
    sorted_keys = sorted([k for k in params.keys() if k not in ("sign", "access_token")])
    param_str = "".join([f"{k}{params[k]}" for k in sorted_keys])
    
    # Costruisce la stringa da firmare: secret + path + params + body + secret
    sign_string = f"{APP_SECRET}{path}{param_str}{body_str}{APP_SECRET}"
    
    return hmac.new(
        APP_SECRET.encode("utf-8"),
        sign_string.encode("utf-8"),
        hashlib.sha256
    ).hexdigest()

def get_awaiting_shipment_orders(access_token):
    path = "/order/202309/orders/search"
    url = f"https://open-api.tiktokglobalshop.com{path}"
    
    params = {
        "app_key": APP_KEY,
        "timestamp": str(int(time.time())),
        "shop_cipher": SHOP_CIPHER,
        "page_size": "50"
    }
    
    body = {
        "order_status": "AWAITING_SHIPMENT"
    }
    body_str = json.dumps(body, separators=(',', ':'))
    
    # Aggiunge la firma calcolata ai parametri
    params["sign"] = generate_signature(path, params, body_str)
    
    headers = {
        "Content-Type": "application/json",
        "x-tts-access-token": access_token
    }
    
    response = requests.post(url, params=params, headers=headers, data=body_str).json()
    
    if response.get("code") == 0:
        orders = response.get("data", {}).get("orders", [])
        print(f"Trovati {len(orders)} ordini in attesa di spedizione:")
        for order in orders:
            print(f"- ID Ordine: {order['id']} | Creato il: {order['create_time']}")
        return orders
    else:
        raise Exception(f"Errore lettura ordini: {response}")

if __name__ == "__main__":
    token = refresh_tiktok_session()
    get_awaiting_shipment_orders(token)
