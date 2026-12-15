
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENV_FILE = ROOT / ".env"


def main():

    if ENV_FILE.exists():
        print(".env already exists.")
        print("Existing configuration preserved.")
        return

    api_key = "healops_" + secrets.token_urlsafe(48)

    with ENV_FILE.open("x", encoding="utf-8") as file:

        file.write(
            f"HEALOPS_API_KEY={api_key}\n"
            "HEALOPS_HOST=127.0.0.1\n"
            "HEALOPS_PORT=8001\n"
        )

    try:
        ENV_FILE.chmod(0o600)
    except OSError:
        pass

    print("API key generated successfully.")
    print("Configuration saved in .env")
    print("Keep this file private.")
    print("Do not commit it to GitHub.")


if __name__ == "__main__":
    main()
