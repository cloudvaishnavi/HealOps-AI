
import os
from pathlib import Path

import uvicorn
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent

load_dotenv(ROOT / ".env")


def main():

    api_key = os.getenv("HEALOPS_API_KEY", "")

    if len(api_key) < 32:

        raise SystemExit(
            "API key missing. "
            "Run python generate_api_key.py first."
        )

    host = os.getenv(
        "HEALOPS_HOST", "127.0.0.1"
    )

    port = int(
        os.getenv("HEALOPS_PORT", "8001")
    )

    print("=" * 60)
    print("HEALOPS UNIFIED INTELLIGENCE ENGINE")
    print("=" * 60)

    print("Intelligence components: 6")
    print("Authentication: ENABLED")
    print("Recovery execution: DISABLED")
    print(f"Server: http://{host}:{port}")

    uvicorn.run(
        "api.main:app",
        host=host,
        port=port,
        workers=1,
        reload=False
    )


if __name__ == "__main__":
    main()
