# Demo script: five minutes

One story: **a guide was replaced, and the old rule is still around.** The company in the story, SkyBridge Regional, is [fictional](customer-scenario.md). The guides are real FAA documents.

Quoted lines are what to say. Say them in your own words.

## Before the demo (15 minutes)

1. Save two guides in the project folder: [AC 43-9C](https://www.faa.gov/documentLibrary/media/Advisory_Circular/AC43-9C.pdf) (old, from 1998) and [AC 43-9D](https://www.faa.gov/documentLibrary/media/Advisory_Circular/AC_43-9D.pdf) (current).
2. Start the program:

```bash
docker compose up -d --wait
```

3. Create a customer only for the demo, and a key. The second command prints nothing; the key goes straight into `NEXUS_API_KEY`:

```bash
docker compose exec api python -m app.cli create-tenant --slug demo --name Demo
```
```bash
export NEXUS_API_KEY=$(docker compose exec -T api python -m app.cli create-api-key --tenant demo --name demo | sed -n 's/^api key: *//p')
```

4. Upload both guides:

```bash
curl -H "Authorization: ApiKey $NEXUS_API_KEY" -F "file=@AC43-9C.pdf;type=application/pdf" http://localhost:8000/v1/documents
```
```bash
curl -H "Authorization: ApiKey $NEXUS_API_KEY" -F "file=@AC_43-9D.pdf;type=application/pdf" http://localhost:8000/v1/documents
```

5. Wait until both say `used for answers`:

```bash
docker compose exec api python -m app.cli list-documents --tenant demo
```

6. Paste this helper into the same window. It asks a question and prints only the answer and its sources:

```bash
ask() {
  curl -sS -H "Authorization: ApiKey $NEXUS_API_KEY" -H "Content-Type: application/json" -d "{\"question\": \"$1\"}" http://localhost:8000/v1/query |
    docker compose exec -T api python -c 'import json, sys
r = json.load(sys.stdin)
print("\n" + r.get("answer", str(r.get("code")) + ": " + str(r.get("detail"))))
for c in r.get("citations", []): print("   ->", c["title"], "page", " to ".join(map(str, c["pages"])))'
}
```

7. Open in tabs, **from your disk, so that they also work without internet:** AC 43-9D at page 3, AC 43-9D at page 8, AC 43-9C at page 7, the [saved run](demo-saved-run.md), and the README at "Not built yet".
8. Ask one test question. Then `clear`, large font, notifications off. The operator commands take some seconds each: talk while they run.

**After a rehearsal,** put the old guide back, or step 4 of the demo has nothing to show:

```bash
docker compose exec api python -m app.cli restore-document <number of AC43-9C> --tenant demo
```

## The demo

### 1. The problem (45 seconds)
Show nothing yet.

> "A technician in a hangar needs one rule from hundreds of long FAA guides. A chatbot answers quickly, but Quality can't accept an answer without a source. And guides get replaced: whoever works by the old one can get a finding in an audit. NexusRAG answers only from the company's own guides, and names the page."

### 2. An answer you can check (60 seconds)
```bash
ask "The altimeter and transponder on my plane were just tested. How long do I keep the paperwork?"
```
It may name more than one source, also the old guide. Show AC 43-9D, **page 3**, section 8.2: *"will be retained for 24 months or until the work is repeated or superseded"*.

> "24 months. I don't ask you to believe it: here is the page. The technician's words, 'paperwork' and 'plane', aren't in that sentence. It searches by meaning."

### 3. It says when it doesn't know (30 seconds)
```bash
ask "What tire pressure should I use on the main wheels of a Boeing 737?"
```
> "These guides don't say. A guess could be dangerous here, so it refuses. In our small test it refused all 4 questions that the guides can't answer. The price: it also refused 2 of 16 that it should have answered."

### 4. The old rule (100 seconds)
```bash
ask "I keep separate logbooks for the airframe, engine and propeller. Where does the annual inspection get written up?"
```
Show AC 43-9C, **page 7**.

> "Only in the airframe record, it says, and there is the page. A correct source, and still the wrong rule: this guide was replaced. I left it in on purpose. Now Quality cancels it."

```bash
docker compose exec api python -m app.cli list-documents --tenant demo
```
```bash
docker compose exec api python -m app.cli cancel-document <number of AC43-9C> --tenant demo
```
Ask the same question again (arrow up). Show AC 43-9D, **page 8**, section 13.4.

> "Now either way is allowed: in the airframe record, or in each logbook. Same question, other rule. The program can't know by itself that a guide was replaced. A person decides it, and from then on the old guide isn't used."

### 5. What isn't built (45 seconds)
Show "Not built yet" in the README.

> "It runs on my laptop. There is no monitoring, no tested backup and no load test yet, so I promise nothing about hundreds of users. Next comes a small pilot: three to five technicians, their own questions, graded by Quality. We go on only if at least 9 of 10 given answers are right."

> "What would you like to ask it?"

Their question should be about maintenance records: only these two guides are loaded. A refusal is a good answer too.

## If something fails

Say one sentence, and go on. Don't repair anything in front of people.

| You see | Say | Do |
|---|---|---|
| `EMBEDDING_UNAVAILABLE`: no internet | "It needs two outside services, and the connection is gone. Here is the same run, saved." | [Saved run](demo-saved-run.md) |
| `LLM_UNAVAILABLE` | "The answer model is busy." | Wait a minute while you show the PDF page. Google's free plan allows only 15 questions a minute. Still failing: saved run |
| Another answer than in the script | "The wording changes every time. The page decides." | Open the cited page and compare |
| Nothing starts | "I'll show you a real run from the day I recorded it." | Saved run |

## Questions people ask

| Question | Honest answer |
|---|---|
| How often is it right? | 13 of the 14 answers it gave were right, 1 partly. 16 answerable questions, five guides: a small test |
| Can another customer see our guides? | Not in our tests. The customer is part of every search, and comes from the key, not from the question |
| Does our text leave the company? | Yes: the passages go to OpenAI and Google. That must be agreed before a pilot |
| Why not just use a chatbot? | It doesn't know which of your guides is valid, and Quality can't cancel one |
| How many people can use it? | Not measured yet. The load test is planned for March 2027 |

The evidence: [results](../README.md#results), [test summary](test-summary.md).
