"""``python -m tinytown`` / ``tinytown`` — launch the web server."""

from __future__ import annotations

import os


def main() -> None:
    import uvicorn

    host = os.environ.get("TINYTOWN_HOST", "127.0.0.1")
    port = int(os.environ.get("TINYTOWN_PORT", "8000"))
    print(f"\n  tinytown running at http://{host}:{port}\n")
    uvicorn.run("tinytown.main:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
