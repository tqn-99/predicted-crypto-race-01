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

# Parameter sedikit, beralasan mekanik, tidak ditune ke noise 24 jam.
MAX_NOTIONAL_FRACTION = 0.05    # v2 akselerasi: 5% ekuitas (audit lawan: gross pemenang 5-90%)
KILL_DRAWDOWN = 0.01            # drawdown split -1% -> flat sisa split
EMA_FAST_ALPHA = 0.5
EMA_SLOW_ALPHA = 0.15
MIN_MOMENTUM = 0.0002           # v2: ambang 0,02% (backtest race fills 24, ret +0,011% @1,5%)
MAX_HOLD_CYCLES = 2             # tutup posisi agar fills tercapai
RISK_OFF_MINUTES = 30           # flat menjelang batas split/deadline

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
        if in_risk_off(moment):
            if positions:
                self.flatten(positions, "risk_off_split_deadline")
            else:
                self.log("idle", reason="risk_off_flat")
            return
        if drawdown <= -KILL_DRAWDOWN:
            self.state["kill_split"] = current_split
            self._save_state()
            if positions:
                self.flatten(positions, "kill_switch_drawdown")
            self.log("kill_switch", split=current_split)
            return
        if self.state.get("kill_split") == current_split:
            if positions:
                self.flatten(positions, "kill_switch_aktif")
            else:
                self.log("idle", reason="kill_switch_aktif_flat")
            return

        if positions:
            # Maks 1 posisi: pegang sebentar, tutup saat momentum berbalik
            # atau batas hold tercapai (membantu target >=10 fills tanpa
            # overtrading; interval siklus yang mengatur tempo).
            self.state["hold_cycles"] = int(
                self.state.get("hold_cycles", 0)
            ) + 1
            held = positions[0]
            held_momentum = momentum.get(held["symbol"], 0.0)
            self._save_state()
            if (
                held_momentum <= 0
                or self.state["hold_cycles"] >= MAX_HOLD_CYCLES
            ):
                self.flatten(positions, "momentum_berbalik_atau_hold")
            else:
                self.log("hold", symbol=held["symbol"],
                         hold_cycles=self.state["hold_cycles"])
            return

        best = max(INSTRUMENTS, key=lambda s: momentum[s])
        if momentum[best] < MIN_MOMENTUM:
            self.log("idle", reason="tanpa_sinyal", best=best,
                     momentum=round(momentum[best], 6))
            return
        notional = equity * MAX_NOTIONAL_FRACTION
        qty = round(notional / prices[best], 8)
        if qty <= 0:
            self.log("idle", reason="qty_nol", best=best)
            return
        self.place_order(best, "buy", qty)
        self.state["open_symbol"] = best
        self.state["open_qty"] = qty
        self.state["hold_cycles"] = 0
        self._save_state()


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
