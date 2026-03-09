"""
Wallet Manager - Handles wallet creation, SOL distribution and recovery
"""
import asyncio
import json
import logging
from typing import List, Optional

logger = logging.getLogger("wallet_manager")

LAMPORTS_PER_SOL = 1_000_000_000
GAS_RESERVE_LAMPORTS = 10_000


class WalletManager:
    def __init__(self, rpc_client):
        self.client = rpc_client

    def create_wallets(self, n: int):
        from solders.keypair import Keypair
        wallets = [Keypair() for _ in range(n)]
        logger.info(f"Created {n} new wallets")
        return wallets

    def keypair_from_private_key(self, private_key: str):
        from solders.keypair import Keypair
        import base58
        private_key = private_key.strip()
        if private_key.startswith("["):
            arr = json.loads(private_key)
            raw = bytes(arr)
            if len(raw) == 64:
                return Keypair.from_bytes(raw)
            return Keypair.from_bytes(raw[:32])
        decoded = base58.b58decode(private_key)
        if len(decoded) == 64:
            return Keypair.from_bytes(decoded)
        return Keypair.from_bytes(decoded[:32])

    async def get_balance_lamports(self, pubkey) -> int:
        from solana.rpc.commitment import Confirmed
        resp = await self.client.get_balance(pubkey, commitment=Confirmed)
        return resp.value

    async def get_balance_sol(self, pubkey) -> float:
        lamports = await self.get_balance_lamports(pubkey)
        return lamports / LAMPORTS_PER_SOL

    async def transfer_sol(self, from_keypair, to_pubkey, amount_sol: float):
        from solders.system_program import transfer, TransferParams
        from solders.message import MessageV0
        from solders.transaction import VersionedTransaction
        from solana.rpc.commitment import Confirmed
        from solana.rpc.types import TxOpts

        amount_lamports = int(amount_sol * LAMPORTS_PER_SOL)
        if amount_lamports <= 0:
            return None
        try:
            ix = transfer(TransferParams(
                from_pubkey=from_keypair.pubkey(),
                to_pubkey=to_pubkey,
                lamports=amount_lamports,
            ))
            blockhash_resp = await self.client.get_latest_blockhash()
            blockhash = blockhash_resp.value.blockhash
            msg = MessageV0.try_compile(
                payer=from_keypair.pubkey(),
                instructions=[ix],
                address_lookup_table_accounts=[],
                recent_blockhash=blockhash,
            )
            tx = VersionedTransaction(msg, [from_keypair])
            opts = TxOpts(skip_preflight=False, preflight_commitment=Confirmed)
            result = await self.client.send_transaction(tx, opts=opts)
            sig = str(result.value)
            logger.info(f"Transfer {amount_sol:.4f} SOL → {to_pubkey} | {sig[:16]}...")
            return sig
        except Exception as e:
            logger.error(f"transfer_sol error: {e}")
            return None

    async def distribute_sol(self, source_keypair, target_wallets, amount_per_wallet_sol: float):
        results = []
        for w in target_wallets:
            sig = await self.transfer_sol(source_keypair, w.pubkey(), amount_per_wallet_sol)
            results.append(sig is not None)
            await asyncio.sleep(0.4)
        return results

    async def sweep_to_main(self, worker_wallets, main_pubkey) -> int:
        swept = 0
        for w in worker_wallets:
            try:
                bal = await self.get_balance_lamports(w.pubkey())
                sendable = bal - GAS_RESERVE_LAMPORTS * 3
                if sendable > 0:
                    sol = sendable / LAMPORTS_PER_SOL
                    sig = await self.transfer_sol(w, main_pubkey, sol)
                    if sig:
                        swept += 1
                await asyncio.sleep(0.2)
            except Exception as e:
                logger.error(f"sweep error: {e}")
        logger.info(f"Swept {swept}/{len(worker_wallets)} wallets")
        return swept

    def export_wallets(self, wallets) -> list:
        import base58
        return [
            {
                "pubkey": str(w.pubkey()),
                "private_key_b58": base58.b58encode(bytes(w)).decode(),
            }
            for w in wallets
        ]
