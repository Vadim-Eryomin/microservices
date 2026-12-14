"""ASGI entry point for the Identity service."""

import os

from identity.app import create_app
from identity.settings import Settings

app = create_app(Settings.from_env())

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("PORT", "8001")))
