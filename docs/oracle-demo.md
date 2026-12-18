# Oracle Cloud demo: one VM

Run one demo copy of DineBridge on an Ubuntu ARM64 VM using the existing
`compose.aws.yaml`. Despite its name, that file uses ordinary Docker services;
no AWS account is needed. This guide leaves payments, WhatsApp and email off,
keeps uploaded images on the VM, and runs the API with one worker.

## 1. Create the VM

In your Oracle **home region**, open **Compute → Instances → Create instance**.

| Setting | Value |
| --- | --- |
| Name | `dinebridge-demo` |
| Type / shape | Virtual machine / `VM.Standard.A1.Flex` |
| CPU / memory | 1 OCPU / 4 GB |
| Image | Ubuntu Server 24.04 LTS, ARM64, Always Free eligible |
| Capacity | On-demand |
| Boot volume | 50 GB, within Always Free eligibility |
| Network | Public subnet, internet gateway and assigned public IPv4 |
| SSH | Your public SSH key; retain the private key on your Mac |

This is a starting allocation, not a measured minimum. Oracle currently documents
2 OCPUs, 12 GB RAM and 200 GB combined boot/block storage for Always Free
accounts. Check your tenancy's remaining allowance and the resource eligibility
before creating it. If A1 is out of capacity, try another available domain in
your home region or retry later.

Add stateful ingress rules in the instance's network security group or subnet
security list: TCP 22 from your public IP with `/32`, TCP 80 and 443 from
`0.0.0.0/0`. Keep outbound access for image downloads and HTTPS. Do not publish
5432, 6379 or 8000. The host firewall must also permit SSH and web traffic;
retain existing SSH access when adjusting it. Docker publishes only web ports
in this Compose configuration.

## 2. Choose a temporary hostname

Until you provide a domain, use `YOUR_PUBLIC_IP.sslip.io`, substituting the VM's
actual public IPv4, for example `203.0.113.10.sslip.io` (example address only).
The service resolves the embedded IP without a DNS account. Confirm the actual
hostname resolves before deployment:

```sh
dig +short YOUR_PUBLIC_IP.sslip.io
```

Caddy can request an HTTPS certificate when that hostname resolves correctly and
ports 80/443 reach the VM. Public certificate issuance can be rate limited; if
it fails, inspect `web` logs rather than repeatedly rebuilding. Your future
domain will replace this hostname. Guest QR URLs issued now use the temporary
hostname, so plan to regenerate them after the change.

## 3. Connect and install Docker

On your Mac (replace both placeholders):

```sh
chmod 400 /path/to/YOUR_PRIVATE_KEY
ssh -i /path/to/YOUR_PRIVATE_KEY ubuntu@YOUR_PUBLIC_IP
```

On the new Ubuntu 24.04 ARM64 VM:

```sh
dpkg --print-architecture
sudo apt update
sudo apt install -y ca-certificates curl git
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
sudo tee /etc/apt/sources.list.d/docker.sources >/dev/null <<'EOF'
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: noble
Components: stable
Architectures: arm64
Signed-By: /etc/apt/keyrings/docker.asc
EOF
sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo docker compose version
```

The architecture check should print `arm64`. Build the images on this VM so
Docker selects native ARM images. The complete application build has not yet
been verified on OCI ARM; report a failed build before changing image versions.

## 4. Clone and configure

Clone the repository into `~/dinebridge`. For a private repository, use a
read-only GitHub deploy key; see the Git access instructions in
[aws-trial.md](aws-trial.md#3-get-the-code-with-git). Use the committed and pushed
revision intended for the demo. Local uncommitted changes do not reach a clone.
Do not copy your development `.env`, local database or demo credentials.

On the VM, replace `YOUR_HOSTNAME` with the temporary hostname from step 2:

```sh
cd ~/dinebridge
bash deploy/init-aws-env.sh YOUR_HOSTNAME
nano deploy/aws.env
```

The script creates private generated credentials in the Git-ignored
`deploy/aws.env`. Keep its existing contents and add:

```dotenv
WEB_CONCURRENCY=1
REPORTS_ENABLED=1
GAMES_ENABLED=1
MEDIA_STORAGE=local
ONLINE_PAYMENTS_ENABLED=0
RAZORPAY_SANDBOX_ENABLED=0
GUEST_EMAIL_RECEIPTS=0
GUEST_WHATSAPP_RECEIPTS=0
STAFF_LINK_DELIVERY=manual
BACKUP_KEEP_DAYS=3
```

Keep `DJANGO_DEBUG=0` (already fixed by Compose), even for this public demo.
Do not enable the `payments` profile for this setup. Store a private copy of the
secrets file securely; never paste it into chat or commit it.

## 5. Build and start

Run these in order from `~/dinebridge`:

```sh
dc() { sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml "$@"; }
dc config --quiet
dc build
dc up -d db redis
dc run --rm ops python db/migrate.py
dc run --rm ops python db/set_app_password.py
dc up -d
dc ps
```

`dc` is a convenience function for the current shell; define it again after
reconnecting. Migrations create the restricted roles, and the next command
enables their logins. The API and outbox worker use those restricted roles;
owner commands run through `ops`.

Check from your Mac:

```sh
curl -f https://YOUR_HOSTNAME/healthz
curl -f https://YOUR_HOSTNAME/readyz
```

Both should return HTTP 200. If startup or HTTPS fails, inspect on the VM:

```sh
dc logs --tail=100 api worker web backup
```

## 6. Create the demo restaurant

On the VM, replace the email with yours and enter a new password when prompted:

```sh
dc run --rm ops python manage.py bootstrap_tenant \
  --tenant-slug demo --legal-name 'DineBridge Demo' \
  --brand-slug demo --brand-name 'DineBridge Demo' \
  --outlet-slug main --outlet-name 'Demo Outlet' \
  --owner-email you@example.com
```

Open `https://YOUR_HOSTNAME/staff`. Add a menu category, dish and table, enable
**Accept new orders**, then scan the table QR on your phone. Accept the first
order in **Floor** or **Waiter** if the outlet requires it. Verify kitchen
updates, guest order tracking, cash billing and PDF download. Try reports and
table games; Quiz Duel additionally needs **Allow table against table** enabled.
Use fictional customer data. The debug seed commands are intentionally disabled
on this public deployment; populate the demo through the staff portal.

Check resource usage during the demo and during a build:

```sh
sudo docker stats --no-stream
free -h
df -h /
```

Builds and PDF rendering can spike memory/CPU. Increase the allocation if
measurements show a need. Local database backups run daily and verify a restore;
uploaded media is not included. Export anything you want to retain before
deleting the VM. Do not run `docker compose down --volumes` unless you intend to
delete the demo database, uploads and backups. Oracle can reclaim idle Always
Free instances, so treat this environment as recoverable demo infrastructure.

## 7. Switch to your domain later

Point the domain's A record to the VM's current public IPv4. Change `APP_DOMAIN`
in `deploy/aws.env`, then run `dc up -d`. Caddy and the API will pick up the new
hostname. Verify HTTPS and sign in again at the new origin. Regenerate guest QR
URLs and update any saved links. Keep the same database volumes and secrets;
do not rerun the initialization script or bootstrap command.

References, checked 2026-12-11:

- [Oracle Always Free resources](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)
- [Docker Engine on Ubuntu](https://docs.docker.com/engine/install/ubuntu/)
- [Temporary DNS and TLS with sslip.io / nip.io](https://nip.io/)
