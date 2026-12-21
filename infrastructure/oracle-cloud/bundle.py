# Run in the DineBridge checkout on your Mac. No OCI API access.
import argparse
import json
import os
import re
import secrets
import subprocess
import tempfile
from pathlib import Path

parser = argparse.ArgumentParser(
    description="Prepare private DineBridge demo bundles from committed HEAD."
)
parser.add_argument("--machines", type=int, choices=[2, 3, 4], required=True)
parser.add_argument("--domain", required=True)
parser.add_argument("--output", type=Path, default=Path.home() / "DineBridge-OCI")
args = parser.parse_args()
os.umask(0o077)
n = args.machines
domain = args.domain.lower()
if (
    len(domain) > 253
    or domain.endswith(".example.com")
    or domain == "example.com"
    or not re.fullmatch(
        r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", domain
    )
):
    parser.error("Enter your own fully qualified DNS name.")
base = args.output.resolve()
repo = Path(__file__).resolve().parents[2]
if base == repo or repo in base.parents:
    parser.error("Choose a private directory outside the repository.")
os.chdir(repo)
base.mkdir(mode=0o700, exist_ok=False)


def run(*args, **kw):
    return subprocess.check_output(args, **kw)


def secret():
    return secrets.token_hex(32)


commit = run("git", "rev-parse", "HEAD").decode().strip()
(base / "revision").write_text(commit + "\n")
src = [
    "Dockerfile",
    ".dockerignore",
    "requirements.txt",
    "manage.py",
    "apps",
    "database",
    "frontend",
    "deploy/backup",
    "compose.aws.yaml",
]
with tempfile.TemporaryDirectory() as temp:
    archive = run("git", "archive", commit, *src)
    subprocess.run(["tar", "-xf", "-", "-C", temp], input=archive, check=True)
    model = json.loads(
        run(
            "docker",
            "compose",
            "-f",
            "compose.aws.yaml",
            "config",
            "--no-interpolate",
            "--no-normalize",
            "--no-path-resolution",
            "--format",
            "json",
            cwd=temp,
        )
    )
s = model["services"]
dbip = "10.42.1.10"
cacheip = "10.42.1.20" if n >= 3 else dbip
password = secret()
redis = s["redis"]
redis["command"] = ["redis-server", "/etc/dine-redis.conf"]
redis["volumes"] = ["./redis.conf:/etc/dine-redis.conf:ro"]
redis["ports"] = [cacheip + ":6379:6379"]
redis["healthcheck"]["test"] = [
    "CMD-SHELL",
    'REDISCLI_AUTH=$$(tail -1 /etc/dine-redis.conf | cut -d" " -f2) redis-cli ping | grep -qx PONG',
]
s["db"]["ports"] = [dbip + ":5432:5432"]
for name in ["api", "ops", "worker"]:
    service = s[name]
    service.pop("depends_on", None)
    service["environment"].update(
        POSTGRES_HOST=dbip,
        REDIS_URL="redis://:${REDIS_PASSWORD}@" + cacheip + ":6379/0",
    )
    service["image"] = "dinebridge-app:" + commit[:12]
values = dict(
    APP_DOMAIN=domain,
    POSTGRES_PASSWORD=secret(),
    DJANGO_SECRET_KEY=secret(),
    QR_SIGNING_KEY=secret(),
    APP_DB_PASSWORD=secret(),
    WORKER_DB_PASSWORD=secret(),
    REDIS_PASSWORD=password,
    REPORTS_ENABLED="1",
    GAMES_ENABLED="1",
    WEB_CONCURRENCY="2",
    BACKUP_KEEP_DAYS="7",
)
hosts = {"app": ["api", "web", "ops"], "data": ["db", "backup"]}
hosts.setdefault("cache" if n >= 3 else "data", []).append("redis")
hosts.setdefault("jobs" if n == 4 else "app", []).append("worker")
for host, names in hosts.items():
    folder = base / host
    folder.mkdir(mode=0o700)
    files = []
    if host in ("app", "jobs"):
        files = [name for name in src[:-1] if name not in ("frontend", "deploy/backup")]
        if host == "app":
            files.append("frontend")
    elif host == "data":
        files = ["deploy/backup"]
    if files:
        subprocess.run(
            ["tar", "-xf", "-", "-C", str(folder)],
            input=run("git", "archive", commit, *files),
            check=True,
        )
    services = {key: s[key] for key in names}
    volumes = {
        v["source"]: {}
        for service in services.values()
        for v in service.get("volumes", [])
        if isinstance(v, dict) and v.get("type") == "volume"
    }
    config = dict(services=services)
    if volumes:
        config["volumes"] = volumes
    (folder / "compose.yaml").write_text(json.dumps(config, indent=2) + "\n")
    keys = {
        "app": list(values),
        "data": ["POSTGRES_PASSWORD", "BACKUP_KEEP_DAYS"],
        "cache": [],
        "jobs": ["WORKER_DB_PASSWORD", "REDIS_PASSWORD"],
    }[host]
    (folder / ".env").write_text("".join(k + "=" + values[k] + "\n" for k in keys))
    if "redis" in names:
        conf = folder / "redis.conf"
        conf.write_text(
            'save ""\nappendonly no\nmaxmemory 128mb\n'
            "maxmemory-policy allkeys-lru\nrequirepass " + password + "\n"
        )
        # Redis runs as a separate UID. The parent folder stays private.
        conf.chmod(0o644)
    subprocess.run(
        ["docker", "compose", "--profile", "ops", "config", "--quiet"],
        cwd=folder,
        check=True,
    )
    print(host, "OK", ", ".join(names))
print("Private bundles ready for", commit[:12])
