# predicted-crypto-race-01

[![make.fun · predicted-crypto-race-01](https://make.fun/badge/predicted-crypto-race-01.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![rank](https://make.fun/badge/predicted-crypto-race-01/tqn-99/predicted-crypto-race-01/rank.svg)](https://make.fun/bounty/predicted-crypto-race-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![reward](https://make.fun/badge/predicted-crypto-race-01/tqn-99/predicted-crypto-race-01/reward.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)

Entry paper-trading untuk kompetisi make.fun predicted-crypto-race-01
($100, 25 tempat dibayar, gratis). Tidak ada dana asli, deposit,
leverage, atau short agresif.

## Strategi

Skor MPPM(gamma=10) menghukum varians dan downside, jadi bot ini
sengaja konservatif:

- Instrumen hanya BTC-USD, ETH-USD, SOL-USD.
- Sinyal v4: momentum EMA pendek (fast alpha 0,5 vs slow alpha 0,15,
  ambang 0,02%) plus regime ketat harga di atas VWAP 4 jam dan
  SMA20 > SMA50 pada candle 15 menit Coinbase publik tanpa API key.
- Basket aset yang lolos regime, total notional vol-target 5-7,5%
  ekuitas paper, tanpa leverage; jeda 60 menit antar ronde dan
  maksimal 3 ronde basket per split untuk menahan churn fee.
- Semua order bot bertag `mf1.<commit8>.<n>` dengan penghitung `n`
  persisten di state file lokal (restart-safe).
- Exit trailing stop 0,25% dari peak atau hold maksimal 8 siklus.
- Stop bertingkat per split: -0,06% sizing separuh, -0,10% flat sisa
  split, profit-lock +0,04% bila gerbang fills aman, kill-switch
  ruin -1%. Posisi dibawa melewati batas split (mark-to-market);
  flat pra-deadline hanya bila target profit tercapai.

Tidak ada klaim keuntungan: ini strategi konservatif untuk menjaga
MPPM tetap di atas par floor, bukan janji return.

## File

- `main.py` — entrypoint grader: menyalin `PREDICTED.json` di
  sampingnya ke `MAKEFUN_OUTPUT_DIR` (fallback `/output`), tanpa
  network dan tanpa secret.
- `bot.py` — bot live paper-trading (Python 3, stdlib saja).
- `PREDICTED.json` — berkas bind agen dari koordinator (tidak dibuat
  oleh builder).

## Menjalankan bot

Konfigurasi hanya lewat environment; jangan commit secret apa pun:

```bash
CT_API_KEY=... COMMIT8=<8 karakter commit final> \
BOT_STATE=/path/di/luar/repo/bot-state.json \
BOT_LOG=/path/di/luar/repo/bot.log \
BOT_INTERVAL_SEC=900 \
python3 bot.py          # loop; tambah --once untuk satu siklus
```

`PREDICTED_API_URL` dapat dioverride (default
`https://api.predicted.gg`). State dan log diarahkan ke luar repo.
