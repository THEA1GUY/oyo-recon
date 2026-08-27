# Hosting OYO Recon on a go54 VPS

A go54 VPS gives you a plain Linux server with root — the right home for this
app: real persistent disk (your SQLite db + files survive restarts), no request
timeouts, and outbound access to OpenAI for the AI accountant.

These steps assume **Ubuntu 22.04** and that you point a domain (or subdomain
like `recon.yourdomain.com`) at the VPS IP. Run everything as a sudo user.

---

## 1. Get the code + Python onto the box

```bash
sudo apt update && sudo apt install -y python3.11 python3.11-venv git nginx
sudo useradd --system --create-home --home-dir /opt/oyo-recon oyorecon
sudo -u oyorecon git clone <your-repo-url> /opt/oyo-recon   # or scp the folder up
cd /opt/oyo-recon
sudo -u oyorecon python3.11 -m venv .venv
sudo -u oyorecon .venv/bin/pip install -r requirements.txt
```

> The app needs Python 3.10+ (it uses `str | None` syntax). 3.11 matches the
> version it was built and tested on.

## 2. Configure secrets

```bash
sudo -u oyorecon cp .env.example .env
sudo -u oyorecon nano .env        # set OPENAI_API_KEY (and ORG_* branding)
```

On first boot the server creates an **`admin` account** whose password is the
`OYORECON_PASSWORD` from the environment (`.env`). Add team members with the
CLI, then log in with real usernames:

```bash
sudo -u oyorecon .venv/bin/python -m oyorecon.cli user add ada --password '...' --name "Ada"
sudo -u oyorecon .venv/bin/python -m oyorecon.cli user list
sudo -u oyorecon .venv/bin/python -m oyorecon.cli user disable ada   # offboard
```

`OYORECON_PASSWORD` is only read at first boot to seed `admin`; after that the
users live in the database. If the env var stays set it is simply ignored once
accounts exist. Real bank records: never leave `admin` with the default
password.

## 3. Run it as an always-on service

```bash
sudo cp deploy/oyorecon.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now oyorecon
systemctl status oyorecon          # should say "active (running)"
curl -I http://127.0.0.1:8000/login   # should return 200
```

If it crashes, `journalctl -u oyorecon -f` shows why.

## 4. Put Nginx in front (uploads + the long accountant calls)

```bash
sudo cp deploy/nginx-oyorecon.conf /etc/nginx/sites-available/oyorecon
# edit the file: set server_name to your domain
sudo ln -s /etc/nginx/sites-available/oyorecon /etc/nginx/sites-enabled/
sudo rm -f /etc/nginx/sites-enabled/default
sudo nginx -t && sudo systemctl reload nginx
```

## 5. HTTPS (do not skip — bank data over plain HTTP is unsafe)

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d recon.yourdomain.com
```

Certbot edits the Nginx file to add the SSL block and auto-renews.

## 6. Firewall

```bash
sudo ufw allow OpenSSH
sudo ufw allow 'Nginx Full'
sudo ufw enable
```

Port 8000 stays internal; only 80/443 (and SSH) are exposed.

---

## Updating later

```bash
cd /opt/oyo-recon
sudo -u oyorecon git pull
sudo -u oyorecon .venv/bin/pip install -r requirements.txt
sudo systemctl restart oyorecon
```

## Where your data lives (and backing it up)

Everything is under `/opt/oyo-recon`: `oyorecon.db` (database AND user
accounts), `data/<username>/` (each user's uploaded records), `output/<username>/`
(generated Excel + per-user caches). On a VPS this is permanent, so the
Supabase backup layer is **optional**. For off-box safety, a nightly copy is
enough — e.g. a cron job:

```bash
# back up the db + inputs nightly to /opt/backups (add via: sudo crontab -e)
0 2 * * * tar czf /opt/backups/oyorecon-$(date +\%F).tgz -C /opt/oyo-recon oyorecon.db data output
```

## Gotchas specific to this app

- **The accountant loop is slow by design** (up to 40 OpenAI turns). The Nginx
  `proxy_read_timeout 600s` in the provided config is what stops it being cut
  off — don't lower it.
- **One worker.** Multiple uvicorn workers would each open the same SQLite
  file and fight; the service file pins `--workers 1`. Different users run
  their own reconciliations in parallel threads inside that one process —
  that's fine, don't "scale" with workers.
- **Each user has their own data folder** (`data/<username>/`). The base
  `data/` folder is only used by the CLI on the box itself, not by web users.
- **Model choice = cost.** `OPENAI_ACCOUNTANT_MODEL=gpt-4o` is capable but not
  free per run. Drop to `gpt-4o-mini` to cut cost while testing.
- **Swap helps on small droplets.** The 120-page PDF parse spikes memory; on a
  1GB droplet add a 1GB swapfile (`fallocate`/`mkswap`/`swapon`) so a parse
  spike slows down instead of killing the service.
