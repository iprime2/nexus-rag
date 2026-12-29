# NexusRAG

[![CI](https://github.com/iprime2/nexus-rag/actions/workflows/ci.yml/badge.svg)](https://github.com/iprime2/nexus-rag/actions/workflows/ci.yml)

**Ask questions about your documents. Get answers that name the page they come from.**

SkyBridge Regional, a fictional airline, has hundreds of FAA maintenance guides. A technician needs one sentence from them, and needs to know that the guide is still valid. A normal chatbot answers without a source, or from a cancelled guide. NexusRAG:

- **cites the page** for its answers, and says so when the documents don't contain the answer;
- **leaves out cancelled guides**, once a person has marked them as cancelled;
- **keeps customers apart:** the program enforces it, not the AI model;
- **doesn't forget an accepted file** when a worker crashes: another worker takes over. After three failed tries, the file is set aside for a person.

It is a backend with an HTTP API and a command line, built and measured with real, public FAA documents ([the scenario](docs/customer-scenario.md)).

> **Status, December 2026:** it runs on one machine with one command. It isn't in the cloud yet, and there is no load test yet. See [Not built yet](#not-built-yet).

## How it works

```mermaid
flowchart TB
    client(["Technician's program<br/>for example curl"])

    subgraph nexus ["NexusRAG"]
        api["API<br/>Python, FastAPI"]
        worker_extract["Extract worker<br/>Python, Celery"]
        worker_embed["Embed worker<br/>Python, Celery"]
        sweeper["Sweeper<br/>Python"]
        redis[["Redis<br/>line of waiting job numbers"]]
        postgres[("PostgreSQL<br/>customers, documents,<br/>passages, jobs")]
        object_store[("Object storage<br/>original files")]
        qdrant[("Qdrant<br/>vectors")]
    end

    openai["OpenAI<br/>text to vectors"]
    llm["Gemini<br/>writes the answer"]
    langfuse["Langfuse, optional<br/>record of each answer"]

    client -->|"uploads a file, asks a question"| api
    api -->|"saves the file"| object_store
    api -->|"saves document and job,<br/>reads passages"| postgres
    api -->|"sends the job number"| redis
    api -->|"turns the question<br/>into a vector"| openai
    api -->|"finds similar passages"| qdrant
    api -->|"sends question<br/>and passages"| llm
    api -.->|"sends traces"| langfuse

    redis -->|"job to read"| worker_extract
    worker_extract -->|"reads the file"| object_store
    worker_extract -->|"saves the passages"| postgres
    worker_extract -->|"sends the next step"| redis

    redis -->|"job to embed"| worker_embed
    worker_embed -->|"reads passages,<br/>finishes the job"| postgres
    worker_embed -->|"turns passages<br/>into vectors"| openai
    worker_embed -->|"saves the vectors"| qdrant

    sweeper -->|"looks for stuck jobs<br/>every minute"| postgres
    sweeper -->|"sends them again"| redis
```

The command line for administrators isn't drawn: it works on the same stores directly, without the API.

**An upload** gets a job number as soon as the file is saved; the workers do the slow part. **A question** becomes a vector (a list of numbers that stands for its meaning). Qdrant finds the most similar passages of this customer, PostgreSQL drops everything that isn't valid any more, and the model answers from what is left. If nothing is similar enough, the model isn't asked.

The model can be exchanged: Gemini, OpenAI, Anthropic, DeepSeek, or a server that speaks OpenAI's protocol, with up to two backups.

## Results

Measured in December 2026 with five FAA guides and 20 questions, on one machine, one question at a time.

| Question | Result | Evidence |
|---|---|---|
| Is the answer right? | 13 correct, 1 partly, 2 wrong, of the 16 questions the guides can answer | [Grades](backend/eval/reports/2026-12-25-cancelled-guides-out-grades.md) |
| Does the search find the sentence with the answer? | 13 of 16, among the first five passages | [Report](backend/eval/reports/2026-12-26-sentence-scores.md) |
| Does the answer cite a page that holds the answer? | 14 of 14 given answers | [Report](backend/eval/reports/2026-12-26-sentence-scores.md) |
| Does it refuse when the documents don't know? | 4 of 4. It also refused 2 of the 16 it should have answered | [Report](backend/eval/reports/2026-12-26-sentence-scores.md) |
| Does it stay away from cancelled guides? | 4 of 4 answers about a replaced guide | [Report](backend/eval/reports/2026-12-26-sentence-scores.md) |
| How long does an answer take? | Half within 0.8 s, 95% within 1.4 s | [Report](backend/eval/reports/2026-12-26-sentence-scores.md) |
| Does a crash lose a file? | Not in our two tests: a worker killed in the middle of a job, and Redis losing 5 waiting jobs. All were finished | [Test](backend/tests/integration/test_worker_crashes.py) |
| Can customer B see customer A's documents? | Not in our tests of the search and of the answers | [Search test](backend/tests/integration/test_qdrant_store.py), [answer test](backend/tests/integration/test_query_api.py) |

**Read these numbers with care.** The set is small. An AI model wrote the questions and proposed the grades, and a person checked both, so real questions can be harder. The settings were chosen with the same 20 questions; ten more are kept aside for a final check that hasn't been run.

## Try it

You need [Docker](https://docs.docker.com/get-docker/) with Compose 2.24 or newer, `curl`, and two API keys: [OpenAI](https://platform.openai.com/api-keys) (paid) and [Gemini](https://aistudio.google.com/apikey). The text of your documents and questions is sent to both companies. The commands are for macOS and Linux; on Windows, use WSL.

**1. Get the code and a settings file.**

```bash
git clone https://github.com/iprime2/nexus-rag.git && cd nexus-rag && cp .env.example .env
```

**2. Open `.env` and change these five lines.** Without them the program starts with stand-ins that find nothing; its answers then say `"degraded": ["fake_embeddings", "fake_llm"]`.

```ini
NEXUS_EMBEDDING_PROVIDER=openai
NEXUS_OPENAI_API_KEY=<your OpenAI key>
NEXUS_LLM_PROVIDER=gemini
NEXUS_LLM_MODEL=gemini-3.5-flash-lite
NEXUS_GEMINI_API_KEY=<your Gemini key>
```

**3. Start everything.** The first time takes a few minutes.

```bash
docker compose up -d --build --wait
```

**4. Create a customer and its API key.** The second command puts the key straight into `NEXUS_API_KEY` and prints nothing. It stays in this terminal window; for a new window, create a new key.

```bash
docker compose exec api python -m app.cli create-tenant --slug skybridge --name "SkyBridge Regional"
```

```bash
export NEXUS_API_KEY=$(docker compose exec -T api python -m app.cli create-api-key --tenant skybridge --name try-it | sed -n 's/^api key: *//p')
```

**5. Upload a guide.** Download [AC 43-9D, Maintenance Records](https://www.faa.gov/documentLibrary/media/Advisory_Circular/AC_43-9D.pdf) in your browser and save it in this folder.

```bash
curl -H "Authorization: ApiKey $NEXUS_API_KEY" -F "file=@AC_43-9D.pdf;type=application/pdf" http://localhost:8000/v1/documents
```

The answer contains a job with an `id`. Ask for it until its `status` is `COMPLETED`, a few seconds for this guide.

```bash
curl -H "Authorization: ApiKey $NEXUS_API_KEY" http://localhost:8000/v1/jobs/<job id>
```

**6. Ask.**

```bash
python3 backend/scripts/ask.py "What must a maintenance record entry contain?"
```

You see the answer, its sources with the pages, and the details; `--json` prints the unchanged reply. All addresses are described at <http://localhost:8000/docs>.

**If it doesn't work:**

| You see | Do this |
|---|---|
| A question answers "Set NEXUS_…" | That line is missing in `.env`. Add it and repeat step 3 |
| A job never gets `COMPLETED` | `docker compose logs --tail 20 worker-embed` names the reason, often a missing OpenAI key. Correct `.env` and repeat step 3; the file continues by itself |
| A job ends as `DEAD_LETTER`, for example because OpenAI refused the key | Correct `.env`, repeat step 3, then `docker compose exec api python -m app.cli retry-job <job id>` |
| `"degraded": ["fake_embeddings", …]` | The program still runs with stand-ins. Check the five lines of step 2 and repeat step 3 |

**Stop:** `docker compose down` keeps the data, `docker compose down -v` deletes it. If a port is taken, choose another one, for example `POSTGRES_PORT=5433 docker compose up -d`.

## Not built yet

| What | When |
|---|---|
| Admin panel in the browser: upload, cancel, see waiting files, ask ([decision](docs/adr/0017-admin-panel-backend-and-web-folders.md)) | next |
| Metrics for monitoring | by 24 January 2027 |
| Running on AWS over HTTPS | by 31 January 2027 |
| Load test. Until then we make no promise about many users or many documents | March 2027 |
| Search by exact words next to search by meaning, if measuring shows that it helps | March 2027 |
| Deleting a document | March 2027 |
| Permissions inside one company: today every key of a customer sees all of its documents | no date |
| Tested backups | no date |
| Scanned PDFs, Word and web pages: only PDF with text, and TXT, are accepted | no date |

The plan and its reasons: [ADR-0015](docs/adr/0015-roadmap-aligned-local-and-public-v1.md).

## Read more

| | |
|---|---|
| [Demo](docs/demo-script.md) | Five minutes with two real guides, and a [saved run](docs/demo-saved-run.md) |
| [Handover](docs/handover.md) | Running it day by day: what you see, what to do, what it can't do, and a plan for the first weeks |
| [System design](docs/system-design.md) | Main decisions, failures, security |
| [Decisions](docs/adr/) | One page per decision, with the alternatives |
| [Background workers](docs/specs/h2-background-workers.md) | What happens when a worker, Redis or OpenAI fails |
| [API](docs/api-specification.md) | Requests, answers, errors |
| [Test summary](docs/test-summary.md) | What is tested, sorted by risk, and what isn't |
| [How quality is measured](docs/evaluation-plan.md) | The questions, the scores and their limits |
| [Development](docs/development.md) | Run it without Docker, tests, checks |
| [Project status](docs/PROJECT_STATUS.md) | What was done when |
