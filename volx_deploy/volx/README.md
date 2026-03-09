# VOLX Volume Bot

## Estructura del proyecto

```
volx/
├── backend/
│   ├── main.py
│   ├── jupiter_api.py
│   ├── volume_strategies.py
│   └── wallet_manager.py
├── frontend/
│   └── index.html
├── requirements.txt
├── Procfile
└── runtime.txt
```

## Ejecutar en local

```bash
# 1. Instalar dependencias
pip install -r requirements.txt

# 2. Arrancar el servidor
cd backend
uvicorn main:app --host 0.0.0.0 --port 8000 --reload

# 3. Abrir en el navegador
http://localhost:8000

# 4. Vincular wallet en la UI
Usa el boton "CONECTAR EXTENSION" (Phantom / Solflare / Backpack).
```

## Publicar en Railway (recomendado)

1. Crea cuenta en https://railway.app
2. Nuevo proyecto → "Deploy from GitHub"
3. Sube esta carpeta a un repositorio GitHub
4. Railway detecta el Procfile automáticamente
5. En Settings → Variables, añade (opcional):
   - `RPC_URL` = tu RPC privado de Helius/QuickNode

## Publicar en Render

1. Crea cuenta en https://render.com
2. New → Web Service → conecta tu repo GitHub
3. Build Command: `pip install -r requirements.txt`
4. Start Command: `uvicorn backend.main:app --host 0.0.0.0 --port $PORT`
5. Deploy

## Variables de entorno opcionales

| Variable | Descripción | Default |
|----------|-------------|---------|
| `RPC_URL` | URL del nodo RPC de Solana | mainnet-beta publico |
| `TRADER_PRIVATE_KEY` | Private key del signer que ejecuta el bot en backend (Base58 o JSON array) | no definido |
| `PORT`    | Puerto del servidor | 8000 |

