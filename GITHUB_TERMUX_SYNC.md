# GitHub + Termux sync

## PC: prepare the repository

Do not upload `config.py` or `firebase_key.json`. They are already ignored by `.gitignore`.

Create a GitHub repository in the browser, then run these commands on the PC inside the bot folder:

```bash
git init
git add .
git commit -m "Initial TRC Bot upload"
git branch -M main
git remote add origin https://github.com/YOUR_USERNAME/TRC_Bot.git
git push -u origin main
```

## Termux: first install

```bash
pkg update
pkg install git python -y
termux-wake-lock
git clone https://github.com/YOUR_USERNAME/TRC_Bot.git
cd TRC_Bot
cp .env.example .env
nano .env
python -m pip install -r requirements.txt
chmod +x termux/run_bot.sh termux/update_bot.sh
bash termux/run_bot.sh
```

## Termux: get updates later

```bash
cd ~/TRC_Bot && bash termux/update_bot.sh
```

## Safe secret handling

- Store `DISCORD_BOT_TOKEN` in `.env`
- Store `FIREBASE_SERVICE_ACCOUNT_JSON` in `.env`
- Keep `config.py` and `firebase_key.json` only on private machines if you still need them locally
