"""One-off job: make sure the Qdrant collection, its indexes and alias exist (VD3).

    python -m app.vectorstore.bootstrap

Run by the ``vector-init`` service in Docker Compose before the API starts,
like ``migrate`` for Postgres. Safe to run again.
"""

import asyncio

import structlog

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.vectorstore.qdrant import create_client, ensure_collection


async def _run() -> None:
    settings = get_settings()
    configure_logging(settings)
    client = create_client(settings)
    try:
        result = await ensure_collection(client, settings.vector_store)
    finally:
        await client.close()
    structlog.get_logger(__name__).info(
        "vectorstore.ready",
        alias=settings.vector_store.alias,
        collection=settings.vector_store.collection,
        alias_target=result.alias_target,
        created_collection=result.created_collection,
        created_alias=result.created_alias,
    )


def main() -> None:
    asyncio.run(_run())


if __name__ == "__main__":
    main()
