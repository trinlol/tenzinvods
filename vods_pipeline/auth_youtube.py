"""One-time headless SSH-tunneled YouTube OAuth2 setup CLI.

Usage on Raspberry Pi 5 over SSH port forwarding:
    ssh -L 8080:localhost:8080 pi5
    docker compose run --rm -p 127.0.0.1:8080:8080 vods-worker \\
        python -m vods_pipeline.auth_youtube
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from vods_common import Settings
from vods_pipeline.youtube_client import YOUTUBE_SCOPES, persist_credentials


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    settings = Settings.from_env()
    parser = argparse.ArgumentParser(
        description="Authorize vods-worker with YouTube Data API v3 via SSH-tunneled OAuth2."
    )
    parser.add_argument(
        "--client-secrets",
        default=os.environ.get(
            "YOUTUBE_CLIENT_SECRETS", str(settings.client_secrets_path)
        ),
        help="Path to Google Cloud Desktop App client_secrets.json.",
    )
    parser.add_argument(
        "--token-path",
        default=os.environ.get("YOUTUBE_TOKEN_PATH", str(settings.token_path)),
        help="Destination path for persisted OAuth token.json.",
    )
    parser.add_argument(
        "--host",
        default="0.0.0.0",
        help="Bind host for the temporary OAuth callback server (default: 0.0.0.0).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8080,
        help="Local callback port (forward with `ssh -L 8080:localhost:8080 pi5`).",
    )
    return parser.parse_args(argv)


def run_auth_flow(
    client_secrets_path: Path,
    token_path: Path,
    *,
    host: str = "0.0.0.0",
    port: int = 8080,
) -> Path:
    """Execute InstalledAppFlow headless local server and persist token.json."""
    client_secrets_path = Path(client_secrets_path)
    token_path = Path(token_path)

    if not client_secrets_path.exists():
        raise FileNotFoundError(
            f"client_secrets.json not found at {client_secrets_path}. "
            "Download a Desktop App OAuth client from Google Cloud Console first."
        )

    from google_auth_oauthlib.flow import InstalledAppFlow

    print(
        f"Starting headless YouTube OAuth callback server on {host}:{port}.\n"
        f"Ensure SSH port forwarding is active: ssh -L {port}:localhost:{port} pi5\n"
        "Open the authorization URL below in your local browser:\n",
        flush=True,
    )

    flow = InstalledAppFlow.from_client_secrets_file(
        str(client_secrets_path), YOUTUBE_SCOPES
    )
    creds = flow.run_local_server(
        host="localhost",
        bind_addr=host,
        port=port,
        open_browser=False,
        access_type="offline",
        prompt="consent",
    )
    persist_credentials(creds, token_path)
    print(f"\nSaved YouTube OAuth token to {token_path}", flush=True)
    return token_path


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        run_auth_flow(
            Path(args.client_secrets),
            Path(args.token_path),
            host=args.host,
            port=args.port,
        )
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
