# TRC Bot 24/7 Deployment

If you want the bot to stay online even when your PC is off, you must run it on a remote server.

This project is ready for Docker deployment.

## 1. Prepare secrets

Create a local `.env` file from `.env.example`.

Required values:

- `DISCORD_BOT_TOKEN`
- `FIREBASE_DATABASE_URL`
- `FIREBASE_SERVICE_ACCOUNT_JSON`

For `FIREBASE_SERVICE_ACCOUNT_JSON`, paste the full JSON from your Firebase service account into one line.

## 2. Start the bot

```bash
docker compose up -d --build
```

## 3. Check logs

```bash
docker compose logs -f
```

## 4. Stop the bot

```bash
docker compose down
```

## 5. Why this works better

- `restart: unless-stopped` means Docker will bring the bot back after crashes and server reboots.
- The bot no longer depends on your desktop being online.
- Secrets are loaded from environment variables, not from local Windows-only paths.
