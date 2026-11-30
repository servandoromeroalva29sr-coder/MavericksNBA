# -*- coding: utf-8 -*-
"""Start the MAVERICKS local web dashboard."""

from __future__ import annotations

import logging
import os
import sys

from config import APP_NAME, APP_VERSION, LOG_PATH
from web_app import serve


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        handlers=[
            logging.FileHandler(LOG_PATH, encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )
    logging.getLogger("mavericks").info("Iniciando %s v%s", APP_NAME, APP_VERSION)
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8765"))
    open_browser = os.environ.get("MAVERICKS_NO_BROWSER") != "1" and host in ("127.0.0.1", "localhost")
    try:
        serve(host=host, port=port, open_browser=open_browser)
        return 0
    except OSError as exc:
        logging.getLogger("mavericks").error("No se pudo iniciar el servidor local: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
