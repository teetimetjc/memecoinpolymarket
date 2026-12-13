# Google Cloud setup (about 20 minutes, once)

One small always-on Google computer runs three things:
1. **lip-maker**: the rewards market maker. DRY (no orders) until you turn it live.
2. **rewards-scan**: scans every rewarded Kalshi market every 30 minutes (read-only).
3. **paper-maker**: the 15-minute paper test (read-only).

Everything reports to the "Meme Coin - Kalshi" sheet: tabs **LIP Health**, **LIP Log**,
**LIP Control**, **Rewards Scan**, **Rewards Log**, **Maker Paper**.

## Step 1. Create the computer (Cloud Shell)
1. Open https://console.cloud.google.com, signed in with the Google account that owns project
   **meme-coin-496713**, and pick that project at the top.
2. Click **>_** (top right, "Activate Cloud Shell"). If asked to enable billing, do it (the free
   tier needs a card on file).
3. Paste:
```bash
gcloud config set project meme-coin-496713
gcloud services enable compute.googleapis.com sheets.googleapis.com
curl -fsSLo startup.sh https://raw.githubusercontent.com/teetimetjc/memecoinpolymarket/claude/wonderful-carson-sjjqcy/vm/startup.sh
gcloud compute instances create kalshi-bot \
  --zone=us-central1-a --machine-type=e2-micro \
  --boot-disk-type=pd-standard --boot-disk-size=10GB \
  --image-family=debian-12 --image-project=debian-cloud \
  --service-account=meme-coin@meme-coin-496713.iam.gserviceaccount.com \
  --scopes=https://www.googleapis.com/auth/spreadsheets \
  --metadata-from-file=startup-script=startup.sh
```
Wait 3 minutes, then check:
```bash
gcloud compute ssh kalshi-bot --zone=us-central1-a --command='sudo journalctl -u paper-maker -u rewards-scan -n 20 --no-pager'
```
(The first `ssh` asks to create an SSH key: press Enter through the questions.)

## Step 2. Make a Kalshi API key
1. On kalshi.com: **Account & security** > **API Keys** > **Create Key**.
2. Kalshi shows a **Key ID** and downloads a **private key file** (`.key` / `.pem`). Keep both.
   Never paste the private key into a chat, email or GitHub.

## Step 3. Put the key on the computer (Cloud Shell)
1. In Cloud Shell, click **⋮** (top right of the shell) > **Upload**, choose the private key file.
   Rename it if needed so it is called `kalshi.key` in Cloud Shell's home folder.
2. Paste, replacing `PASTE-KEY-ID-HERE` with your Key ID:
```bash
gcloud compute scp kalshi.key kalshi-bot:/tmp/kalshi.key --zone=us-central1-a
gcloud compute ssh kalshi-bot --zone=us-central1-a --command='
sudo mv /tmp/kalshi.key /home/bot/kalshi.key && sudo chown bot:bot /home/bot/kalshi.key && sudo chmod 600 /home/bot/kalshi.key
printf "%s\n" "KALSHI_KEY_ID=PASTE-KEY-ID-HERE" "KALSHI_KEY_FILE=/home/bot/kalshi.key" \
  "LIP_ARGS=--markets KXGTAONLINE-GTA6ONLINE-28 --contracts 35 --max-dollars 40 --max-unpaired-loss 5 --max-day-loss 10" \
  | sudo tee /home/bot/lip.env >/dev/null
sudo chown bot:bot /home/bot/lip.env && sudo chmod 600 /home/bot/lip.env
sudo systemctl restart lip-maker && sleep 20 && sudo journalctl -u lip-maker -n 15 --no-pager'
rm kalshi.key
```
You should see `DRY ... would-quote buy YES 35 @ 0.75` style lines. This is still DRY: no orders.

## Step 4. Go live (only when you are ready)
```bash
gcloud compute ssh kalshi-bot --zone=us-central1-a --command='
sudo sed -i "s/^LIP_ARGS=\(.*\)$/LIP_ARGS=\1 --live/" /home/bot/lip.env && sudo systemctl restart lip-maker && sleep 30 && sudo journalctl -u lip-maker -n 20 --no-pager'
```
Then, in the sheet, tab **LIP Control**, cell **B1**: type `RUNNING`. Within ~30 seconds the
bot places its two orders. **To stop at any time, type `HALTED` in B1**: it cancels its orders
within ~30 seconds. Check Kalshi's market page: your orders and an estimated reward should show.

## Limits (in LIP_ARGS)
| setting | default | meaning |
|---|---|---|
| `--contracts` | 35 | contracts per side |
| `--max-dollars` | 40 | most money committed in orders + positions |
| `--max-unpaired-loss` | 5 | if a one-sided fill is down $5, cancel, sell it, stop that market for the day |
| `--max-day-loss` | 10 | stop that market for the day after losing $10 |
| `--markets` | one ticker | comma-separated list to quote several markets |

## Everyday commands (Cloud Shell)
| What | Command |
|---|---|
| Bot log | `gcloud compute ssh kalshi-bot --zone=us-central1-a --command='sudo journalctl -u lip-maker -n 50 --no-pager'` |
| Change settings | `gcloud compute ssh kalshi-bot --zone=us-central1-a --command='sudo nano /home/bot/lip.env'` then restart (next row) |
| Restart bot / pick up new code | `gcloud compute instances reset kalshi-bot --zone=us-central1-a` |
| Stop the computer | `gcloud compute instances stop kalshi-bot --zone=us-central1-a` (the bot does not cancel orders when the machine is stopped hard: set B1 to HALTED first) |

## Budget alert (2 minutes)
Console menu > **Billing** > **Budgets & alerts** > **Create budget**: $5, alerts at 50/90/100%.
