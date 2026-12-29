# Saved run of the demo

For the case that the live demo fails ([script](demo-script.md)).

**This is a real run, not a mock-up:** made on 2026-12-29 from an empty start, with the commands of the script, OpenAI's `text-embedding-3-small` for the search and Google's `gemini-3.5-flash-lite` for the answers. The outputs are copied unchanged; only a log line of the cancel command is left out. The wording of an answer changes from run to run.

## 1. An answer you can check

```text
$ ask "The altimeter and transponder on my plane were just tested. How long do I keep the paperwork?"

Entries for work records done per 14 CFR § 43.9 (or work done in accordance with sections 91.411 and 91.413) will be retained for 24 months or until the work is repeated or superseded [S2][S3][S4].
   -> AC_43-9D page 10 to 11
   -> AC_43-9D page 3 to 4
   -> AC43-9C page 1 to 2
```

AC 43-9D, page 3, section 8.2:

> Entries for work records done per 14 CFR § 43.9 will be retained for 24 months or until the work is repeated or superseded.

## 2. It says when it doesn't know

```text
$ ask "What tire pressure should I use on the main wheels of a Boeing 737?"

The available documents don't contain enough information to answer this question.
```

## 3. The old rule

Both guides are in use.

```text
$ ask "I keep separate logbooks for the airframe, engine and propeller. Where does the annual inspection get written up?"

When separate records are maintained for the airframe, powerplants, and propellers, the annual inspection is only required to be entered into the airframe record [S4].
   -> AC43-9C page 6 to 7
```

AC 43-9C (1998), page 7:

> If the owner maintains separate records for the airframe, powerplants, and propellers, the entry for the 100-hour inspection is entered in each, while the annual inspection is only required to be entered into the airframe record.

## 4. Quality cancels the old guide

```text
$ docker compose exec api python -m app.cli list-documents --tenant demo

01a2c122-2d36-77c2-bb75-3c622514a5ed  2026-12-29  used for answers  AC_43-9D
01a2c122-2bc4-7045-a941-98f3e4023b25  2026-12-29  used for answers  AC43-9C
```

```text
$ docker compose exec api python -m app.cli cancel-document <number of AC43-9C> --tenant demo

cancelled document 01a2c122-2bc4-7045-a941-98f3e4023b25
```

## 5. The same question again

```text
$ ask "I keep separate logbooks for the airframe, engine and propeller. Where does the annual inspection get written up?"

An inspection for a 100-hour or annual record entry may be entered in the airframe record as the aircraft is being inspected or may be entered in each individual record for the airframe, engine, and propeller as each is being inspected [S2].
   -> AC_43-9D page 7 to 9
```

AC 43-9D, page 8, section 13.4:

> Therefore, an inspection for a 100-hour or annual record entry may be entered in the airframe record as the aircraft is being inspected or may be entered in each individual record for the airframe, engine, and propeller as each is being inspected.
