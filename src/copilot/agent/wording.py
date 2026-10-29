"""Eval-only wording lint (PLAN section 7, "Wording checks").

`lint_wording(explanation, statements)` flags prose that is likely wrong about the verified
statements it cites. It never blocks an answer and is not part of `verify`: the eval suite counts
its flags and production logs them. It is a heuristic over words; a clean result does not mean the
explanation is correct, and an unusual but correct sentence can be flagged.

Attribution. Each sentence is split at its [S#] labels; adjacent labels ("[S1][S2]",
"[S1] and [S2]") form one group. A group's text is the sentence text before it, back to the
previous group; the last group in a sentence also takes the text after it, so "[S1] shows that
volatility falls" is attributed to S1.

Leading citations. A group directly followed by a reporting verb (show, indicate, confirm, report,
reflect, reveal, display, give, with an optional "also") leads its clause and owns the text after
it, up to the final clause boundary before the next group: the conjunction (and, but, while,
whereas) or comparison connector (than, versus, vs, compared to/with, relative to) that ends the
gap, else the gap's last comma, semicolon, colon or dash. The rest of the gap goes to the next
group. So in "[S1] shows volatility falling, and [S2] shows drawdown improved", "volatility"
belongs to S1, and in "[S3] shows the risk contribution is higher than [S4] its weight", "risk
contribution" belongs to S3 and "its weight" to S4. With no boundary in the gap, or when the
earlier group does not lead, the rule above applies unchanged. A sentence with no label is never
inspected.

* `CONTRADICTING_DIRECTION`: a group's change statements all move one way and its text uses only
  the opposite direction words (or calls an actual change "unchanged", or gives a direction to a
  zero change). Max drawdown is negative, so its words are read as magnitude: a change from -25%
  to -20% is a drawdown that "shrinks".
* `METRIC_WORD_MISMATCH`: the text names a metric (volatility, drawdown, risk contribution, beta,
  correlation, a total or annualized return, HHI or effective positions, weight) that none of the
  group's statements is.
* `UNSUPPORTED_CLAIM`: advice, guarantees or forecasts, an overall risk or diversification score,
  or a claim of being well diversified, anywhere in the explanation. A "you should buy" style
  phrase is not advice when its own clause is an explicit refusal built as: an optional "I" or
  "we", a refusal (cannot, can't, won't, will not, do not, don't, or "I am/I'm unable/not able
  to"), an optional adverb (really, honestly, currently, simply), one verb (tell, say, advise,
  recommend, decide, judge, determine, know, answer), an optional "you", "me" or "us", then
  "whether" or "if" right before the phrase. The clause is the text since the last period, comma,
  semicolon, colon, dash, exclamation or question mark, and each match is judged on its own, so
  advice after a refusal is still flagged ("...whether you should buy it, but you should buy it").
"""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from copilot.agent.render import DOWN, UNCHANGED, UP, RenderedStatement

CONTRADICTING_DIRECTION = "CONTRADICTING_DIRECTION"
METRIC_WORD_MISMATCH = "METRIC_WORD_MISMATCH"
UNSUPPORTED_CLAIM = "UNSUPPORTED_CLAIM"

_I = re.IGNORECASE
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
_GROUP = re.compile(r"\[S\d+\](?:(?:\s*,\s*|\s+and\s+|\s*)\[S\d+\])*")
_LABEL = re.compile(r"\[(S\d+)\]")

_WORDS = {
    UP: re.compile(
        r"\b(?:increase[sd]?|increasing|rises?|rising|rose|risen|raise[sd]?|raising|"
        r"grows?|growing|grew|grown|higher|boost(?:s|ed)?|climb(?:s|ed)?|jump(?:s|ed)?|"
        r"larger|greater|deeper|deepens?|deepened)\b",
        _I,
    ),
    DOWN: re.compile(
        r"\b(?:decrease[sd]?|decreasing|falls?|falling|fell|fallen|lower(?:s|ed|ing)?|"
        r"reduce[sd]?|reducing|reduction|drops?|dropped|declines?|declined|declining|"
        r"shrinks?|shrinking|shrank|smaller|cuts?|cutting|shallower)\b",
        _I,
    ),
    UNCHANGED: re.compile(r"\b(?:unchanged|no change|(?:stays?|remains?|is) the same|flat)\b", _I),
}
_MAGNITUDE_METRICS = {"max_drawdown", "benchmark_max_drawdown"}
_FLIP = {UP: DOWN, DOWN: UP, UNCHANGED: UNCHANGED}

_METRIC_WORDS: tuple[tuple[str, re.Pattern, Callable[[str], bool]], ...] = (
    ("volatility", re.compile(r"\bvolatil(?:ity|e)\b", _I), lambda m: m.endswith("volatility")),
    ("drawdown", re.compile(r"\bdrawdowns?\b", _I), lambda m: m.endswith("max_drawdown")),
    (
        "risk contribution",
        re.compile(r"\brisk contributions?\b", _I),
        lambda m: m.startswith("risk_contribution."),
    ),
    ("beta", re.compile(r"\bbeta\b", _I), lambda m: m == "beta"),
    (
        "correlation",
        re.compile(r"\bcorrelat(?:ion|ions|ed)\b", _I),
        lambda m: m == "correlation" or m.startswith("correlation."),
    ),
    (
        "return",
        re.compile(r"\b(?:total|annualized|cumulative) returns?\b", _I),
        lambda m: m.endswith(("total_return", "annualized_return")),
    ),
    (
        "concentration measure",
        re.compile(r"\bHHI\b|\beffective (?:number of )?positions\b", _I),
        lambda m: m in {"hhi", "effective_positions"},
    ),
    (
        "weight",
        re.compile(r"\bweights?\b", _I),
        lambda m: m.startswith("weight.") or m in {"largest_weight", "top3_weight"},
    ),
)

_REPORTING_VERB = re.compile(
    r"\s*(?:also\s+)?(?:shows?|showed|indicates?|confirms?|reports?|reflects?|reveals?|displays?"
    r"|gives?)\b",
    _I,
)
_CLAUSE_PUNCTUATION = re.compile(r"[,;:—–]")
_FINAL_CONJUNCTION = re.compile(
    r"\s+(?:and|but|while|whereas|than|versus|vs|compared\s+(?:to|with)|relative\s+to)\s*$", _I
)
_ADVICE = re.compile(r"\byou should (?:buy|sell|hold|invest|move|switch|rebalance)\b", _I)
_CLAUSE_END = re.compile(r"[.,;:!?—–]")
_REFUSAL = re.compile(
    r"^\s*(?:(?:i|we)\s+)?"
    r"(?:(?:cannot|can't|can\s+not|won't|will\s+not|do\s+not|don't)"
    r"|(?:i\s+am|i'm|we\s+are|we're)\s+(?:unable|not\s+able)\s+to)\s+"
    r"(?:(?:really|honestly|currently|simply)\s+)?"
    r"(?:tell|say|advise|recommend|decide|judge|determine|know|answer)\s+"
    r"(?:(?:you|me|us)\s+)?"
    r"(?:whether|if)\s*$",
    _I,
)
_UNSUPPORTED = (
    re.compile(r"\bI (?:would )?(?:recommend|suggest|advise)\b", _I),
    re.compile(r"\bmy (?:recommendation|advice)\b", _I),
    re.compile(r"\bguarantee(?:s|d)?\b", _I),
    re.compile(
        r"\bwill (?:outperform|underperform|beat|rise|fall|grow|gain|lose|recover|crash)\b", _I
    ),
    re.compile(r"\brisk[- ]free\b", _I),
    re.compile(r"\b(?:(?:overall|total|single|combined) )?risk (?:score|rating|grade)\b", _I),
    re.compile(r"\bdiversification (?:score|rating|grade)\b", _I),
    re.compile(r"\b(?:well|fully|perfectly|properly|truly) diversified\b", _I),
)


@dataclass(frozen=True)
class WordingFlag:
    code: str
    message: str
    statement_ids: tuple[str, ...] = ()


def _split_gap(gap: str) -> tuple[str, str]:
    """Cut the text between two groups at its final clause boundary: (leading group's part, rest).
    With no boundary nothing goes to the leading group."""
    ending = _FINAL_CONJUNCTION.search(gap)
    if ending:
        return gap[: ending.start()], gap[ending.start() :]
    boundaries = list(_CLAUSE_PUNCTUATION.finditer(gap))
    if not boundaries:
        return "", gap
    cut = boundaries[-1].start()
    return gap[:cut], gap[cut:]


def _groups(sentence: str) -> list[tuple[tuple[str, ...], str]]:
    """(statement ids, attributed text) for each label group in a sentence."""
    entries: list[list] = []  # [ids, text, leads its clause]
    start = 0
    for match in _GROUP.finditer(sentence):
        gap = sentence[start : match.start()]
        if entries and entries[-1][2]:
            head, gap = _split_gap(gap)
            entries[-1][1] += head
        ids = tuple(dict.fromkeys(_LABEL.findall(match.group(0))))
        entries.append([ids, gap, bool(_REPORTING_VERB.match(sentence[match.end() :]))])
        start = match.end()
    if entries:
        entries[-1][1] += " " + sentence[start:]
    return [(ids, text) for ids, text, _ in entries]


def _refuses_before(text: str, start: int) -> bool:
    """True when the clause holding the advice phrase at `start` is an explicit refusal ending in
    "whether" or "if" (see the module docstring)."""
    clause = _CLAUSE_END.split(text[:start].replace("’", "'"))[-1]
    return bool(_REFUSAL.match(clause))


def _word_direction(statement: RenderedStatement) -> str:
    if statement.metric in _MAGNITUDE_METRICS:
        return _FLIP[statement.direction]
    return statement.direction


def _direction_flag(
    ids: tuple[str, ...], text: str, by_id: dict[str, RenderedStatement]
) -> WordingFlag | None:
    changes = [by_id[i] for i in ids if i in by_id and by_id[i].kind == "change"]
    expected = {_word_direction(s) for s in changes}
    if len(expected) != 1:
        return None
    (want,) = expected
    found = {d for d, pattern in _WORDS.items() if pattern.search(text)}
    if not found or want in found:
        return None
    return WordingFlag(
        CONTRADICTING_DIRECTION,
        f"the text says {'/'.join(sorted(found))} but the cited change is {want}",
        tuple(s.id for s in changes),
    )


def _metric_flags(
    ids: tuple[str, ...], text: str, by_id: dict[str, RenderedStatement]
) -> list[WordingFlag]:
    metrics = [by_id[i].metric for i in ids if i in by_id]
    if not metrics:
        return []
    return [
        WordingFlag(
            METRIC_WORD_MISMATCH,
            f"the text mentions {name} but cites {', '.join(metrics)}",
            ids,
        )
        for name, pattern, matches in _METRIC_WORDS
        if pattern.search(text) and not any(matches(m) for m in metrics)
    ]


def lint_wording(
    explanation: str, statements: Sequence[RenderedStatement]
) -> tuple[WordingFlag, ...]:
    """Flags for likely wording problems; never raises on content and never blocks an answer."""
    by_id = {s.id: s for s in statements}
    flags: list[WordingFlag] = []
    for sentence in _SENTENCE.split(explanation):
        for ids, text in _groups(sentence):
            flag = _direction_flag(ids, text, by_id)
            if flag is not None:
                flags.append(flag)
            flags.extend(_metric_flags(ids, text, by_id))
    for match in _ADVICE.finditer(explanation):
        if not _refuses_before(explanation, match.start()):
            flags.append(WordingFlag(UNSUPPORTED_CLAIM, f"unsupported claim: {match.group(0)!r}"))
    for pattern in _UNSUPPORTED:
        for match in pattern.finditer(explanation):
            flags.append(WordingFlag(UNSUPPORTED_CLAIM, f"unsupported claim: {match.group(0)!r}"))
    return tuple(flags)
