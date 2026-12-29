# Handover: running NexusRAG without us

For the team that runs NexusRAG at SkyBridge Regional (our [fictional customer](customer-scenario.md)). You don't need to know how it works inside. Every situation has three parts: **you see this, do this, you know it worked when.**

Not running yet? Start with the [README](../README.md#try-it).

**All commands are typed in the project folder.** `skybridge` is the short name of the customer. The commands use an API key from `NEXUS_API_KEY`. To put a key there without showing it: run this, press Enter, **then** paste the key (nothing appears) and press Enter again.

```bash
read -rs NEXUS_API_KEY && export NEXUS_API_KEY
```

## Every morning, two minutes

| Command | Good | Otherwise |
|---|---|---|
| `docker compose ps` | Eight programs, all `Up` for a long time; `api` is `healthy` | [A program is down](#a-program-is-down) |
| `docker compose exec api python -m app.cli dead-jobs` | `no dead jobs` | [A file was set aside](#a-file-was-set-aside) |

There is no monitoring yet, so nobody is called automatically. This look replaces it.

## The normal week

### A new customer
```bash
docker compose exec api python -m app.cli create-tenant --slug skybridge --name "SkyBridge Regional"
```
```bash
docker compose exec api python -m app.cli create-api-key --tenant skybridge --name hangar-2
```
The key is shown **once**. Give every person or program its own key, with a name you will still understand in a year. Blocking a key blocks everyone who uses it.

**It worked when** this answers with `"tenant_slug":"skybridge"`:
```bash
curl -H "Authorization: ApiKey $NEXUS_API_KEY" http://localhost:8000/v1/me
```

### A new guide
```bash
curl -H "Authorization: ApiKey $NEXUS_API_KEY" -F "file=@AC_43-9D.pdf;type=application/pdf" http://localhost:8000/v1/documents
```
**It worked when** the guide is listed as `used for answers`. A small guide needs a few seconds, a very long one some minutes.
```bash
docker compose exec api python -m app.cli list-documents --tenant skybridge
```
Only PDF with text, and TXT. Keep the original file: it is your backup.

### Asking a question
```bash
python3 backend/scripts/ask.py "How long do I keep the records of a transponder test?"
```
**It worked when** you see `ANSWER`, and under `SOURCES` the title and the pages. `Status: not enough information` means: the guides don't answer it, and it says so instead of guessing.

### A guide was replaced by a new one
**The order matters.** If you cancel first, nobody gets an answer until the new guide is ready.

1. Upload the new guide, as above.
2. Wait until the list says `used for answers` for the **new** guide.
3. Copy the number of the **old** guide from the list, and cancel it:

```bash
docker compose exec api python -m app.cli cancel-document <number of the old guide> --tenant skybridge
```
**It worked when** the list says `cancelled` for the old guide, and a question about the topic names the new guide in `citations`. Between steps 2 and 3, answers can still use both.

### A guide was cancelled by mistake
```bash
docker compose exec api python -m app.cli restore-document <number of the guide> --tenant skybridge
```
**It worked when** the list says `used for answers` again.

### Someone leaves, or a key got into the wrong hands
```bash
docker compose exec api python -m app.cli list-api-keys --tenant skybridge
```
```bash
docker compose exec api python -m app.cli revoke-api-key <number of the key>
```
**It worked when** the list says `revoked`. The key stops working at once. It can't be brought back; create a new one.

## When something is wrong

### A new guide isn't ready
Look at the list first.

| The list says | Meaning | Do this |
|---|---|---|
| `failed` | The file itself is the problem | Ask for the reason (command below). `NO_TEXT_LAYER` means a scanned PDF without text: get another version of the file |
| `not ready yet`, for less than 10 minutes | Probably normal | Wait |
| `not ready yet`, for longer | Something it needs is down, or it was set aside | [A program is down](#a-program-is-down), then [A file was set aside](#a-file-was-set-aside) |

The reason, with the job's `id` from the upload:
```bash
curl -H "Authorization: ApiKey $NEXUS_API_KEY" http://localhost:8000/v1/jobs/<job id>
```
`SERVICE_PROBLEM` means: not the file's fault. **Don't upload it again.** It is saved and is tried again by itself for up to six hours.

### A file was set aside
**You see** a job in this list:
```bash
docker compose exec api python -m app.cli dead-jobs
```

| Reason | Do this first |
|---|---|
| `EMBEDDING_REJECTED` | OpenAI refused the request, usually because of the key or the model's name in `.env`. Correct it, then [restart](#after-a-change-in-env) |
| `EMBEDDING_OUT_OF_CREDIT` | Pay the OpenAI account |
| `EMBEDDING_UNAVAILABLE`, `VECTOR_STORE_UNAVAILABLE`, `STORAGE_UNAVAILABLE` | It was down for more than six hours. Check that it is back |
| `EXTRACTION_FAILED`, `EXTRACTION_TIMEOUT`, `WORKER_LOST` | The file failed three times. Try once more; if it comes back, the file is probably damaged |

Then start it again:
```bash
docker compose exec api python -m app.cli retry-job <job id>
```
**It worked when** the guide is listed as `used for answers`.

### Questions end with an error
The reply holds a code. The log holds the reason, for example `HTTP 429` (too many questions) or `HTTP 401` (key refused):
```bash
docker compose logs --since 1h api | grep answer.failed
```

| Code in the answer | Meaning | Do this |
|---|---|---|
| `EMBEDDING_UNAVAILABLE` | OpenAI can't be reached | Check the internet, then OpenAI's status page. It works again by itself |
| `LLM_UNAVAILABLE` | The answer model can't be reached, or too many questions were asked in one minute | Wait a minute. Google's free plan allows 15 questions a minute **for everyone together**. If it stays: internet, then Google's status page |
| `VECTOR_STORE_UNAVAILABLE` | Our search is down | [A program is down](#a-program-is-down) |
| `EMBEDDING_FAILED`, `LLM_FAILED` | It was reached, but refused or failed. Often a wrong key or model name | If it happens every time: correct `.env`, then [restart](#after-a-change-in-env) |
| `…_NOT_CONFIGURED` | A line is missing in `.env`; the message names it | Correct it, then [restart](#after-a-change-in-env) |
| `Missing or invalid API key` | The customer's key is wrong or blocked | Look at `list-api-keys`; create a new key |

### A program is down
**You see** fewer than eight programs in `docker compose ps`. Or one crashes again and again: it says `Restarting`, or its `Up` time is only some seconds **every time you look**. Read why:
```bash
docker compose logs --tail 20 <name of the program>
```
A line like `EMBEDDING_NOT_CONFIGURED` names what is missing in `.env`. Correct it. Then start everything:
```bash
docker compose up -d --wait
```
**It worked when** this says `"status":"ready"`:
```bash
curl http://localhost:8000/health/ready
```
Files that were waiting continue by themselves, usually within some minutes. After a long failure it can take up to half an hour, because the waits between the tries grow.

### After a change in `.env`
```bash
docker compose up -d --wait
```
The programs read `.env` only when they start. This command restarts exactly those that need it.

### Many answers say "not enough information"
1. Is the right guide in the list as `used for answers`?
2. Ask once with the words that the guide itself uses.
3. Still refused, and the guide has the answer? Write down the question and the page, and give both to Quality. This is a known weakness: in our test, 2 of 16 were refused wrongly.

### An answer is wrong
1. Open the page that it cites. The page counts, not the answer.
2. Is the cited guide cancelled or outdated? Cancel it now, and tell Quality: this is a **stop rule** (below).
3. Otherwise, write down the question, the answer and the page for Quality.

### Someone sees another customer's document
Stop the API at once, then call us. Don't look for the reason first.
```bash
docker compose stop api
```
**It worked when** no question is answered any more. The `docker compose exec api` commands don't work either until the API is started again; nothing is lost.

### Installing a new version
Do it when nobody uploads. Running jobs are finished first, for at most two minutes.
```bash
git pull
```
```bash
docker compose up -d --build --wait
```
**It worked when** `health/ready` says `ready` and one known question gets its usual answer. The data stays. Going back to an older version hasn't been practised.

## What it can't do
Please promise none of this to anybody.

| Missing | Until then |
|---|---|
| **Backups** | Keep every original file, and a list of the cancelled guides. If the disk is lost, you upload them again |
| Monitoring and alarms | The look in the morning |
| Permissions inside a company | Every key sees **all** guides of its customer. Don't upload salaries or contracts |
| Deleting a guide | Cancelled guides aren't used for answers, but their text and file stay stored |
| Privacy on Google's **free** plan | Google may use the texts to improve its products, and people may read them ([terms](https://ai.google.dev/gemini-api/terms)). Use a paid plan before a real company's guides or questions go in |
| Numbers for many users at once | It was never measured |

What was tested, and what wasn't: [test summary](test-summary.md). When the missing parts are planned: [README](../README.md#not-built-yet).

## Who decides what

| Question | Role |
|---|---|
| Is this guide valid, replaced or cancelled? | Quality & Compliance |
| Is this answer right? | Quality & Compliance |
| Who gets a key, and who loses it? | The team that runs NexusRAG, on the word of the person's manager |
| Do we go on, or stop? | Director of Quality & Compliance |
| Who pays OpenAI and Google, and watches the bill? | To be named before the start |

## The first weeks

| Step | Who | What | Go on when |
|---|---|---|---|
| **1. Prepare** | Quality and we | Agree that text goes to OpenAI and Google; a paid Google plan. Choose the guides, upload them, cancel the old ones | Quality has checked `list-documents` line by line |
| **2. Pilot** | 3 to 5 technicians | They ask their own questions, and open the cited page every time | The two scores below are reached |
| **3. Widen** | One line station | The same, without our help | It is still used after two weeks |
| **4. Everyone** | All stations | | |

Don't start step 4 before a load test: nobody knows how many people can use it at once.

**The scores after the pilot,** on at least 40 of the technicians' own questions, graded by Quality:

| Score | Needed | Our own small test (16 questions) |
|---|---|---|
| Of the answers that were given: right | At least 9 of 10 | 13 of 14 |
| Of the questions that the guides can answer: refused | At most 2 of 10 | 2 of 16 |

They are counted separately on purpose. A refusal costs a technician some minutes; a wrong answer can cost more.

**Stop at once,** whatever the scores say, if an answer relies on a cancelled guide, or if a customer sees another customer's document.
