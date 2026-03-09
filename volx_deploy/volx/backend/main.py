"""
VOLX Volume Bot - FastAPI Server
Run: uvicorn main:app --host 0.0.0.0 --port 8000
"""

import asyncio
import logging
import os
import sys
import uuid
from contextlib import asynccontextmanager
from typing import Dict, Optional

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, field_validator

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# RPC configuration
RPC_URL = os.environ.get("RPC_URL", "https://api.mainnet-beta.solana.com")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
)
logger = logging.getLogger("main")

rpc_client = None
trader_keypair = None
trader_pubkey: Optional[str] = None


def _short(addr: str) -> str:
    if len(addr) <= 12:
        return addr
    return f"{addr[:6]}...{addr[-4:]}"


@asynccontextmanager
async def lifespan(app: FastAPI):
    global rpc_client, trader_keypair, trader_pubkey

    from solana.rpc.async_api import AsyncClient
    from wallet_manager import WalletManager

    rpc_client = AsyncClient(RPC_URL)
    logger.info("RPC connected: %s...", RPC_URL[:40])

    signer_secret = os.environ.get("TRADER_PRIVATE_KEY", "").strip()
    trader_keypair = None
    trader_pubkey = None

    if signer_secret:
        try:
            wm = WalletManager(rpc_client)
            trader_keypair = wm.keypair_from_private_key(signer_secret)
            trader_pubkey = str(trader_keypair.pubkey())
            logger.info("Trading signer loaded: %s", _short(trader_pubkey))
        except Exception as e:
            logger.error("Invalid TRADER_PRIVATE_KEY: %s", e)
    else:
        logger.warning(
            "TRADER_PRIVATE_KEY is not set. Wallet extension can connect, but bot start is disabled."
        )

    yield

    if rpc_client:
        await rpc_client.close()
        logger.info("RPC client closed.")


app = FastAPI(title="VOLX Volume Bot API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Static frontend
_frontend_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "frontend")
if os.path.isdir(_frontend_dir):
    app.mount("/static", StaticFiles(directory=_frontend_dir), name="static")

# Session store
sessions: Dict[str, dict] = {}


class WalletConnectPayload(BaseModel):
    public_key: str

    @field_validator("public_key")
    @classmethod
    def validate_public_key(cls, v):
        value = v.strip()
        if len(value) < 32 or len(value) > 44:
            raise ValueError("public_key invalida")
        return value


class BotStartPayload(BaseModel):
    session_id: str
    bot_type: int
    sol_amount: float
    token_address: str

    @field_validator("bot_type")
    @classmethod
    def valid_type(cls, v):
        if v not in (1, 2):
            raise ValueError("bot_type must be 1 or 2")
        return v

    @field_validator("sol_amount")
    @classmethod
    def valid_amount(cls, v):
        if v < 0.1:
            raise ValueError("Minimum is 0.1 SOL")
        return v

    @field_validator("token_address")
    @classmethod
    def valid_mint(cls, v):
        v = v.strip()
        if len(v) < 32 or len(v) > 44:
            raise ValueError("Invalid token address")
        return v


@app.get("/")
async def serve_frontend():
    path = os.path.join(_frontend_dir, "index.html")
    if os.path.exists(path):
        return FileResponse(path)
    return {"message": "VOLX API running. Open /docs for endpoint documentation."}


@app.post("/api/wallet/connect")
async def connect_wallet(payload: WalletConnectPayload):
    from solders.pubkey import Pubkey
    from wallet_manager import WalletManager

    try:
        pubkey_obj = Pubkey.from_string(payload.public_key)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Direccion de wallet invalida: {e}")

    connected_pubkey = str(pubkey_obj)
    wm = WalletManager(rpc_client)
    balance = await wm.get_balance_sol(pubkey_obj)

    keypair_for_session = None
    if trader_keypair and trader_pubkey == connected_pubkey:
        keypair_for_session = trader_keypair
        trading_ready = True
        note = "Wallet vinculada. Lista para operar."
    elif trader_keypair:
        trading_ready = False
        note = (
            f"Wallet vinculada en modo lectura. Para operar, conecta la wallet del signer "
            f"del backend ({_short(trader_pubkey)})."
        )
    else:
        trading_ready = False
        note = (
            "Wallet vinculada. El backend no tiene TRADER_PRIVATE_KEY configurada, "
            "asi que no se puede iniciar el bot."
        )

    session_id = str(uuid.uuid4())
    sessions[session_id] = {
        "public_key": connected_pubkey,
        "keypair": keypair_for_session,
        "state": None,
        "task": None,
    }

    logger.info("Wallet linked: %s | %.4f SOL", _short(connected_pubkey), balance)
    return {
        "session_id": session_id,
        "pubkey": connected_pubkey,
        "balance_sol": round(balance, 4),
        "trading_ready": trading_ready,
        "note": note,
    }


@app.post("/api/bot/start")
async def start_bot(payload: BotStartPayload):
    from volume_strategies import AccumulationBot, BotState, UptrendBot
    from wallet_manager import WalletManager

    session = sessions.get(payload.session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Sesion no encontrada. Conecta tu wallet primero.")

    if session.get("task") and not session["task"].done():
        raise HTTPException(status_code=409, detail="Ya hay un bot corriendo en esta sesion.")

    keypair = session.get("keypair")
    if keypair is None:
        raise HTTPException(
            status_code=400,
            detail=(
                "Esta sesion no tiene signer de trading. Configura TRADER_PRIVATE_KEY en el backend "
                "y conecta esa misma wallet extension."
            ),
        )

    wm = WalletManager(rpc_client)
    balance = await wm.get_balance_sol(keypair.pubkey())
    if balance < payload.sol_amount:
        raise HTTPException(
            status_code=400,
            detail=f"Balance insuficiente. Tienes {balance:.4f} SOL, solicitaste {payload.sol_amount} SOL.",
        )

    state = BotState()
    session["state"] = state

    BotClass = AccumulationBot if payload.bot_type == 1 else UptrendBot
    bot = BotClass(
        main_keypair=keypair,
        token_mint=payload.token_address,
        total_sol=payload.sol_amount,
        rpc_client=rpc_client,
        state=state,
    )

    mode = "Acumulacion" if payload.bot_type == 1 else "Tendencia Alcista"
    state.log(f"Modo: {mode} | Token: {payload.token_address[:8]}... | {payload.sol_amount} SOL")

    task = asyncio.create_task(bot.run())
    session["task"] = task

    return {"message": "Bot iniciado", "session_id": payload.session_id}


@app.get("/api/bot/status/{session_id}")
async def bot_status(session_id: str):
    session = sessions.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Sesion no encontrada.")

    from volume_strategies import BotState

    state: Optional[BotState] = session.get("state")
    if not state:
        return {"status": "idle", "log": []}

    data = state.to_dict()
    task = session.get("task")
    if task and task.done() and not task.cancelled():
        exc = task.exception()
        if exc:
            data["status"] = "error"
            data["error"] = str(exc)
    return data


@app.post("/api/bot/stop/{session_id}")
async def stop_bot(session_id: str):
    session = sessions.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Sesion no encontrada.")

    state = session.get("state")
    task = session.get("task")

    if state:
        state.stop_event.set()
        state.log("Parada solicitada por el usuario...")

    if task and not task.done():
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=90)
        except asyncio.TimeoutError:
            task.cancel()

    return {"message": "Bot detenido. Fondos recuperados a wallet principal."}


@app.delete("/api/session/{session_id}")
async def delete_session(session_id: str):
    sessions.pop(session_id, None)
    return {"message": "Sesion eliminada."}


@app.get("/api/health")
async def health():
    return {
        "status": "ok",
        "rpc": RPC_URL[:40] + "...",
        "trading_signer_configured": trader_keypair is not None,
        "trading_signer_pubkey": trader_pubkey,
    }
