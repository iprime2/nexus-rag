# What is tested, and what isn't

Sorted by risk: the worst thing that could happen comes first. The last column matters as much as the first ones.

**Last full run: 2026-12-30, all passed:** 662 unit tests (no network, no database) and 259 integration tests (real PostgreSQL, Redis, Qdrant and object storage). GitHub runs both for every pull request, then starts the whole program and uploads one file: [latest runs](https://github.com/iprime2/nexus-rag/actions/workflows/ci.yml).

**These tests use a scripted model and made-up vectors.** They prove that the program behaves. How good real answers are is measured separately ([risk 4](#4-an-answer-is-wrong-or-invented)).

## 1. A customer sees another customer's documents

| What must hold | Tests | Not checked |
|---|---|---|
| Search returns only the caller's passages | `test_tenant_b_never_gets_tenant_a_points`, `test_spec_1_tenant_b_never_gets_tenant_a_chunks` | Many customers at the same time, under load |
| Answers use only the caller's documents | `test_a_tenant_gets_answers_only_from_its_own_documents`, `test_another_tenants_text_never_reaches_the_model` | |
| If the search store returned a foreign passage, PostgreSQL's check would stop it | `test_reader_never_returns_another_tenants_row`, `test_each_failed_check_drops_the_chunk_and_is_counted` | |
| A failed answer tells the operator the reason, and the customer only a code | `test_a_failed_answer_leaves_its_reason_in_the_log_only` | |
| The operator's lists show only the chosen customer, and never a key | `test_2_a_customer_sees_nothing_of_another`, `test_5_keys_are_listed_without_the_key` | |
| Another customer's document or job looks like a missing one | `test_another_tenants_document_looks_exactly_like_a_missing_one`, `test_6_another_tenants_job_looks_exactly_like_a_missing_one` | |
| The database refuses rows that mix two customers | `test_version_cannot_point_at_another_tenants_document`, `test_chunk_cannot_point_at_another_tenants_version` | |
| Wrong and revoked keys are refused | `test_missing_malformed_or_unknown_keys_get_the_same_401`, `test_revoked_key_is_rejected` | An attack by an outside security tester |

**Not built:** permissions *inside* one company. Every key of a customer sees all of its documents.

## 2. An accepted file is lost

| What must hold | Tests | Not checked |
|---|---|---|
| A worker killed in the middle: another one finishes, no passage twice | `test_9_a_killed_workers_job_is_finished_by_another`, `test_10_an_embed_worker_killed_before_searchable` | The first test really kills the extract worker. The second only simulates the death of the embed worker |
| Redis loses its messages: the waiting jobs still finish | `test_13_jobs_survive_a_redis_that_lost_everything` | More than 5 waiting jobs |
| Redis is down during an upload: the file is accepted and finished later | `test_4_a_file_uploaded_while_redis_was_down_completes` | |
| The same message twice: the work is done once | `test_8_the_same_message_twice_at_once_is_worked_on_once` | |
| A worker that slept too long can't overwrite newer work | `test_11_a_worker_that_slept_past_its_lease_is_refused`, `test_11c_a_sleeping_embed_worker_cannot_make_the_file_searchable` | |
| A file that crashes every worker is set aside after three tries | `test_a_job_that_kills_three_workers_goes_to_the_dead_letter`, `test_17_a_dead_job_gets_three_new_tries` | |
| OpenAI or Qdrant is down: the job waits and uses no try, for up to six hours | `test_15_an_outage_uses_no_try`, `test_16_an_outage_of_six_hours_dead_letters` | A real outage: the tests simulate it |
| No receipt if the file couldn't be saved | `test_3_no_ticket_if_the_file_cant_be_saved` | |

**Not checked at all:** PostgreSQL failing in the middle of work, a full disk, and restoring a backup. There are no backups yet.

## 3. An answer comes from a cancelled or replaced guide

| What must hold | Tests | Not checked |
|---|---|---|
| A cancelled guide is not searched any more | `test_1_a_cancelled_guide_gives_its_places_to_valid_ones`, `test_cancelling_removes_the_vectors_from_real_qdrant` | |
| That also holds while Qdrant is down | `test_5_and_6_the_mark_counts_while_qdrant_is_down_and_a_second_run_cleans_up` | |
| If only a cancelled guide knows the answer, the program refuses | `test_7_a_question_only_a_cancelled_guide_answers_is_refused_without_a_model_call` | |
| Uploading a cancelled file again doesn't bring it back | `test_uploading_a_cancelled_file_again_does_not_bring_it_back` | |
| Only the current version of a document is used | `test_spec_2_only_the_current_version_comes_back` | |

**Not checked:** whether the guide was really cancelled. A person decides that and marks it.

## 4. An answer is wrong or invented

| What must hold | Tests | Not checked |
|---|---|---|
| Weak evidence: the model isn't asked at all | `test_weak_evidence_skips_the_model` | |
| A source the model invented is removed, and an answer without a source is marked | `test_unknown_id_is_dropped_and_counted`, `test_an_answer_without_citations_is_flagged_uncited` | Whether the cited page really supports the sentence |
| Search down is an error, never "not enough information" | `test_a_vector_store_outage_is_an_error_not_insufficient_evidence` | |
| Search doesn't get worse unnoticed | `test_search_is_not_worse_than_the_saved_scores`, for every pull request | The answers: they aren't measured for every pull request |
| Text in a document can't pretend to be one of our source labels | `test_source_tags_inside_text_are_neutralised` | Whether a document that gives orders ("ignore your rules") can mislead a real model |

**Measured with real models, by hand:** 13 correct, 1 partly, 2 wrong, of 16 ([grades](../backend/eval/reports/2026-12-25-cancelled-guides-out-grades.md)); the sentence with the answer found for 13 of 16 ([report](../backend/eval/reports/2026-12-26-sentence-scores.md)). Two more tests ask a real model (`test_a_real_model_answers_from_the_right_source`, `test_a_real_model_admits_that_the_sources_do_not_say`). They cost money, so a person starts them.

**Not checked:** ten questions kept aside for a final check, questions from real technicians, and other kinds of documents.

## 5. A file or a request harms the program

| What must hold | Tests | Not checked |
|---|---|---|
| Too large, wrong type or damaged: refused with a reason | `test_too_large_without_content_length_is_413`, `test_binary_content_is_415`, `test_corrupt_pdf_is_a_permanent_error` | |
| A PDF that hangs or eats memory is stopped, and only that file fails | `test_a_hanging_parse_is_killed_at_the_timeout`, `test_a_memory_bomb_fails_in_the_child_only` | A PDF made to attack the PDF library itself |
| One customer can't fill the line for everybody | `test_7_a_full_line_is_refused_for_this_tenant_only` | A limit on questions per minute: not built |
| Keys and passwords don't appear in the logs | `test_sensitive_values_are_redacted_including_nested`, `test_exception_logs_never_contain_local_variables` | A search through all logs of a full run |
| Customer text goes to Langfuse only when that is switched on | `test_customer_text_leaves_only_when_capture_is_on` | |

## 6. The program is slow or stops under load

| What must hold | Tests | Not checked |
|---|---|---|
| Waiting for the model or for a slow upload doesn't block the database for others | `test_no_connection_is_held_while_the_model_answers`, `test_a_slow_upload_does_not_hold_a_connection_while_streaming` | |
| If the first model is slow or down, a backup answers | `test_a_slow_first_token_times_out_and_falls_back`, `test_a_retryable_failure_before_any_token_falls_back` | |
| A model that never finishes is stopped | `test_the_total_timeout_stops_a_stream_that_never_ends` | |

**Not checked: load.** We don't know how many users or documents the program can take. The load test is planned for March 2027.

## The README's steps, followed like a stranger

Done by hand on 2026-12-28 with a fresh copy, an empty database, and real OpenAI and Gemini calls:

| Step | Result |
|---|---|
| Start everything | 58 seconds, with most downloads already on the machine. A first start takes longer |
| Upload AC 43-9D (0.5 MB) | Searchable after 1.5 seconds |
| Ask the README's question | Right answer with pages 3 to 5, after 1.0 second |
| Ask something the guide doesn't know | Refused |
| Ask as a second customer without documents | Refused |
| OpenAI not reachable for about two minutes | The file waited and finished without a new upload |
| Key or model line forgotten | The error names the missing line. A waiting job gives no hint, so the README says where to look |

**Not checked:** a second person on another computer, Windows, and a key that OpenAI refuses.

## Run them yourself

See [Development](development.md#checks).
