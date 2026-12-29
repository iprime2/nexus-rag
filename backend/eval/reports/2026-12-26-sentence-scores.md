# Evaluation 2026-12-26: sentence-scores

20 questions from the `tuning` set. They were written by an LLM and checked by a person, so the scores can look better than real use.

## Scores

| Score | Result | Better |
|---|---|---|
| Recall@5 by sentence | 0.81 | higher |
| MRR by sentence | 0.63 | higher |
| Recall@5 by page | 0.94 | higher |
| MRR by page | 0.74 | higher |
| Answers that cite a needed page | 14 of 14 (100%) | higher |
| Unanswerable questions refused | 4 of 4 (100%) | higher |
| Answerable questions refused | 2 of 16 (12%) | lower |
| Superseded answers citing no cancelled document | 4 of 4 (100%) | higher |
| Time per question, p50 / p95 | 0.8 s / 1.4 s | lower |

Recall and MRR average over 16 answerable questions. By sentence: a passage held the sentence with the answer, so the model saw it. By page: a passage came from its page. Reports before 2026-12-26 have the page scores only.

## What ran

| Setting | Value |
|---|---|
| code commit | 8e50f4e |
| golden set commit | 395b83f |
| cancelled documents in the search | none |
| chunking | w2/cl100k_base/500-50 |
| top k | 5 |
| score limit | 0.3 |
| context token budget | 6000 |
| embedding model | openai/text-embedding-3-small |
| answer model | gemini/gemini-3.5-flash-lite |
| thinking level | default |
| prompt version | answer-v1 |

## Questions

| Id | Type | Sentence at | Page at | Best score | Result |
|---|---|---|---|---|---|
| q001 | factual | 1 | 1 | 0.467 | cites a needed page |
| q002 | factual | 1 | 1 | 0.463 | cites a needed page |
| q003 | factual | 1 | 1 | 0.588 | cites a needed page |
| q004 | factual | 2 | 2 | 0.660 | cites a needed page |
| q005 | factual | 1 | 1 | 0.586 | cites a needed page |
| q008 | factual | 2 | 1 | 0.479 | cites a needed page |
| q011 | factual | not found | 4 | 0.628 | WRONGLY refused (model) |
| q012 | superseded | 1 | 1 | 0.636 | cites a needed page |
| q013 | superseded | 5 | 3 | 0.572 | cites a needed page |
| q014 | superseded | 2 | 2 | 0.588 | cites a needed page |
| q015 | superseded | 3 | 3 | 0.595 | cites a needed page |
| q018 | exact_term | 1 | 1 | 0.762 | cites a needed page |
| q020 | exact_term | not found | not found | 0.447 | WRONGLY refused (model) |
| q021 | exact_term | not found | 1 | 0.524 | cites a needed page |
| q022 | exact_term | 1 | 1 | 0.671 | cites a needed page |
| q023 | exact_term | 1 | 1 | 0.491 | cites a needed page |
| q025 | unanswerable | - | - | 0.401 | refused (model) |
| q027 | unanswerable | - | - | 0.483 | refused (model) |
| q029 | unanswerable | - | - | 0.482 | refused (model) |
| q030 | unanswerable | - | - | 0.457 | refused (model) |

## Answers, for grading by hand

### q001: How often should I get my torque wrench calibrated?

- **Expected:** At least once a year, or immediately after it has been dropped or abused.
- **Given:** You should calibrate your torque wrench at least once a year, or immediately after it has been abused or dropped [S1][S3].
- **Needed:** AC 43.13-1B CHG 1 p. 318
- **Cited:** AC 43.13-1B CHG 1 p. 318-321; AC 43.13-1B CHG 1 p. 631-632
- **Found:** AC 43.13-1B CHG 1 p. 318-319; AC 43.13-1B CHG 1 p. 321-322; AC 43.13-1B CHG 1 p. 631-632; AC 43.13-1B CHG 1 p. 319; AC 43.13-1B CHG 1 p. 319-321

### q002: I'm looking for hairline cracks in a part with a flashlight. At what angle should I hold the light?

- **Expected:** At 5 to 45 degrees to the surface being inspected, pointed towards the face, without the reflection shining into the eyes.
- **Given:** When searching for surface cracks with a flashlight, direct the light beam at a 5 to 45 degree angle to the inspection surface, towards the face [S1].
- **Needed:** AC 43.13-1B CHG 1 p. 232
- **Cited:** AC 43.13-1B CHG 1 p. 232-234
- **Found:** AC 43.13-1B CHG 1 p. 232; AC 43.13-1B CHG 1 p. 229-230; AC 43.13-1B CHG 1 p. 234-236; AC 43.13-1B CHG 1 p. 232-234; AC 43.13-1B CHG 1 p. 245-246

### q003: A metal structural part has a crack. What size holes should I drill at the ends so it doesn't grow?

- **Expected:** 3/32 inch (or 1/8 inch) holes at the extreme ends of the crack.
- **Given:** You should drill small holes of 3/32 inch (or 1/8 inch) at the extreme ends of the cracks to minimize the possibility of their spreading further [S1].
- **Needed:** AC 43.13-1B CHG 1 p. 181
- **Cited:** AC 43.13-1B CHG 1 p. 180-181
- **Found:** AC 43.13-1B CHG 1 p. 181; AC 43.13-1B CHG 1 p. 180-181; AC 43.13-1B CHG 1 p. 151-152; AC 43.13-1B CHG 1 p. 195; AC 43.13-1B CHG 1 p. 7-8

### q004: When I leak-test an inflated life raft, how long does it have to sit and what pressure means it may be leaking?

- **Expected:** It stands for 24 hours at 2 psi. If the pressure is then below 1 psi, look for leaks with soapy water.
- **Given:** When leak-testing an inflated life raft, you must allow it to stand for 24 hours (after initially letting it sit for at least 1 hour to adjust to the ambient temperature and setting the pressure to 2 psi) [S2]. If, after 24 hours, the pressure is less than 1 psi, you should examine the raft for leakage using soapy water [S2].
- **Needed:** AC 43.13-1B CHG 1 p. 449
- **Cited:** AC 43.13-1B CHG 1 p. 448-450
- **Found:** AC 43.13-1B CHG 1 p. 453-454; AC 43.13-1B CHG 1 p. 449-450; AC 43.13-1B CHG 1 p. 456-457; AC 43.13-1B CHG 1 p. 448-449; AC 43.13-1B CHG 1 p. 450

### q005: During the one-hour leak check of the oxygen system, how much pressure can it lose and still pass?

- **Expected:** No more than 100 psi.
- **Given:** During the one-hour leak check of the oxygen system, a maximum pressure drop of 100 psi is permissible [S1].
- **Needed:** AC 43.13-1B CHG 1 p. 463
- **Cited:** AC 43.13-1B CHG 1 p. 463
- **Found:** AC 43.13-1B CHG 1 p. 463; AC 43.13-1B CHG 1 p. 464; AC 43.13-1B CHG 1 p. 459-460; AC 43.13-1B CHG 1 p. 460; AC 43.13-1B CHG 1 p. 458-459

### q008: The logbooks for my plane are gone, and after searching everywhere I still can't prove its total hours. What can I do?

- **Expected:** Make a notarized statement in the new record that describes the loss and gives the time in service, based on the research and the best estimate.
- **Given:** When aircraft records are lost or destroyed, you can reconstruct them by doing the following: * Establish the total time in service of the airframe by referencing other records that reflect the time in service, researching records maintained by repair facilities, and referencing records maintained by individual mechanics, etc. [S1] * If the record is still incomplete after performing these steps, the owner/operator may make a notarized statement in the new record describing the loss and establishing the time in service based on the research and the best estimate of time in service [S1].
- **Needed:** AC 43-9D p. 9
- **Cited:** AC 43-9D p. 8-9
- **Found:** AC 43-9D p. 8-9; AC 43-9D p. 9; AC 120-16G p. 37-38; AC 120-16G p. 34-35; AC 120-16G p. 37-38

### q011: How far back does an airline need to keep copies of its airworthiness release forms?

- **Expected:** The last 60 days of operation.
- **Given:** The available documents don't contain enough information to answer this question.
- **Needed:** AC 120-16G p. 37
- **Cited:** none
- **Found:** AC 43-9D p. 2-3; AC 120-16G p. 38-39; AC 120-16G p. 34-35; AC 120-16G p. 37-38; AC 120-16G p. 33-34

### q012: We're a repair station and use a maintenance release for a major repair instead of the usual form. What do we have to hand over to the owner?

- **Expected:** Four things: the customer's work order with the repair recorded, a signed copy of the work order, a signed maintenance release, and a return-to-service statement.
- **Given:** When a repair station uses a maintenance release in lieu of FAA Form 337 for a major repair, the repair station is required to give the owner: 1. The customer’s work order upon which the repair is recorded [S1]. 2. A signed copy of the work order [S1]. 3. A maintenance release that an authorized representative of the repair station has signed [S1]. 4. A return-to-service statement [S1].
- **Needed:** AC 43-9D p. 10
- **Cited:** AC 43-9D p. 10-11
- **Found:** AC 43-9D p. 10-11; AC 120-16G p. 46; AC 120-16G p. 45-46; AC 43-9D p. 4; AC 43-9D p. 20-21

### q013: The altimeter and transponder on my plane were just tested. How long do I keep the paperwork?

- **Expected:** 24 months, or until the work is repeated or superseded.
- **Given:** Entries for work records done per 14 CFR § 43.9 will be retained for 24 months or until the work is repeated or superseded [S3].
- **Needed:** AC 43-9D p. 3
- **Cited:** AC 43-9D p. 3-4
- **Found:** AC 43.13-1B CHG 1 p. 615-616; AC 43-9D p. 10-11; AC 43-9D p. 3; AC 43.13-1B CHG 1 p. 617; AC 43-9D p. 3-4

### q014: I keep separate logbooks for the airframe, engine and propeller. Where does the annual inspection get written up?

- **Expected:** Either in the airframe record or in each individual record (airframe, engine, propeller) as each one is inspected.
- **Given:** An inspection for an annual record entry may be entered in the airframe record as the aircraft is being inspected, or it may be entered in each individual record for the airframe, engine, and propeller as each is being inspected [S2].
- **Needed:** AC 43-9D p. 8
- **Cited:** AC 43-9D p. 7-8
- **Found:** AC 43-9D p. 3; AC 43-9D p. 7-8; AC 120-16G p. 37-38; AC 43-9D p. 3-4; AC 120-16G p. 37-38

### q015: For which kinds of operation is a pilot not allowed to do their own preventive maintenance on the aircraft?

- **Expected:** Aircraft operated under 14 CFR part 121, 129 or 135.
- **Given:** Under 14 CFR § 43.3(g), pilots are not authorized to perform preventive maintenance on aircraft when operated under 14 CFR part 121, 129, or 135 [S2].
- **Needed:** AC 43-9D p. 6
- **Cited:** AC 43-9D p. 6-7
- **Found:** AC 120-16G p. 21; AC 120-16G p. 22; AC 43-9D p. 6-7; AC 120-16G p. 21-22; AC 120-16G p. 45-46

### q018: Can I use FAA Form 8130-3 to return a complete aircraft to service?

- **Expected:** No. Form 8130-3 is not to be used for aircraft return to service.
- **Given:** No, FAA Form 8130-3 is not to be used for aircraft return to service [S1].
- **Needed:** AC 43-9D p. 12
- **Cited:** AC 43-9D p. 11-13
- **Found:** AC 43-9D p. 11-12; AC 43-9D p. 14-15; AC 43-9D p. 15-16; AC 43-9D p. 12-13; AC 43-9D p. 1

### q020: What does OpSpec A025 cover?

- **Expected:** Electronic signatures, electronic recordkeeping systems and electronic manual systems.
- **Given:** The available documents don't contain enough information to answer this question.
- **Needed:** AC 43-9D p. 14
- **Cited:** none
- **Found:** AC 120-16G p. 9-11; AC 43.13-1B CHG 1 p. 254; AC 43.13-1B CHG 1 p. 12-13; AC 43.13-1B CHG 1 p. 229-230; AC 43.13-1B CHG 1 p. 240

### q021: What happens if MIL-H-5606 gets into a system filled with MIL-H-83282?

- **Expected:** The MIL-H-83282 may no longer be fire-resistant.
- **Given:** Based on the provided sources, MIL-H-83282 can be used in the same system and with the same seals, gaskets, and hoses as MIL-H-5606 [S1]. However, the sources state a general rule for hydraulic fluids: never allow different categories of hydraulic fluids to become mixed, as chemical reactions may occur, fire-resistant fluids may lose their fire resistance, and seals may be damaged [S4].
- **Needed:** AC 43.13-1B CHG 1 p. 434
- **Cited:** AC 43.13-1B CHG 1 p. 434-435; AC 43.13-1B CHG 1 p. 435-436
- **Found:** AC 43.13-1B CHG 1 p. 434-435; AC 43.13-1B CHG 1 p. 531-532; AC 43.13-1B CHG 1 p. 557; AC 43.13-1B CHG 1 p. 530-531; AC 43.13-1B CHG 1 p. 435-436

### q022: Which bolts replaced the AN73 through AN81 series?

- **Expected:** MS20073 for fine thread and MS20074 for coarse thread.
- **Given:** The AN73 through AN81 series of drilled head bolts have been superseded by MS20073 for fine thread bolts and MS20074 for coarse thread bolts [S1].
- **Needed:** AC 43.13-1B CHG 1 p. 319
- **Cited:** AC 43.13-1B CHG 1 p. 319-321
- **Found:** AC 43.13-1B CHG 1 p. 319-321; AC 43.13-1B CHG 1 p. 317-318; AC 43.13-1B CHG 1 p. 362-363; AC 43.13-1B CHG 1 p. 322-323; AC 43.13-1B CHG 1 p. 319

### q023: A bungee cord made to MIL-C-5651A has yellow year threads. Which years could it be from?

- **Expected:** Years ending in 4 or 9.
- **Given:** Based on the provided source, a bungee cord with yellow year threads could be from a year ending in **4 or 9** [S1]. According to Table 9-1, the color code for years ending in 4 or 9 is Yellow [S1].
- **Needed:** AC 43.13-1B CHG 1 p. 422
- **Cited:** AC 43.13-1B CHG 1 p. 422
- **Found:** AC 43.13-1B CHG 1 p. 422; AC 43.13-1B CHG 1 p. 574; AC 43.13-1B CHG 1 p. 343-344; AC 43.13-1B CHG 1 p. 531-532; AC 43.13-1B CHG 1 p. 577

### q025: How often does the lithium battery in a commercial drone need replacing?

- **Expected:** a refusal
- **Given:** The available documents don't contain enough information to answer this question.
- **Needed:** none
- **Cited:** none
- **Found:** AC 43.13-1B CHG 1 p. 496-497; AC 43.13-1B CHG 1 p. 496-497; AC 43.13-1B CHG 1 p. 495-496; AC 43.13-1B CHG 1 p. 498; AC 43.13-1B CHG 1 p. 493-495

### q027: What tire pressure should I use on the main wheels of a Boeing 737?

- **Expected:** a refusal
- **Given:** The available documents don't contain enough information to answer this question.
- **Needed:** none
- **Cited:** none
- **Found:** AC 43.13-1B CHG 1 p. 432; AC 43.13-1B CHG 1 p. 425; AC 43.13-1B CHG 1 p. 430-431; AC 43.13-1B CHG 1 p. 429-430; AC 43.13-1B CHG 1 p. 484-485

### q029: How much does the FAA charge to process a Form 337?

- **Expected:** a refusal
- **Given:** The available documents don't contain enough information to answer this question.
- **Needed:** none
- **Cited:** none
- **Found:** AC 43-9D p. 20-21; AC 43-9D p. 10-11; AC 43-9D p. 14-15; AC 43-9D p. 10-11; AC 43-9D p. 16-17

### q030: How long does de-icing fluid protect the wings before takeoff?

- **Expected:** a refusal
- **Given:** The available documents don't contain enough information to answer this question.
- **Needed:** none
- **Cited:** none
- **Found:** AC 43.13-1B CHG 1 p. 309-311; AC 43.13-1B CHG 1 p. 138-139; AC 43.13-1B CHG 1 p. 284; AC 43.13-1B CHG 1 p. 284-286; AC 43.13-1B CHG 1 p. 308-309
