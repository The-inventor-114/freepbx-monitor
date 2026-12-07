import os

import uvicorn

from backend.app import create_app

if __name__ == "__main__":
    uvicorn.run(create_app(os.environ.get("PANEL_INGEST_TOKEN", "")),
                host="127.0.0.1", port=8765, access_log=False, proxy_headers=False)
