
import os
import requests
from base64 import b64encode
from nacl import encoding, public

APP_KEY = os.environ["TIKTOK_APP_KEY"]
APP_SECRET = os.environ["TIKTOK_APP_SECRET"]
REFRESH_TOKEN = os.environ["TIKTOK_REFRESH_TOKEN"]
GH_PAT = os.environ["GH_PAT"]
REPO = os.environ["GITHUB_REPOSITORY"]

def update_github_secret(secret_name, secret_value):
    headers = {
        "Authorization": f"Bearer {GH_PAT}",
        "Accept": "application/vnd.github+json"
    }
    # 1. Ottieni la chiave pubblica del repository
    key_url = f"https://github.com{REPO}/actions/secrets/public-key"
    key_res = requests.get(key_url, headers=headers).json()
    
    # 2. Cripta il nuovo token
    public_key = public.PublicKey(key_res["key"].encode("utf-8"), encoding.Base64Encoder())
    sealed_box = public.SealedBox(public_key)
    encrypted = b64encode(sealed_box.encrypt(secret_value.encode("utf-8"))).decode("utf-8")
    
    # 3. Aggiorna il Secret su GitHub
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
        new_access_token = data["access_token"]
        new_refresh_token = data["refresh_token"]
        
        # Salva il nuovo refresh token su GitHub per la prossima esecuzione
        update_github_secret("TIKTOK_REFRESH_TOKEN", new_refresh_token)
        print("Sessione TikTok rinnovata con successo.")
        return new_access_token
    else:
        raise Exception(f"Errore rinnovo token: {response}")

if __name__ == "__main__":
    access_token = refresh_tiktok_session()
    
    # --- INSERISCI QUI LE TUE OPERAZIONI API ---
    # Esempio: headers = {"x-tts-access-token": access_token}
    # Usa 'access_token' per interrogare ordini, prodotti, ecc.
