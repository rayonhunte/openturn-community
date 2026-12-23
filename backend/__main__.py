"""Local default; container entrypoint must explicitly request 0.0.0.0."""
import os

import uvicorn


def application():
    from .app import create_app
    try:
        return create_app()
    except Exception:
        raise RuntimeError('Runtime initialization failed; verify explicit configuration, database and grants.') from None


if __name__ == "__main__":
    uvicorn.run(application, factory=True, host=os.environ.get("OPENTURN_HOST", "127.0.0.1"),
                port=int(os.environ.get("PORT", "4317")), workers=1, proxy_headers=False,
                access_log=False, timeout_graceful_shutdown=6, timeout_keep_alive=5, limit_concurrency=16)
