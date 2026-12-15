#!/usr/bin/env bash
set -euo pipefail

ENV_FILE="/mnt/storage/projects/vods/.env"

echo "Paste your Backblaze B2 key block (keyID / applicationKey) and press Ctrl+D when done:"
INPUT="$(cat)"

python3 - "$ENV_FILE" "$INPUT" <<'PY'
import base64, json, os, re, sys, urllib.request
from pathlib import Path

env_path = Path(sys.argv[1])
raw = sys.argv[2]

def extract(label: str) -> str:
    m = re.search(rf"{label}\s*:\s*\n?\s*([^\s]+)", raw, re.IGNORECASE)
    return m.group(1).strip() if m else ""

key_id = extract("keyID")
app_key = extract("applicationKey")

if not key_id or not app_key:
    print("ERROR: Could not find both 'keyID:' and 'applicationKey:' in pasted text.", file=sys.stderr)
    sys.exit(1)

# Verify new credentials with Backblaze B2 before updating .env
auth = base64.b64encode(f"{key_id}:{app_key}".encode()).decode()
req = urllib.request.Request(
    "https://api.backblazeb2.com/b2api/v3/b2_authorize_account",
    headers={"Authorization": f"Basic {auth}"},
)
try:
    with urllib.request.urlopen(req, timeout=10) as resp:
        d = json.loads(resp.read().decode())
except Exception as exc:
    print(f"ERROR: Backblaze rejected the new key ({exc}). .env was NOT modified.", file=sys.stderr)
    sys.exit(1)

storage = d.get("apiInfo", {}).get("storageApi", {})
bucket = storage.get("bucketName") or ""
s3_url = (storage.get("s3ApiUrl") or "").rstrip("/")
print(f"Verified B2 key! Bucket: {bucket or '(all)'} | Endpoint: {s3_url}")

lines = [
    ln for ln in env_path.read_text(encoding="utf-8").splitlines()
    if not ln.startswith(("B2_KEY_ID=", "B2_APPLICATION_KEY="))
]
lines.append(f"B2_KEY_ID={key_id}")
lines.append(f"B2_APPLICATION_KEY={app_key}")

tmp = env_path.parent / ".env.tmp"
tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
os.chmod(tmp, 0o600)
os.replace(tmp, env_path)
print("Updated /mnt/storage/projects/vods/.env (chmod 600)")
PY

cd /mnt/storage/projects/vods
docker compose up -d vods-worker
echo "Done! vods-worker restarted with the new Backblaze B2 key."
