"""``python -m app.worker extract`` · ``embed`` · ``sweep``

Bad settings or a missing key stop the worker here, before it takes a job.
"""

import argparse
import sys
from collections.abc import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.worker")
    parser.add_argument("stage", choices=["extract", "embed", "sweep"], help="which work it does")
    args = parser.parse_args(argv)

    # Imported here: the PDF reader's child process imports this module again and
    # must not load Celery and the whole app each time.
    from app.core.config import get_settings
    from app.core.logging import configure_logging
    from app.ingestion.embedding import EmbeddingError
    from app.ingestion.job_runner import EMBED, EXTRACT
    from app.worker.runtime import run_sweeper, run_worker

    settings = get_settings()
    configure_logging(settings)
    if args.stage == "sweep":
        return run_sweeper(settings)
    try:
        return run_worker(EXTRACT if args.stage == "extract" else EMBED, settings)
    except EmbeddingError as error:
        print(f"error: {error.code}: {error.message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
