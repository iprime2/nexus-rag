# Development

How to run and check NexusRAG while changing it. To try it out, follow the [README](../README.md) instead.

You need [uv](https://docs.astral.sh/uv/) (it installs the right Python version) and Docker with Compose 2.24 or newer.

The repository has two parts: `backend/` (Python: API, workers, command line, tests) and `docs/`. The admin panel will go into `web/`. Docker commands work from any folder in the project; **`uv` commands need the `backend` folder:**

```bash
cd backend
```

Documents name code by its path inside `backend/`, for example `app/cli.py`.

## Set up

```bash
uv sync
```

```bash
uv run pre-commit install
```

The settings file stays next to `docker-compose.yml`, one level up:

```bash
cp ../.env.example ../.env
```

The example settings use fake vectors and a fake model: no key, no cost, and no useful answers.

## Run the API without a container

```bash
docker compose up -d postgres redis qdrant object-store migrate storage-init vector-init
```

```bash
uv run uvicorn app.main:create_app --factory --reload
```

Uploads are only accepted, not processed, until the two workers run, each in its own terminal:

```bash
uv run python -m app.worker extract
```

```bash
uv run python -m app.worker embed
```

<http://localhost:8000/health/live> says that the process runs, <http://localhost:8000/health/ready> says whether everything it needs is reachable.

## The command line

```bash
uv run python -m app.cli --help
```

In containers, write `docker compose exec api` instead of `uv run`.

## Checks

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest --cov
```

The integration tests need the four services (`docker compose up -d postgres redis qdrant object-store`) and a `.env` file:

```bash
uv run pytest -m integration
```

GitHub runs both, and then starts the whole stack and uploads a file ([workflow](../.github/workflows/ci.yml)).

## Database changes

```bash
uv run alembic upgrade head
```

In Docker Compose the one-off service `migrate` does this before the API starts.

## The containers

| Service | Local address | Purpose |
|---|---|---|
| `api` | <http://localhost:8000> | The HTTP API |
| `worker-extract` | | Reads uploaded files and cuts them into passages |
| `worker-embed` | | Gets the vectors and makes documents searchable |
| `sweeper` | | Every minute: moves stuck jobs on |
| `postgres` | `localhost:5432` (user and database `nexus`) | Customers, documents, passages, jobs |
| `redis` | `localhost:6379` | The line of waiting job numbers |
| `qdrant` | <http://localhost:6333/dashboard> | Vectors |
| `object-store` | <http://localhost:8333> | Original files (SeaweedFS, speaks the S3 protocol) |

More workers: `docker compose up -d --scale worker-extract=3`. All ports are open to this machine only. The passwords in `docker-compose.yml` are for local use; override them from your shell, for example `POSTGRES_PASSWORD=… docker compose up -d`.
