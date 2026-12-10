# AWS trial deployment (one EC2 instance)

This is a learning and demonstration deployment. It runs PostgreSQL, Redis, Django, the outbox worker, a backup service and the React site on one EC2 instance with Docker Compose. Caddy serves HTTPS and routes `/api/*`, `/q/*`, `/healthz` and `/readyz` to Django, so guest and staff cookies stay on the same origin. PostgreSQL is reachable only inside the Docker network. It has one server, and backups leave the instance only if you set `BACKUP_S3_URI`; do not use it for live restaurant service as it stands.

## 1. Before launching an instance

1. In AWS Billing, inspect your account's Free Tier/credit eligibility and create a small monthly cost budget with email alerts. AWS benefits differ by account creation date and account plan. A running instance, EBS disk, public IPv4, and data transfer can consume credits or incur charges.
2. Choose one AWS Region near you, such as Mumbai (`ap-south-1`) if appropriate. Keep all resources in that Region.
3. In EC2, launch **Ubuntu Server 24.04 LTS**, an x86_64 image, with a **t3.small** (2 GiB RAM) for this Compose stack. Verify the instance type is eligible for *your* account's Free Tier or credits before launching. Use a 20 GiB `gp3` root volume. Create/download an SSH key pair (`.pem`) and keep it private.
4. Create a security group with inbound TCP **22 from My IP only**, **80 from Anywhere**, and **443 from Anywhere**. Allow outbound traffic. Do not open 5432 or 8000.
5. Start with the instance's assigned public IPv4. The trial URL can use `<public-ip-with-dashes>.sslip.io`, for example `1-2-3-4.sslip.io`. This free DNS service maps the embedded IP to the instance. A normal domain with an A record to the public IP also works. The instance's assigned public IPv4 changes when it is stopped and started; a static Elastic IP is available but has a charge. If the IP changes, update the hostname configuration and reprint QRs.

Wait for EC2 status checks to pass. In the commands below, replace `YOUR_IP`, `YOUR_KEY.pem`, and `YOUR_HOSTNAME` with your actual values. Do not type the angle brackets.

## 2. Install Docker on Ubuntu

On your Mac, connect with:

```sh
chmod 400 ~/Downloads/YOUR_KEY.pem
ssh -i ~/Downloads/YOUR_KEY.pem ubuntu@YOUR_IP
```

On EC2, install Docker Engine and the Compose plugin using Docker's official Ubuntu repository:

```sh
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
Architectures: amd64
Signed-By: /etc/apt/keyrings/docker.asc
EOF
sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo docker compose version
```

The `sudo docker` commands below avoid adding your account to the Docker group, which grants root-equivalent access.

## 3. Get the code with Git

On your **Mac**, commit and push the AWS deployment files first. `git clone` can only download committed and pushed files. Review `git status` and ensure `.env`, `deploy/aws.env`, and `.local-demo-credentials.json` are not staged.

```sh
cd /path/to/DineBridge
git add .gitignore README.md compose.aws.yaml deploy/init-aws-env.sh deploy/aws.env.example docs/aws-trial.md frontend/.dockerignore frontend/Caddyfile.aws frontend/Dockerfile.aws
git diff --cached --check
git diff --cached --stat
git commit -m "Add AWS trial deployment setup"
git push origin main
```

On **EC2**, use one of these options:

- **Public GitHub repository:** `git clone https://github.com/aadarshreddydepa/DineBridge.git ~/dinebridge`
- **Private GitHub repository:** create a read-only GitHub deploy key on EC2, add its **public** half under the repository's **Settings → Deploy keys**, then clone with the SSH URL. Do not copy your personal GitHub password or token onto EC2.

```sh
ssh-keygen -t ed25519 -f ~/.ssh/dinebridge_deploy -C dinebridge-ec2 -N ''
cat ~/.ssh/dinebridge_deploy.pub
# Add the displayed public key to GitHub; leave “Allow write access” unchecked.
GIT_SSH_COMMAND='ssh -i ~/.ssh/dinebridge_deploy -o IdentitiesOnly=yes' \
  git clone git@github.com:aadarshreddydepa/DineBridge.git ~/dinebridge
```

Run the SSH clone command only for a private repository after adding the deploy key. Verify the GitHub host key when SSH first asks; compare it with GitHub's published fingerprint. The AWS secrets file is created on EC2 in the next step and is ignored by Git.

## 4. Configure and start the app

Reconnect to EC2 and run:

```sh
cd ~/dinebridge
bash deploy/init-aws-env.sh YOUR_HOSTNAME
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml config --quiet
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml build
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d db redis
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python db/migrate.py
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python db/set_app_password.py
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml ps
```

The order matters. The migrations create two restricted database roles without a login, `dinebridge_app` for the API and `dinebridge_worker` for the event worker; `db/set_app_password.py` gives them the passwords that `init-aws-env.sh` generated and must print `dinebridge_app can now log in.` and `dinebridge_worker can now log in.` Until it has run, the API and the worker cannot connect, the `api` container never becomes healthy, and `web` does not start. Migrations and every `manage.py` command run through the one-off `ops` service, the only application container that holds the database owner's password; the `api` container cannot run them. `up -d` starts `api`, `worker`, `backup` and `web`; `ps` should show `api` and `worker` as `healthy` within half a minute.

Use a hostname without `https://` when running `init-aws-env.sh`. It creates unique database and Django secrets in `deploy/aws.env` with file mode 600. Keep this file private and back it up securely. Caddy obtains and renews a public HTTPS certificate; initial issuance can take a few minutes. Ports 80 and 443 must reach the instance, and the hostname must resolve to its public IP.

Check from your Mac:

```sh
curl -f https://YOUR_HOSTNAME/healthz
curl -f https://YOUR_HOSTNAME/readyz
```

`/readyz` also reports Redis and event delivery; it should say `"status":"ok"`. It is the URL to give an uptime monitor (alert on any answer other than 200).

The site should open at `https://YOUR_HOSTNAME/` and the staff login at `https://YOUR_HOSTNAME/staff`.

## 5. Create your trial restaurant

On EC2, run the interactive bootstrap command. Use your own email address and enter a new owner password when prompted:

```sh
cd ~/dinebridge
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops \
  python manage.py bootstrap_tenant \
  --tenant-slug my-restaurant --legal-name 'My Restaurant' \
  --brand-slug my-brand --brand-name 'My Restaurant' \
  --outlet-slug main --outlet-name 'Main Outlet' \
  --owner-email you@example.com
```

Sign in at `/staff`. Add a category and dish under **Menu**, enable **Accept new orders** under **Settings**, and add a table under **Tables**. Print or save its QR before closing the dialog. Scan that QR on a phone and place an order. A new outlet starts with the visit gate "Confirm the first order", so the order is held: open **Floor**, where the table shows "Waiting for confirmation", accept it, and verify the order then appears in **Kitchen**. (Settings → "Starting a table" changes that behaviour.) The local demo credentials are not copied to AWS and will not work there.

To enable **Polish with AI**, create an API key in the Groq console, then enter it directly on EC2 without putting the key in your shell command history:

```sh
cd ~/dinebridge
read -rsp 'Groq API key: ' groq_key; printf '\n'
sed -i '/^GROQ_API_KEY=/d' deploy/aws.env
printf 'GROQ_API_KEY=%s\n' "$groq_key" >> deploy/aws.env
unset groq_key
chmod 600 deploy/aws.env
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d --force-recreate api
```

The key stays in the ignored `deploy/aws.env` file on EC2 and is passed only to the API container. The default model is `qwen/qwen3.8-27b`; set `GROQ_MODEL=` in the same file only if you want to choose a different Groq model. Groq's free plan has rate limits; check the current limits in your Groq console.

## 6. Operate or stop the trial

From `~/dinebridge` on EC2, inspect logs with `sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml logs --tail=100 api worker backup web`. To deploy code changes, commit and push on your Mac, then run these commands on EC2. For a private repository, prefix `git pull` with the same `GIT_SSH_COMMAND` used for cloning. Run migrations from the newly built image before starting the updated API. If this deployment was created before the phase 2 release (its `deploy/aws.env` has no `WORKER_DB_PASSWORD`), do not use the commands below for that one update; follow "Upgrading an existing deployment to the phase 2 release" in [deployment.md](deployment.md) instead. That procedure requires the phase 1 upgrade to be finished first. Likewise, for the one update that brings a phase 2 deployment to the phase 3 release (the checkout gains `db/migrations/015_visit_gate_and_states.sql`), follow "Upgrading an existing deployment to the phase 3 release" in [deployment.md](deployment.md): it uses the same commands, but takes a dump first and applies the migrations and starts the new code in one step.

```sh
cd ~/dinebridge
git pull --ff-only origin main
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml build
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python db/migrate.py
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml up -d
sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml ps
```

A password reset link for a locked-out owner, like every other `manage.py` command, also goes through `ops`: `sudo docker compose --env-file deploy/aws.env -f compose.aws.yaml run --rm ops python manage.py staff_reset_link --email you@example.com`.

The `backup` service dumps the database when it starts and then once a day into the `backup_data` volume and restore-checks every dump; set `BACKUP_S3_URI` in `deploy/aws.env` so a copy also leaves the instance (see "Backups and restore" in [deployment.md](deployment.md)). The `media_data` volume holds uploaded menu photos only while `MEDIA_STORAGE=local`, and nothing backs it up: switch to `MEDIA_STORAGE=s3` (see [deployment.md](deployment.md)) before real service. `docker compose down --volumes` deletes the database, the photos and the local dumps.

Before stopping or terminating the instance, export the database to a separate safe location. EC2 termination removes the instance; an EBS root volume can also be deleted according to its delete-on-termination setting. Stop/termination and the associated disk, public IP, and Elastic IP have different billing behavior. Review the EC2 and Billing consoles when you finish the trial. This single-node setup has daily restore-checked backups and a readiness URL, but no high availability: if the instance stops, service stops until it is started again. Real-time updates through Caddy have so far been checked only with `curl` on a local stack, not in a browser on EC2.
