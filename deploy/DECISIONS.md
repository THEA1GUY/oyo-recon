# Deployment Decisions (testing phase)

**Date:** 2026-08-15
**Status:** Testing deployment on DigitalOcean

## Droplet choice
- DigitalOcean Basic droplet, **$6/mo** — 1 vCPU, 1GB RAM, 25GB SSD, 1000GB transfer
- Region: **London (lon1)**
- Image: Ubuntu (guide written for 22.04 LTS; 24.04 works but ships Python 3.12 instead of the tested 3.11)
- Public IPv4: **enabled** (required). IPv6: skipped. Monitoring: on. Backups: skipped during testing.
- **Resize to $12/mo (2GB) before going live with the company.**

## Deployment method
Follow `deploy/DEPLOY-GO54.md` on the droplet (systemd + nginx + certbot + ufw).
Required on 1GB: add a 1GB swapfile (see guide gotchas).

## Accounts (multi-user is live in this codebase)
- First boot seeds `admin` from `OYORECON_PASSWORD` in `.env`
- Team members: `python -m oyorecon.cli user add|list|disable|enable|password`
- Each web user gets private `data/<username>/` and `output/<username>/` folders
- Runs are per-user tickets: no double-start per user; different users run in parallel

## Testing-phase cost control
- `OPENAI_ACCOUNTANT_MODEL=gpt-4o-mini` during testing
- Switch back to `gpt-4o` for real reconciliations

## Known caveats
- 11 parser tests fail against the current reduced `data/` folder (pre-existing; full dataset expected 2,608 bank lines, folder has 222)
- Multi-user/auth/web suites: 48/48 passing
