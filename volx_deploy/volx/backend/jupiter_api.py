"""
Jupiter API v6 Integration - Quotes and swap execution
"""
import asyncio
import base64
import logging
from typing import Optional

logger = logging.getLogger("jupiter_api")

JUPITER_QUOTE_URL = "https://quote-api.jup.ag/v6/quote"
JUPITER_SWAP_URL  = "https://quote-api.jup.ag/v6/swap"
SOL_MINT          = "So11111111111111111111111111111111111111112"
LAMPORTS_PER_SOL  = 1_000_000_000


class JupiterAPI:
    def __init__(self, rpc_client):
        self.client = rpc_client
        self._http = None

    async def _get_http(self):
        if self._http is None:
            import httpx
            self._http = httpx.AsyncClient(timeout=30.0)
        return self._http

    async def close(self):
        if self._http:
            await self._http.aclose()
            self._http = None

    async def get_quote(self, input_mint, output_mint, amount_lamports, slippage_bps=300):
        http = await self._get_http()
        params = {
            "inputMint":   input_mint,
            "outputMint":  output_mint,
            "amount":      str(amount_lamports),
            "slippageBps": str(slippage_bps),
        }
        try:
            resp = await http.get(JUPITER_QUOTE_URL, params=params)
            resp.raise_for_status()
            data = resp.json()
            if "error" in data:
                logger.warning(f"Jupiter quote error: {data['error']}")
                return None
            return data
        except Exception as e:
            logger.error(f"get_quote: {e}")
            return None

    async def get_swap_transaction(self, quote, user_pubkey, priority_fee_lamports=5_000):
        http = await self._get_http()
        payload = {
            "quoteResponse":             quote,
            "userPublicKey":             user_pubkey,
            "wrapAndUnwrapSol":          True,
            "dynamicComputeUnitLimit":   True,
            "prioritizationFeeLamports": priority_fee_lamports,
        }
        try:
            resp = await http.post(JUPITER_SWAP_URL, json=payload)
            resp.raise_for_status()
            data = resp.json()
            return data.get("swapTransaction")
        except Exception as e:
            logger.error(f"get_swap_transaction: {e}")
            return None

    async def sign_and_send(self, swap_tx_b64, keypair):
        from solders.transaction import VersionedTransaction
        from solana.rpc.commitment import Confirmed
        from solana.rpc.types import TxOpts
        try:
            raw = base64.b64decode(swap_tx_b64)
            tx  = VersionedTransaction.from_bytes(raw)
            tx  = VersionedTransaction(tx.message, [keypair])
            opts   = TxOpts(skip_preflight=False, preflight_commitment=Confirmed, max_retries=3)
            result = await self.client.send_raw_transaction(bytes(tx), opts=opts)
            sig    = str(result.value)
            logger.info(f"Swap sent: {sig[:16]}...")
            return sig
        except Exception as e:
            logger.error(f"sign_and_send: {e}")
            return None

    async def buy_token(self, keypair, token_mint, sol_amount, slippage_bps=300):
        lamports = int(sol_amount * LAMPORTS_PER_SOL)
        quote    = await self.get_quote(SOL_MINT, token_mint, lamports, slippage_bps)
        if not quote:
            return None
        swap_tx = await self.get_swap_transaction(quote, str(keypair.pubkey()))
        if not swap_tx:
            return None
        return await self.sign_and_send(swap_tx, keypair)

    async def sell_token(self, keypair, token_mint, token_amount, slippage_bps=300):
        quote = await self.get_quote(token_mint, SOL_MINT, token_amount, slippage_bps)
        if not quote:
            return None
        swap_tx = await self.get_swap_transaction(quote, str(keypair.pubkey()))
        if not swap_tx:
            return None
        return await self.sign_and_send(swap_tx, keypair)

    async def get_token_balance(self, pubkey, token_mint):
        from solana.rpc.commitment import Confirmed
        try:
            resp = await self.client.get_token_accounts_by_owner_json_parsed(
                pubkey, {"mint": token_mint}, commitment=Confirmed,
            )
            if resp.value:
                for acc in resp.value:
                    info = acc.account.data.parsed["info"]
                    return int(info["tokenAmount"]["amount"])
        except Exception as e:
            logger.debug(f"get_token_balance: {e}")
        return 0
