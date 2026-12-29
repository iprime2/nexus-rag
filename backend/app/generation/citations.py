"""Citation parsing (W5 spec Part B, docs/specs/w5-cited-answers.md §3).

Runs once the answer is complete. Pure: the only truth about what the model
was shown is this request's source map, so no database is consulted. A
lookup by ID could resolve a citation to text the model never saw.
"""

import re
from collections.abc import Mapping

from app.generation.models import (
    INSUFFICIENT_EVIDENCE_TEXT,
    Citation,
    ParsedAnswer,
    SourceRef,
)
from app.llm.prompts import INSUFFICIENT_EVIDENCE_SIGNAL

# B2: [S1], and groups [S1, S2] or [S1,S2]. Uppercase S, no leading zero, so
# [s1], [S01] and [S0] are plain text. [S1][S2] is simply two markers. The
# spaces before a marker are captured so a removed marker leaves no gap.
_ID = r"S[1-9][0-9]*"
_MARKER = re.compile(rf"(?P<space>[ \t]*)\[(?P<ids>{_ID}(?:, ?{_ID})*)\]")


def parse_citations(answer: str, sources: Mapping[str, SourceRef]) -> ParsedAnswer:
    # Step 1 (B5): the model's fixed signal, alone, means "not in the sources".
    if answer.strip() == INSUFFICIENT_EVIDENCE_SIGNAL:
        return ParsedAnswer(
            answer=INSUFFICIENT_EVIDENCE_TEXT,
            citations=(),
            invalid_citations_removed=0,
            insufficient_evidence=True,
            uncited=False,
        )

    cited: dict[str, Citation] = {}  # insertion order = order of first appearance (B6)
    invalid = 0

    def rewrite(match: re.Match[str]) -> str:
        nonlocal invalid
        valid: list[str] = []
        for source_id in re.findall(_ID, match["ids"]):  # step 2
            ref = sources.get(source_id)
            if ref is None:  # step 3 (B3): never sent to the model
                invalid += 1
                continue
            valid.append(source_id)
            if source_id not in cited:  # step 4 (B4): each source once
                cited[source_id] = _citation(ref)
        if not valid:
            return ""  # the whole marker goes, with the space before it
        return f"{match['space']}[{', '.join(valid)}]"

    cleaned = _MARKER.sub(rewrite, answer)
    return ParsedAnswer(
        answer=cleaned,
        citations=tuple(cited.values()),
        invalid_citations_removed=invalid,
        insufficient_evidence=False,
        uncited=not cited,  # step 5: flagged, still returned
    )


def _citation(ref: SourceRef) -> Citation:
    return Citation(
        source_id=ref.source_id,
        document_id=ref.document_id,
        version_id=ref.version_id,
        chunk_ids=ref.chunk_ids,
        title=ref.title,
        page_start=ref.page_start,
        page_end=ref.page_end,
    )
