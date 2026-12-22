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
- Sinyal momentum EMA pendek (fast alpha 0,5 vs slow alpha 0,15) dari
  harga spot publik Coinbase tanpa API key; parameter sedikit dan
  tidak ditune ke noise jendela 24 jam.
- Posisi mikro: notional per order maksimal 1,5% ekuitas paper,
  maksimal satu posisi terbuka.
- Semua order bot bertag `mf1.<commit8>.<n>` dengan penghitung `n`
  persisten di state file lokal (restart-safe).
- Kill-switch: drawdown split mencapai -1% berarti flat dan berhenti
  trading sisa split itu.
- Flat/risk-off 30 menit menjelang batas split 07:00 WIB dan deadline
  23 Desember 2026 19:00 WIB.
- Posisi ditutup saat momentum berbalik atau setelah dua siklus,
  membantu target minimal 10 fills tanpa overtrading.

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
BOT_INTERVAL_SEC=1800 \
python3 bot.py          # loop; tambah --once untuk satu siklus
```

`PREDICTED_API_URL` dapat dioverride (default
`https://api.predicted.gg`). State dan log diarahkan ke luar repo.
