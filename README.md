<p align="center"><img src="assets/banner.svg" alt="AstrShop" width="100%"></p>

<p align="center">
<img src="https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white" alt="Python">
<img src="https://img.shields.io/badge/python--telegram--bot-21.x-26A5E4?logo=telegram&logoColor=white" alt="PTB">
<img src="https://img.shields.io/badge/SQLite-built--in-003B57?logo=sqlite&logoColor=white" alt="SQLite">
<img src="https://img.shields.io/badge/License-MIT-e9c77b" alt="MIT">
</p>

<p align="center"><b>English</b> · <a href="README.fa.md">فارسی</a></p>

A single-file Telegram shop bot for selling **Telegram Stars** and **Gifts**, with colored inline buttons, a wallet, live pricing and a full admin panel. The bot's interface is in Persian and prices are in Iranian toman.

## ✨ Features

### For customers
- ⭐️ Buy Stars (preset packs or a custom amount), for yourself or someone else
- 💰 Sell Stars to the shop (Telegram Stars invoice, credited to the wallet)
- 🎁 Regular and seasonal gifts, priced in Stars
- 👛 Wallet: top up, pay, withdraw
- 🧾 Card-to-card payment with receipt upload, live countdown and order cancellation
- 📦 Order history, filters and tracking by code
- 🎧 In-bot support

### For the admin
- 📥 Approve or reject receipts, mark orders as delivered, refund to wallet
- 💸 Withdrawal requests
- 📊 Sales statistics and order search
- 👥 User management: balance, blocking, messaging
- 🎁 Gift management and 🏷 discount codes
- 📈 Automatic pricing from the live USDT rate plus your profit margin
- 📣 Broadcasts and a purchase report channel
- 💾 Database backup, ⏸ shop open/close switch

> Delivery of Stars and gifts to the buyer is **manual**: you send them, then tap "sent" in the panel.

## 🚀 Quick start

```bash
git clone https://github.com/abolfazlshams/AstrShop.git
cd AstrShop
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # then edit it
python main.py
```

1. Create a bot with [@BotFather](https://t.me/BotFather) and put the token in `BOT_TOKEN`.
2. Run the bot, send `/id`, and put the number in `ADMIN_ID`. Restart.
3. Send `/panel` and set your card details and prices.

## ⚙️ Configuration

| Variable | Required | Description |
|---|---|---|
| `BOT_TOKEN` | ✅ | Token from BotFather |
| `ADMIN_ID` | ✅ | Your numeric Telegram ID |
| `ADMIN_USERNAME` | – | Used only when `ADMIN_ID` is empty |
| `SUPPORT_USERNAME` | – | Username opened by the support button |
| `PAYMENT_CARD`, `PAYMENT_NAME` | – | Initial card details |
| `ORDER_MINUTES` | – | Initial payment deadline (15) |
| `GRAM_PRICE_TOMAN` | – | Initial price of the optional Gram product |
| `DB_PATH` | – | SQLite file location |

## 💱 Pricing

The USDT rate is read from the Wallex public API every 5 minutes.

```
sell price per Star = 0.015 USD × USDT rate × (1 + profit%)
buy price per Star  = 0.013 USD × USDT rate × (1 − profit%)
```

A jump larger than 15% is ignored. Entering a sell price or rate by hand turns automatic pricing off. The USD bases are constants in `num_setting()`; check them against current market prices.

## 🖥 Running on PythonAnywhere

Upload the files, install the requirements (`pip install --user -r requirements.txt`), create `.env`, then run `python main.py` in a Bash console. Free accounts only reach allow-listed sites, and consoles are not guaranteed to stay alive.

To stop the bot without a keyboard, create a file named `stop.txt` next to `main.py`. Delete it before starting again.

## 📣 Report channel

Add the bot as a channel admin, then set the channel in **Panel → Settings**. Each delivered order is posted with a masked buyer ID.

## 🤖 Commands

`/start` `/menu` `/panel` `/id` `/cancel` `/paysupport`

## 🔐 Security

- Never commit `.env` or the database. Both are listed in `.gitignore`.
- If a token leaks, revoke it in BotFather.
- Always confirm the money arrived in your bank account before approving a receipt.

## 📄 License

[MIT](LICENSE)
