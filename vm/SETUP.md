# Run the paper maker on Google Cloud (about 15 minutes, once)

The bot runs on a small always-on Google computer (a "VM"). It reads Kalshi's public prices,
places **no** orders, and writes results to the "Maker Paper" and "Maker Health" tabs of the
"Meme Coin - Kalshi" sheet. GitHub only stores the code.

## 1. Open Cloud Shell
1. Go to https://console.cloud.google.com and sign in with the Google account that owns
   project **meme-coin-496713** (the project of the sheet's `meme-coin` service account).
2. Pick that project in the project picker at the top.
3. Click the **>_** icon (top right, "Activate Cloud Shell"). A terminal opens at the bottom.
   If Google asks you to set up billing, do it: the free tier needs a card on file.

## 2. Paste these commands into Cloud Shell
```bash
gcloud config set project meme-coin-496713
gcloud services enable compute.googleapis.com sheets.googleapis.com
curl -fsSLo startup.sh https://raw.githubusercontent.com/teetimetjc/memecoinpolymarket/claude/wonderful-carson-sjjqcy/vm/startup.sh
gcloud compute instances create kalshi-paper \
  --zone=us-central1-a --machine-type=e2-micro \
  --boot-disk-type=pd-standard --boot-disk-size=10GB \
  --image-family=debian-12 --image-project=debian-cloud \
  --service-account=meme-coin@meme-coin-496713.iam.gserviceaccount.com \
  --scopes=https://www.googleapis.com/auth/spreadsheets \
  --metadata-from-file=startup-script=startup.sh
```
`e2-micro` in `us-central1` with a 10 GB standard disk is inside Google's always-free tier.
Google may still charge a few dollars a month for the VM's internet address.

## 3. Check it is alive (after ~3 minutes)
```bash
gcloud compute ssh kalshi-paper --zone=us-central1-a --command='sudo journalctl -u paper-maker -n 30 --no-pager'
```
You should see `sheet: ready` and `start: maker-v1`. After that, the sheet's **Maker Health**
tab updates every 10 minutes. If it stops updating, the bot is down.

Commodity and currency markets trade on weekdays (closed roughly Friday evening to Sunday
evening US time), so expect paper bids only then.

## 4. Set a budget alert (2 minutes)
Console menu > **Billing** > **Budgets & alerts** > **Create budget**: amount **$5**, alerts at
50% / 90% / 100%. It emails you if anything costs more than expected.

## Everyday commands (in Cloud Shell)
| What | Command |
|---|---|
| Last log lines | `gcloud compute ssh kalshi-paper --zone=us-central1-a --command='sudo journalctl -u paper-maker -n 50 --no-pager'` |
| Pick up new code from GitHub | `gcloud compute instances reset kalshi-paper --zone=us-central1-a` (restarts; the startup script pulls the code) |
| Pause (stops the bot, no compute cost) | `gcloud compute instances stop kalshi-paper --zone=us-central1-a` |
| Resume | `gcloud compute instances start kalshi-paper --zone=us-central1-a` |
| Delete everything | `gcloud compute instances delete kalshi-paper --zone=us-central1-a` |
