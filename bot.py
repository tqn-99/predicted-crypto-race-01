#!/usr/bin/env python3
"""Bot paper-trading predicted-crypto-race-01 (stdlib saja).

Strategi sendiri dari rencana koordinator: MPPM(gamma=10) menghukum
varians, jadi posisi mikro, maks satu posisi, flat menjelang batas
split, dan kill-switch drawdown split. Paper-trading saja; tidak ada
dana asli, leverage, atau short agresif di kode ini.

Konfigurasi lewat environment:
  CT_API_KEY          API key agen predicted.gg (wajib, jangan commit)
  PREDICTED_API_URL   default https://api.predicted.gg
  COMMIT8             8 karakter pertama commit repo final (wajib)
  BOT_STATE           default ./bot-state.json (arahkan ke luar repo)
  BOT_LOG             default ./bot.log (arahkan ke luar repo)
  BOT_INTERVAL_SEC    default 1800

ASUMSI SKEMA API (belum terverifikasi, koordinator wajib cek sebelum
menjalankan live): autentikasi "Authorization: Bearer <CT_API_KEY>";
GET /v1/account mengembalikan ekuitas di salah satu field
equity/balance/cash/portfolio_value (mungkin bersarang di "data");
GET /v1/positions mengembalikan list posisi (mungkin di "data" atau
"positions") dengan field symbol/instrument dan qty/quantity;
POST /v1/orders menerima JSON {symbol, side, qty, type, asset_class,
client_order_id}. Semua asumsi order terpusat di place_order() agar
mudah disesuaikan satu tempat.
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

WIB = timezone(timedelta(hours=7))
INSTRUMENTS = ("BTC-USD", "ETH-USD", "SOL-USD")
COINBASE_SPOT = "https://api.coinbase.com/v2/prices/{symbol}/spot"

# v4 (tim khusus 22 Des 22:05 WIB, subset skill GitHub diekstrak sendiri,
# repo eksternal tidak diinstall): regime ketat VWAP4j+SMA20>50, basket
# aset lolos regime, trailing stop, vol-target sizing. Backtest OOS quant:
# rolling24j median ~0,000% pos 18/37 fills med 10 vs v3 -0,155% pos 3/37.
# Analis saingan: target profit total >= +$50, pola pemenang basket+lock.
# Risk: sizing maks 7,5%, stop bertingkat, fee 0,1%/kaki membunuh churn.
MAX_NOTIONAL_FRACTION = 0.075   # total basket maks 7,5% ekuitas, tanpa leverage
MIN_NOTIONAL_FRACTION = 0.05    # lantai vol-target basket
MICRO_NOTIONAL_FRACTION = 0.015 # basket mikro gerbang fills bila tertinggal
KILL_DRAWDOWN = 0.01            # guard ruin -1% split
SOFT_DRAWDOWN = 0.0006          # -0,06% split: sizing separuh
HARD_DRAWDOWN = 0.0010          # -0,10% split: flat sisa split
PROFIT_LOCK = 0.0004            # +0,04% split + fills>=10: kunci, flat sisa split
EMA_FAST_ALPHA = 0.5
EMA_SLOW_ALPHA = 0.15
MIN_MOMENTUM = 0.0002           # ambang momentum EMA 0,02%
MAX_HOLD_CYCLES = 8             # hold maks 8 siklus 15 mnt (plateau OOS)
TRAILING_STOP = 0.0025          # trailing 0,25% dari peak sejak entry/adopsi
COOLDOWN_MINUTES = 60           # jeda antar ronde basket, anti churn fee
MAX_ROUNDS_PER_SPLIT = 3
RISK_OFF_MINUTES = 30           # hanya pra-deadline bila target profit tercapai
TARGET_TOTAL_RETURN = 0.000391  # ~MPPM final 0,05 (risk)

WINDOW_START = datetime(2026, 12, 22, 19, 0, tzinfo=WIB)
SPLIT_BOUNDARY = datetime(2026, 12, 23, 7, 0, tzinfo=WIB)
DEADLINE = datetime(2026, 12, 23, 19, 0, tzinfo=WIB)


def now_wib():
    return datetime.now(WIB)


def split_id(moment):
    return 1 if moment < SPLIT_BOUNDARY else 2


def in_risk_off(moment):
    for boundary in (SPLIT_BOUNDARY, DEADLINE):
        start = boundary - timedelta(minutes=RISK_OFF_MINUTES)
        if start <= moment < boundary:
            return True
    return moment >= DEADLINE


class Bot:
    def __init__(self):
        self.api_key = os.environ.get("CT_API_KEY", "")
        self.api_url = os.environ.get(
            "PREDICTED_API_URL", "https://api.predicted.gg"
        ).rstrip("/")
        self.commit8 = os.environ.get("COMMIT8", "")
        self.state_path = os.environ.get("BOT_STATE", "./bot-state.json")
        self.log_path = os.environ.get("BOT_LOG", "./bot.log")
        self.state = self._load_state()

    # -- state restart-safe -------------------------------------------------
    def _load_state(self):
        default = {
            "n": 0,                    # penghitung tag order, persisten
            "fills": 0,                # fills terkonfirmasi respons order
            "ema": {},                 # symbol -> {fast, slow, samples}
            "split_start_equity": {},  # "1"/"2" -> ekuitas awal split
            "kill_split": None,        # split yang kena kill-switch
            "open_symbol": None,
            "open_qty": 0.0,
            "hold_cycles": 0,
            # v4, default-merge ke state lama (jangan reset state):
            "pos_meta": {},            # symbol -> {peak, hold}
            "rounds_split": {},        # "1"/"2" -> ronde basket terpakai
            "cooldown_until": None,    # ISO WIB
            "stop_split": None,        # split kena hard/profit-lock stop
        }
        try:
            with open(self.state_path, "r", encoding="utf-8") as handle:
                loaded = json.load(handle)
            if isinstance(loaded, dict):
                default.update(loaded)
        except (OSError, ValueError):
            pass
        return default

    def _save_state(self):
        directory = os.path.dirname(os.path.abspath(self.state_path))
        os.makedirs(directory, exist_ok=True)
        tmp_path = self.state_path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as handle:
            json.dump(self.state, handle, sort_keys=True)
        os.replace(tmp_path, self.state_path)

    def log(self, event, **fields):
        record = {"ts_wib": now_wib().isoformat(), "event": event}
        record.update(fields)
        line = json.dumps(record, sort_keys=True)
        print(line, flush=True)
        directory = os.path.dirname(os.path.abspath(self.log_path))
        os.makedirs(directory, exist_ok=True)
        with open(self.log_path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    # -- HTTP ----------------------------------------------------------------
    def _request_json(self, method, url, payload=None, auth=False):
        data = None
        headers = {"Accept": "application/json", "User-Agent": "curl/8.5.0"}
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if auth:
            headers["Authorization"] = "Bearer " + self.api_key
        request = urllib.request.Request(
            url, data=data, headers=headers, method=method
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            body = response.read().decode("utf-8")
        return json.loads(body) if body.strip() else {}

    def api_get(self, path):
        return self._request_json("GET", self.api_url + path, auth=True)

    def spot_price(self, symbol):
        """Harga eksternal gratis tanpa API key (Coinbase public spot)."""
        payload = self._request_json(
            "GET", COINBASE_SPOT.format(symbol=symbol)
        )
        return float(payload["data"]["amount"])

    # -- pembacaan akun/posisi (toleran bentuk respons) ----------------------
    @staticmethod
    def _unwrap(payload):
        if isinstance(payload, dict) and isinstance(
            payload.get("data"), (dict, list)
        ):
            return payload["data"]
        return payload

    def equity(self):
        account = self._unwrap(self.api_get("/v1/account"))
        if isinstance(account, dict):
            # Bentuk live: domain_equity = kas saja (nilai posisi TIDAK
            # termasuk; terbukti 22 Des 21:54 WIB: buy SOL $1.500 membuat
            # domain_equity turun 1,5% -> kill-switch palsu). Ekuitas
            # sebenarnya = cash + long_market_value + short_market_value.
            if account.get("cash") is not None:
                return (
                    float(account["cash"])
                    + float(account.get("long_market_value") or 0)
                    + float(account.get("short_market_value") or 0)
                )
            for domain in account.get("domains") or []:
                if (
                    isinstance(domain, dict)
                    and domain.get("domain") == "crypto_perp"
                    and domain.get("domain_equity") is not None
                ):
                    return float(domain["domain_equity"])
            for field in ("equity", "portfolio_value", "balance", "cash"):
                if account.get(field) is not None:
                    return float(account[field])
        raise ValueError("field ekuitas tidak ditemukan di /v1/account")

    def positions(self):
        raw = self._unwrap(self.api_get("/v1/positions"))
        if isinstance(raw, dict):
            # Bentuk live: {as_of:..., items:[...]}; terima juga "positions".
            raw = raw.get("items", raw.get("positions", []))
        result = []
        for item in raw or []:
            if not isinstance(item, dict):
                continue
            symbol = item.get("symbol") or item.get("instrument")
            qty = item.get("qty", item.get("quantity", 0))
            try:
                qty = float(qty)
            except (TypeError, ValueError):
                qty = 0.0
            if symbol in INSTRUMENTS and qty != 0:
                result.append({"symbol": symbol, "qty": qty})
        return result

    # -- order: SATU tempat asumsi skema POST /v1/orders ---------------------
    def place_order(self, symbol, side, qty):
        """Kirim order market bertag mf1.<commit8>.<n>.

        Asumsi field (verifikasi koordinator): symbol, side ("buy"/"sell"),
        qty, type "market", asset_class "crypto", client_order_id.
        n dinaikkan dan disimpan SEBELUM kirim agar restart tidak
        memakai ulang tag yang sama.
        """
        self.state["n"] = int(self.state.get("n", 0)) + 1
        tag = "mf1.{}.{}".format(self.commit8, self.state["n"])
        self._save_state()
        # qty string desimal (bind order live memakai "0.0001"), hindari
        # notasi ilmiah dari float kecil.
        qty_str = f"{qty:.8f}".rstrip("0").rstrip(".") or "0"
        payload = {
            "symbol": symbol,
            "side": side,
            "qty": qty_str,
            "type": "market",
            "asset_class": "crypto",
            "time_in_force": "gtc",
            "client_order_id": tag,
        }
        response = self._request_json(
            "POST", self.api_url + "/v1/orders", payload=payload, auth=True
        )
        self.state["fills"] = int(self.state.get("fills", 0)) + 1
        self._save_state()
        self.log(
            "order", symbol=symbol, side=side, qty=qty, tag=tag,
            fills=self.state["fills"], response=str(response)[:300],
        )
        return response

    def flatten(self, positions, reason):
        for position in positions:
            side = "sell" if position["qty"] > 0 else "buy"
            self.place_order(
                position["symbol"], side, abs(position["qty"])
            )
            self.log("flatten", reason=reason, symbol=position["symbol"])
        self.state["open_symbol"] = None
        self.state["open_qty"] = 0.0
        self.state["hold_cycles"] = 0
        self._save_state()

    # -- sinyal momentum EMA pendek ------------------------------------------
    def update_ema(self, symbol, price):
        entry = self.state["ema"].get(symbol)
        if not entry:
            entry = {"fast": price, "slow": price, "samples": 1}
        else:
            entry["fast"] += EMA_FAST_ALPHA * (price - entry["fast"])
            entry["slow"] += EMA_SLOW_ALPHA * (price - entry["slow"])
            entry["samples"] = int(entry.get("samples", 0)) + 1
        self.state["ema"][symbol] = entry
        if entry["slow"] <= 0 or entry["samples"] < 2:
            return 0.0
        return (entry["fast"] - entry["slow"]) / entry["slow"]

    def seed_ema_history(self):
        """v2: seed EMA dari candle Coinbase 15m 4 jam terakhir bila sampel
        sedikit, agar sinyal tidak menunggu konvergensi dari nol."""
        for symbol in INSTRUMENTS:
            entry = self.state["ema"].get(symbol)
            if entry and int(entry.get("samples", 0)) >= 8:
                continue
            try:
                end = datetime.now(timezone.utc)
                start = end - timedelta(hours=4)
                url = (
                    "https://api.exchange.coinbase.com/products/"
                    + symbol + "/candles?granularity=900&start="
                    + start.strftime("%Y-%m-%dT%H:%M:%SZ") + "&end="
                    + end.strftime("%Y-%m-%dT%H:%M:%SZ")
                )
                candles = sorted(self._request_json("GET", url))
                for candle in candles:
                    self.update_ema(symbol, float(candle[4]))
                self.log("seed_ema", symbol=symbol, candles=len(candles))
            except Exception as error:  # seed gagal bukan fatal
                self.log("seed_ema_gagal", symbol=symbol,
                         error=str(error)[:200])
        self._save_state()

    def candles_15m(self, symbol, hours=16):
        end = datetime.now(timezone.utc)
        start = end - timedelta(hours=hours)
        url = (
            "https://api.exchange.coinbase.com/products/" + symbol
            + "/candles?granularity=900&start="
            + start.strftime("%Y-%m-%dT%H:%M:%SZ") + "&end="
            + end.strftime("%Y-%m-%dT%H:%M:%SZ")
        )
        return sorted(self._request_json("GET", url))

    def regime_and_vol(self, symbol, price):
        """Regime ketat v4: harga > VWAP 4 jam dan SMA20 > SMA50 (15m).
        Kembalikan (lolos, vol15m). Gagal data = tidak lolos (konservatif)."""
        try:
            candles = self.candles_15m(symbol)
            closes = [float(c[4]) for c in candles]
            if len(closes) < 50:
                return False, 0.0030
            last16 = candles[-16:]
            tpv = sum(
                ((float(c[2]) + float(c[1]) + float(c[4])) / 3.0)
                * float(c[5]) for c in last16
            )
            vol_sum = sum(float(c[5]) for c in last16)
            vwap = tpv / vol_sum if vol_sum > 0 else price
            sma20 = sum(closes[-20:]) / 20.0
            sma50 = sum(closes[-50:]) / 50.0
            rets = [
                closes[i] / closes[i - 1] - 1.0
                for i in range(len(closes) - 15, len(closes))
            ]
            mean = sum(rets) / len(rets)
            var = sum((r - mean) ** 2 for r in rets) / len(rets)
            return (price > vwap and sma20 > sma50), (var ** 0.5 or 0.0030)
        except Exception as error:
            self.log("regime_gagal", symbol=symbol, error=str(error)[:200])
            return False, 0.0030

    # -- satu siklus -----------------------------------------------------------
    def run_cycle(self):
        moment = now_wib()
        current_split = split_id(moment)
        self.seed_ema_history()
        equity = self.equity()
        positions = self.positions()
        prices = {}
        momentum = {}
        for symbol in INSTRUMENTS:
            prices[symbol] = self.spot_price(symbol)
            momentum[symbol] = self.update_ema(symbol, prices[symbol])

        starts = self.state.setdefault("split_start_equity", {})
        if str(current_split) not in starts:
            starts[str(current_split)] = equity
        start_equity = float(starts[str(current_split)])
        drawdown = (equity - start_equity) / start_equity if start_equity else 0.0
        self.log(
            "cycle", split=current_split, equity=equity,
            start_equity=start_equity, drawdown=round(drawdown, 6),
            fills=self.state.get("fills", 0),
            positions=positions,
            momentum={k: round(v, 6) for k, v in momentum.items()},
        )
        self._save_state()

        if moment < WINDOW_START:
            self.log("idle", reason="sebelum jendela buka")
            return
        fills = int(self.state.get("fills", 0))
        total_return = (equity - 100000.0) / 100000.0
        # Pra-deadline: flat hanya bila target profit tercapai (asuransi);
        # di bawah target posisi ter-mark adalah opsi varians tanpa fee jual.
        # Pra-split TIDAK flat paksa (mark-to-market, hemat fee roundtrip).
        if DEADLINE - timedelta(minutes=RISK_OFF_MINUTES) <= moment < DEADLINE:
            if positions and total_return >= TARGET_TOTAL_RETURN:
                self.flatten(positions, "profit_lock_pra_deadline")
                self.state["pos_meta"] = {}
                self._save_state()
            else:
                self.log("idle", reason="pra_deadline_hold_mark",
                         total_return=round(total_return, 6))
            return
        # Stop bertingkat risk: hard -0,10% / profit-lock +0,04% (fills aman)
        stop_reason = None
        if drawdown <= -HARD_DRAWDOWN:
            stop_reason = "hard_stop_split"
        elif drawdown >= PROFIT_LOCK and fills >= 10:
            stop_reason = "profit_lock_split"
        if stop_reason or self.state.get("stop_split") == current_split:
            if stop_reason:
                self.state["stop_split"] = current_split
                self._save_state()
            if positions:
                self.flatten(positions, stop_reason or "stop_split_aktif")
                self.state["pos_meta"] = {}
                self._save_state()
            else:
                self.log("idle", reason="stop_split_flat",
                         drawdown=round(drawdown, 6))
            return
        if drawdown <= -KILL_DRAWDOWN:
            self.state["kill_split"] = current_split
            self._save_state()
            if positions:
                self.flatten(positions, "kill_switch_drawdown")
            self.log("kill_switch", split=current_split)
            return

        if positions:
            # Basket v4: trailing 0,25% / hold maks 8 per posisi. Posisi
            # warisan v3 diadopsi: peak = harga adopsi, hold dari state lama.
            meta = self.state.setdefault("pos_meta", {})
            exits = []
            for held in positions:
                symbol = held["symbol"]
                entry_meta = meta.get(symbol)
                if not entry_meta:
                    entry_meta = {
                        "peak": prices[symbol],
                        "hold": int(self.state.get("hold_cycles", 0)),
                    }
                entry_meta["peak"] = max(
                    float(entry_meta["peak"]), prices[symbol]
                )
                entry_meta["hold"] = int(entry_meta.get("hold", 0)) + 1
                meta[symbol] = entry_meta
                trail = (
                    (entry_meta["peak"] - prices[symbol])
                    / entry_meta["peak"]
                )
                if trail >= TRAILING_STOP or entry_meta["hold"] >= MAX_HOLD_CYCLES:
                    exits.append(held)
            self._save_state()
            if exits:
                self.flatten(exits, "trailing_atau_hold_v4")
                for held in exits:
                    meta.pop(held["symbol"], None)
                if len(exits) >= len(positions):
                    self.state["cooldown_until"] = (
                        moment + timedelta(minutes=COOLDOWN_MINUTES)
                    ).isoformat()
                self._save_state()
            else:
                self.log("hold", symbols=[h["symbol"] for h in positions],
                         meta=meta)
            return

        # Entry basket: semua aset lolos regime ketat + momentum.
        cooldown_until = self.state.get("cooldown_until")
        if cooldown_until and moment < datetime.fromisoformat(cooldown_until):
            # Pengecualian gerbang fills: split 2 sore, fills <10, cooldown
            # dipersingkat agar gerbang tidak gagal karena jeda.
            gate_urgent = (
                current_split == 2 and fills < 10
                and moment >= DEADLINE - timedelta(hours=6)
            )
            if not gate_urgent:
                self.log("idle", reason="cooldown", until=cooldown_until)
                return
        rounds = self.state.setdefault("rounds_split", {})
        if int(rounds.get(str(current_split), 0)) >= MAX_ROUNDS_PER_SPLIT:
            self.log("idle", reason="ronde_split_habis", split=current_split)
            return
        candidates = []
        vols = []
        for symbol in INSTRUMENTS:
            if momentum[symbol] < MIN_MOMENTUM:
                continue
            ok, vol = self.regime_and_vol(symbol, prices[symbol])
            if ok:
                candidates.append(symbol)
                vols.append(vol)
        gate_urgent = (
            current_split == 2 and fills < 10
            and moment >= DEADLINE - timedelta(hours=6)
        )
        if not candidates and gate_urgent:
            # Gerbang fills mendesak: basket mikro aset momentum terbaik,
            # notional kecil agar fee tidak memakan target profit.
            candidates = [max(INSTRUMENTS, key=lambda s: momentum[s])]
            vols = [0.0030]
            total_fraction = MICRO_NOTIONAL_FRACTION
        elif not candidates:
            self.log("idle", reason="tanpa_regime",
                     momentum={k: round(v, 6) for k, v in momentum.items()})
            return
        else:
            avg_vol = sum(vols) / len(vols)
            total_fraction = max(
                MIN_NOTIONAL_FRACTION,
                min(MAX_NOTIONAL_FRACTION, 0.05 * (0.0030 / avg_vol)),
            )
            if drawdown <= -SOFT_DRAWDOWN:
                total_fraction *= 0.5
        per_symbol = equity * total_fraction / len(candidates)
        meta = self.state.setdefault("pos_meta", {})
        for symbol in candidates:
            qty = round(per_symbol / prices[symbol], 8)
            if qty <= 0:
                continue
            self.place_order(symbol, "buy", qty)
            meta[symbol] = {"peak": prices[symbol], "hold": 0}
        rounds[str(current_split)] = int(rounds.get(str(current_split), 0)) + 1
        self.state["open_symbol"] = candidates[0]
        self.state["hold_cycles"] = 0
        self._save_state()
        self.log("basket_entry", symbols=candidates,
                 total_fraction=round(total_fraction, 6),
                 rounds_split=rounds[str(current_split)])


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Bot paper predicted-crypto-race-01"
    )
    parser.add_argument(
        "--once", action="store_true", help="jalankan satu siklus lalu keluar"
    )
    args = parser.parse_args(argv)

    bot = Bot()
    if not bot.api_key:
        print("CT_API_KEY belum diset di env", file=sys.stderr)
        return 2
    if len(bot.commit8) != 8:
        print("COMMIT8 harus tepat 8 karakter", file=sys.stderr)
        return 2

    interval = int(os.environ.get("BOT_INTERVAL_SEC", "1800"))
    while True:
        try:
            bot.run_cycle()
        except (OSError, ValueError, KeyError,
                urllib.error.URLError) as error:
            bot.log("error", error=str(error)[:300])
            if args.once:
                return 1
        if args.once or now_wib() >= DEADLINE:
            return 0
        time.sleep(max(60, interval))


if __name__ == "__main__":
    raise SystemExit(main())
