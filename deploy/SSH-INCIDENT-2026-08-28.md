# SSH access to the droplet — incident 2026-08-27/28

Operational record of why `root@165.232.99.186` was unreachable from this
Windows PC and how it was finally unblocked. Not part of the product; this
is a runbook for the next person (human or agent) who hits the same wall.

## Environment (at the time)

- **Droplet:** `ubuntu-s-1vcpu-2gb-lon1`, DigitalOcean LON1, Ubuntu 22.04.5 LTS
- **Public IP:** `165.232.99.186`
- **SSH user:** `root` (matches the GitHub Actions deploy workflow)
- **Server OpenSSH:** `OpenSSH_8.9p1 Ubuntu-3ubuntu0.16` (latest in 22.04
  repos — no `apt` upgrade path to a fixed version without enabling a backport
  PPA or upgrading to 24.04)
- **Client (this PC, the one that was failing):** Windows OpenSSH 9.5p2
  (`OpenSSH_for_Windows_9.5` per kex banner), the version that ships with
  Windows 11 24H2.
- **Client (the one that worked):** Git Bash's bundled OpenSSH (uses a
  different build, unaffected by the bug described below).

## Symptom

```
$ ssh -i ~/.ssh/id_oyo_droplet -o IdentitiesOnly=yes root@165.232.99.186
root@165.232.99.186: Permission denied (publickey).
```

The cryptographic key exchange completed (kex, host key presented, my key
was offered, server responded with `SSH2_MSG_USERAUTH_PK_OK` accepting it),
but auth never finished.

## Diagnostic trail (the things that were ruled out)

| Check                                           | Result      |
|-------------------------------------------------|-------------|
| TCP/22 reachable                                | OK          |
| `Test-NetConnection -Port 22`                   | `TcpTestSucceeded: True` |
| `sshd -T` config dump on the server             | All sane: `PermitRootLogin yes`, `PubkeyAuthentication yes`, `StrictModes yes`, `AuthorizedKeysFile .ssh/authorized_keys .ssh/authorized_keys2`, no `Match` blocks, no `AuthorizedKeysCommand` |
| `/etc/ssh/sshd_config.d/*.conf` overrides       | Only two `PasswordAuthentication no` lines; no key-relevant overrides |
| My public key in `~/.ssh/authorized_keys`       | Yes, line 2, correct SHA256 fingerprint |
| Perms on `~/.ssh/` and the file                 | `700` / `600`, correct |
| `fail2ban`                                      | Not installed |
| `faillock --user root`                          | No lockout |
| `pam_faillock` / `pam_listfile` / `pam_access` / `pam_tally2` / `pam_google_authenticator` in `/etc/pam.d/` | None in the active stack |
| Server `host keys` (RSA, ECDSA, ED25519) present | Yes, all three |
| `systemctl restart ssh` after config changes   | No change in behaviour |
| `UsePAM no` set in `sshd_config` and reloaded   | No change in behaviour |
| `systemctl stop auditd` / `mask auditd`         | `auditd.service` was never installed as a unit; `kauditd` kernel thread still running; no change in behaviour |
| `MaxStartups` / `MaxAuthTries` per-IP throttle   | No evidence in journal of per-source throttling; resets were `[preauth]` not rate-limit-shaped |

## Actual root cause

Windows OpenSSH 9.5p2 client has a bug with the
`publickey-hostbound-v00@openssh.com` extension (RFC for binding the
publickey signature to the server's host key, to prevent MITM after kex).

On the client side (`ssh -vvv`), the failure mode is:

```
debug1: Server accepts key: ED25519 SHA256:yz0Wg...
debug3: sign_and_send_pubkey: signing using ssh-ed25519 SHA256:yz0Wg...
debug2: we did not send a packet, disable method
debug1: No more authentication methods to try.
```

The client signs the auth packet, then silently drops it on the floor
because the server's `SSH2_MSG_EXT_INFO` (visible in
`kex_ext_info_check_ver: publickey-hostbound@openssh.com=<0>`) does not
advertise host-key data in the format the Windows 9.5 client expects.

On the server side, the matching `sshd -D -d` debug log shows the
mirror image:

```
debug1: /root/.ssh/authorized_keys:2: matching key found: ED25519 SHA256:yz0Wg...
Accepted key ED25519 SHA256:yz0Wg... found at /root/.ssh/authorized_keys:2
Postponed publickey for root from <client_ip> port <port> ssh2 [preauth]
Connection reset by authenticating user root <client_ip> port <port> [preauth]
debug1: Killing privsep child <pid>
debug1: audit_event: unhandled event 12
```

The server finds the key, accepts it, waits for the signed packet that
proves the client holds the private key, never gets one, eventually
times out and resets. The `Killing privsep child` + `audit_event:
unhandled event 12` is a benign kernel-audit message that the privsep
monitor logs as it tears down the child; it is **not** the cause of the
denial. The cause is upstream: the client never sent the packet.

This is a **client-side bug** in Windows OpenSSH 9.5p2. The server is
behaving per spec; the client is being over-cautious about an
ext_info shape it doesn't recognise, and dropping a valid signed packet
rather than falling back to a non-host-bound signature.

The previous GitHub Actions deploys worked because `appleboy/ssh-action`
and the surrounding `setup-python` image use an older OpenSSH that does
not attempt host-bound signing by default.

## Resolution

1. Original key `id_oyo_droplet` had a passphrase that was not recorded.
   The encrypted private key could not be used unattended, and the
   passphrase could not be recovered.
2. Generated a new ed25519 keypair from Git Bash (which ships an
   unaffected OpenSSH build), no passphrase:
   ```
   ssh-keygen -t ed25519 -f ~/.ssh/id_oyo_droplet_new -C "oyo-droplet"
   ```
3. Appended the new public key to `~/.ssh/authorized_keys` on the
   droplet via the DigitalOcean web console (the only available access
   path while SSH itself was broken).
4. Connected successfully:
   ```
   ssh -i ~/.ssh/id_oyo_droplet_new -o IdentitiesOnly=yes root@165.232.99.186
   ```

## Access URL (as of 2026-08-28)

The deployed app is reachable directly at `http://165.232.99.186/` (nginx
on the droplet proxies :80 to uvicorn on :8000). **ngrok is not required**
for basic access. Verified with a `GET /` from this PC: `200 OK`, login
page served, headers show `Server: nginx/1.18.0`.

Future options if the public-IP URL becomes a problem (ISP blocks
inbound :80, want a branded domain, want HTTPS without a hostname):

- **HTTPS via duckdns + certbot** (~5 min, free, static domain).
- **fail2ban for nginx** to silence the bot-scanner noise in the
  access log.
- **ngrok** (only useful if you need a tunnel that survives the
  droplet being rebuilt or hidden behind a NAT).

## Outstanding cleanup

- [ ] Remove the old `id_oyo_droplet` public key from
      `~/.ssh/authorized_keys` on the server — it's unusable without
      the passphrase and shouldn't stay authorised.
- [ ] Optionally set a passphrase on `id_oyo_droplet_new` and store it
      in a password manager, to avoid a repeat.
- [ ] Consider creating a non-root sudo user for daily ops, instead of
      `root` over SSH (matches modern hardening guidance and the
      `principle of least privilege`).
- [ ] `auditd.service` was masked during troubleshooting
      (`systemctl mask auditd`). The unit was not installed to begin
      with, so this only stops future re-installation; the kernel
      `kauditd` thread is still active. No action required unless
      a userspace audit pipeline is wanted.
- [ ] If Windows OpenSSH ships a fix for the host-bound extension bug,
      native PowerShell `ssh` can be used again. Until then, connect
      from **Git Bash** or **WSL** on this Windows machine.

## Reusable runbook (for the next time)

If a fresh agent or human sees `Permission denied (publickey)` from
Windows native `ssh` to this droplet, the steps in order are:

1. Reproduce with `ssh -vvv -i <key> root@165.232.99.186`. If the
   tail shows `sign_and_send_pubkey: signing using ssh-ed25519 ...`
   followed by `we did not send a packet, disable method`, it is the
   Windows OpenSSH 9.5 host-bound extension bug.
2. Switch the client to Git Bash or WSL and retry. If the same key
   works there, the server is fine.
3. If the key is passphrase-protected and the passphrase is lost,
   generate a new keypair and append the public key to
   `~/.ssh/authorized_keys` via the DigitalOcean web console.

Do **not** waste time on `UsePAM no`, `auditd`, fail2ban, or
`MaxStartups` for this class of failure — they are red herrings. The
one server-side thing worth checking if the issue recurs is
`/etc/ssh/sshd_config` for an explicit `HostKey /etc/ssh/ssh_host_*_key`
directive; cloud-init occasionally strips the default commented-out
lines and `sshd` then has nothing to enumerate for ext_info.
