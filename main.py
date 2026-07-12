"""Root entrypoint so deploy scanners and `uvicorn main:app` find the app.

The application itself lives in ``tinytown/main.py``; this module just re-exports
it from the conventional top-level location that most hosts probe by default.
"""

from tinytown.main import app

__all__ = ["app"]
