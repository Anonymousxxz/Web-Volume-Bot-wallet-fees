"""
Volume Bot Strategies
"""
import asyncio
import logging
import random
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import List

logger = logging.getLogger("volume_strategies")
LAMPORTS_PER_SOL = 1_000_000_000


class BotStatus(str, Enum):
    IDLE     = "idle"
    RUNNING  = "running"
    PAUSED   = "paused"
    STOPPING = "stopping"
    STOPPED  = "stopped"
    ERROR    = "error"


@dataclass
class BotState:
    status:      BotStatus     = BotStatus.IDLE
    cycle:       int           = 0
    txs_sent:    int           = 0
    txs_failed:  int           = 0
    sol_used:    float         = 0.0
    log_entries: List[str]     = field(default_factory=list)
    stop_event:  asyncio.Event = field(default_factory=asyncio.Event)

    def log(self, msg: str):
        entry = f"[{time.strftime('%H:%M:%S')}] {msg}"
        self.log_entries.append(entry)
        logger.info(msg)
        if len(self.log_entries) > 200:
            self.log_entries = self.log_entries[-200:]

    def to_dict(self) -> dict:
        return {
            "status":     self.status.value,
            "cycle":      self.cycle,
            "txs_sent":   self.txs_sent,
            "txs_failed": self.txs_failed,
            "sol_used":   round(self.sol_used, 4),
            "log":        self.log_entries[-50:],
        }


def jitter(base: float, pct: float = 0.20) -> float:
    return base * (1 + random.uniform(-pct, pct))


async def safe_sleep(seconds: float, stop_event: asyncio.Event):
    try:
        await asyncio.wait_for(asyncio.shield(stop_event.wait()), timeout=seconds)
    except asyncio.TimeoutError:
        pass


class AccumulationBot:
    NUM_WALLETS = 8
    HOLD_SECS   = 20
    CYCLE_PAUSE = 15

    def __init__(self, main_keypair, token_mint, total_sol, rpc_client, state):
        from wallet_manager import WalletManager
        from jupiter_api import JupiterAPI
        self.main_keypair = main_keypair
        self.token_mint   = token_mint
        self.total_sol    = total_sol
        self.wm           = WalletManager(rpc_client)
        self.jup          = JupiterAPI(rpc_client)
        self.state        = state
        self.workers      = []

    async def run(self):
        s = self.state
        s.status = BotStatus.RUNNING
        s.log("🚀 Accumulation bot iniciado")
        try:
            self.workers = self.wm.create_wallets(self.NUM_WALLETS)
            gas  = 0.005
            pool = self.total_sol - gas * self.NUM_WALLETS
            if pool <= 0:
                s.log("❌ SOL insuficiente para cubrir el gas de las wallets.")
                s.status = BotStatus.ERROR
                return
            sol_each = pool / self.NUM_WALLETS
            s.log(f"💳 Distribuyendo {sol_each:.4f} SOL a {self.NUM_WALLETS} wallets...")
            funded = await self.wm.distribute_sol(self.main_keypair, self.workers, sol_each + gas)
            s.log(f"✅ {sum(funded)}/{self.NUM_WALLETS} wallets fondeadas")
            await safe_sleep(3, s.stop_event)
            cycle = 0
            while not s.stop_event.is_set():
                cycle += 1
                s.cycle = cycle
                s.log(f"── Ciclo {cycle} ──────────────────────────")
                active = list(self.workers)
                random.shuffle(active)
                for i, wallet in enumerate(active):
                    if s.stop_event.is_set(): break
                    bal   = await self.wm.get_balance_sol(wallet.pubkey())
                    spend = min(jitter(sol_each * 0.60), bal - 0.004)
                    if spend < 0.001: continue
                    s.log(f"  🟢 BUY  wallet {i+1} | {spend:.4f} SOL")
                    sig = await self.jup.buy_token(wallet, self.token_mint, spend)
                    if sig: s.txs_sent += 1; s.sol_used += spend
                    else:   s.txs_failed += 1
                    await safe_sleep(jitter(2.5, 0.4), s.stop_event)
                hold = jitter(self.HOLD_SECS, 0.3)
                s.log(f"  ⏸  Hold {hold:.0f}s (consolidación)...")
                await safe_sleep(hold, s.stop_event)
                if s.stop_event.is_set(): break
                random.shuffle(active)
                for i, wallet in enumerate(active):
                    if s.stop_event.is_set(): break
                    bal_tok = await self.jup.get_token_balance(wallet.pubkey(), self.token_mint)
                    if bal_tok == 0: continue
                    frac = random.uniform(0.70, 0.82)
                    sell = int(bal_tok * frac)
                    s.log(f"  🔴 SELL wallet {i+1} | {frac*100:.0f}%")
                    sig = await self.jup.sell_token(wallet, self.token_mint, sell)
                    if sig: s.txs_sent += 1
                    else:   s.txs_failed += 1
                    await safe_sleep(jitter(2.0, 0.5), s.stop_event)
                pause = jitter(self.CYCLE_PAUSE, 0.25)
                s.log(f"  💤 Pausa de ciclo {pause:.0f}s...")
                await safe_sleep(pause, s.stop_event)
        except asyncio.CancelledError:
            s.log("⚠️  Tarea cancelada.")
        except Exception as e:
            s.log(f"❌ Error inesperado: {e}")
            s.status = BotStatus.ERROR
        finally:
            await self._cleanup()

    async def _cleanup(self):
        s = self.state
        s.status = BotStatus.STOPPING
        s.log("🔄 Recuperando fondos a wallet principal...")
        swept = await self.wm.sweep_to_main(self.workers, self.main_keypair.pubkey())
        s.log(f"✅ {swept} wallets barridas. Bot detenido.")
        s.status = BotStatus.STOPPED
        await self.jup.close()


class UptrendBot:
    NUM_WALLETS    = 12
    BASE_HOLD_SECS = 12
    CYCLE_PAUSE    = 10
    BUY_ESCALATION = 0.08

    def __init__(self, main_keypair, token_mint, total_sol, rpc_client, state):
        from wallet_manager import WalletManager
        from jupiter_api import JupiterAPI
        self.main_keypair = main_keypair
        self.token_mint   = token_mint
        self.total_sol    = total_sol
        self.wm           = WalletManager(rpc_client)
        self.jup          = JupiterAPI(rpc_client)
        self.state        = state
        self.workers      = []

    async def run(self):
        s = self.state
        s.status = BotStatus.RUNNING
        s.log("🚀 Uptrend bot iniciado")
        try:
            self.workers = self.wm.create_wallets(self.NUM_WALLETS)
            gas  = 0.006
            pool = self.total_sol - gas * self.NUM_WALLETS
            if pool <= 0:
                s.log("❌ SOL insuficiente.")
                s.status = BotStatus.ERROR
                return
            sol_each = pool / self.NUM_WALLETS
            s.log(f"💳 Distribuyendo {sol_each:.4f} SOL a {self.NUM_WALLETS} wallets...")
            funded = await self.wm.distribute_sol(self.main_keypair, self.workers, sol_each + gas)
            s.log(f"✅ {sum(funded)}/{self.NUM_WALLETS} wallets fondeadas")
            await safe_sleep(3, s.stop_event)
            cycle = 0
            while not s.stop_event.is_set():
                cycle += 1
                s.cycle = cycle
                mult = min(1.0 + self.BUY_ESCALATION * (cycle - 1), 2.5)
                s.log(f"── Ciclo {cycle} | multiplicador ×{mult:.2f} ──")
                n_active = random.randint(max(3, self.NUM_WALLETS // 2), self.NUM_WALLETS)
                active   = random.sample(self.workers, n_active)
                buyers   = active[: len(active) // 2 + 2]
                sellers  = active[len(active) // 2:]
                for i, wallet in enumerate(buyers):
                    if s.stop_event.is_set(): break
                    bal   = await self.wm.get_balance_sol(wallet.pubkey())
                    spend = min(jitter(sol_each * 0.55 * mult, 0.25), bal - 0.005)
                    if spend < 0.001: continue
                    s.log(f"  📈 BUY  wallet {i+1}/{len(buyers)} | {spend:.4f} SOL")
                    sig = await self.jup.buy_token(wallet, self.token_mint, spend)
                    if sig: s.txs_sent += 1; s.sol_used += spend
                    else:   s.txs_failed += 1
                    await safe_sleep(jitter(1.8, 0.4), s.stop_event)
                hold = jitter(self.BASE_HOLD_SECS + cycle * 0.5, 0.2)
                s.log(f"  ⏸  Hold {hold:.0f}s...")
                await safe_sleep(hold, s.stop_event)
                if s.stop_event.is_set(): break
                for i, wallet in enumerate(sellers):
                    if s.stop_event.is_set(): break
                    bal_tok = await self.jup.get_token_balance(wallet.pubkey(), self.token_mint)
                    if bal_tok == 0: continue
                    frac = random.uniform(0.15, 0.25)
                    sell = int(bal_tok * frac)
                    s.log(f"  📉 SELL wallet {i+1}/{len(sellers)} | {frac*100:.0f}% (mínimo)")
                    sig = await self.jup.sell_token(wallet, self.token_mint, sell)
                    if sig: s.txs_sent += 1
                    else:   s.txs_failed += 1
                    await safe_sleep(jitter(1.5, 0.5), s.stop_event)
                pause = jitter(self.CYCLE_PAUSE, 0.3)
                s.log(f"  💤 Pausa {pause:.0f}s...")
                await safe_sleep(pause, s.stop_event)
        except asyncio.CancelledError:
            s.log("⚠️  Tarea cancelada.")
        except Exception as e:
            s.log(f"❌ Error inesperado: {e}")
            s.status = BotStatus.ERROR
        finally:
            await self._cleanup()

    async def _cleanup(self):
        s = self.state
        s.status = BotStatus.STOPPING
        s.log("🔄 Recuperando fondos a wallet principal...")
        swept = await self.wm.sweep_to_main(self.workers, self.main_keypair.pubkey())
        s.log(f"✅ {swept} wallets barridas. Bot detenido.")
        s.status = BotStatus.STOPPED
        await self.jup.close()
