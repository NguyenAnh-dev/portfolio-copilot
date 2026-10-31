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

Shared comparison. In a sentence with two or more groups, a final clause with no label that
compares two measures ("IDX has a weight of [S7] and a risk contribution of [S8], and its risk
contribution is lower than its weight.") belongs to the whole sentence, not to the last group. It
starts after the first comma, semicolon, colon or dash following the last group, has exactly one
comparison connector (than, versus, vs, compared to/with, relative to), and names a measure on
each side. The sentence must be about one subject in one scenario, so the clause cannot switch to
another: every statement the sentence cites has the same subject (ticker, ticker pair or the
portfolio) and the same scenarios, the sentence names no other ticker-like word, and the clause
has no scenario word (after, before, now, current, saved, hypothetical, what-if, trade, would and
the like). Each measure the clause names must then be one of the sentence's cited statements. In
any other case, including every ambiguous one, the clause stays with the last group.

Definitions. The prompt's own definitions of risk contribution ("share of portfolio variance,
which is not the same as its weight") and of position concentration ("how lopsided the weights
are") mention weights without claiming anything about a weight. Inside a group that cites the
measure being defined, the exact definition phrase is skipped by the metric check; the rest of the
group's text is still checked, and the phrase is not skipped for any other group.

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
_COMPARISON = re.compile(r"\b(?:than|versus|vs|compared\s+(?:to|with)|relative\s+to)\b", _I)
_TICKER_WORD = re.compile(r"\b[A-Z]{2,}(?:[.\-][A-Z]+)*\b")
_SCENARIO_WORDS = re.compile(
    r"\b(?:after|afterwards|before|then|now|current(?:ly)?|today|saved|hypothetical(?:ly)?|"
    r"what-?if|trades?|reallocation|sales?|sell|sold|buy|bought|would|scenarios?)\b",
    _I,
)
_DEFINITIONS: tuple[tuple[re.Pattern, Callable[[str], bool]], ...] = (
    (
        re.compile(
            r"\bshare of (?:the )?portfolio(?:'s)? variance,? which is not the same as "
            r"(?:its|the holding's|a holding's) weight\b",
            _I,
        ),
        lambda m: m.startswith("risk_contribution."),
    ),
    (
        re.compile(r"\bhow lopsided (?:the |your |its )?weights are\b", _I),
        lambda m: m in {"hhi", "effective_positions"},
    ),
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


def _named_metrics(text: str) -> list[tuple[str, Callable[[str], bool]]]:
    return [(name, matches) for name, pattern, matches in _METRIC_WORDS if pattern.search(text)]


def _subject(statement: RenderedStatement) -> tuple[str, str | None, str]:
    """(ticker or ticker pair, or "portfolio"; scenarios) that a statement is about."""
    head, _, rest = statement.metric.partition(".")
    ticker = rest if rest and head != "trade" else "portfolio"
    return ticker, statement.from_scenario_id, statement.scenario_id


def _one_subject(sentence: str, by_id: dict[str, RenderedStatement]) -> bool:
    """True when every statement the sentence cites has one subject and one scenario, and the
    sentence names no ticker-like word other than that subject."""
    ids = tuple(dict.fromkeys(_LABEL.findall(sentence)))
    if not ids or any(i not in by_id for i in ids):
        return False
    subjects = {_subject(by_id[i]) for i in ids}
    if len(subjects) != 1:
        return False
    ((ticker, _, _),) = subjects
    allowed = set() if ticker == "portfolio" else set(ticker.split("/"))
    return set(_TICKER_WORD.findall(sentence)) <= allowed


def _comparison_tail(
    sentence: str, by_id: dict[str, RenderedStatement] | None
) -> tuple[str, str, str] | None:
    """(clause, left side, right side) of a shared comparison clause (see the module docstring),
    or None when the sentence does not end in one."""
    groups = list(_GROUP.finditer(sentence))
    if by_id is None or len(groups) < 2 or not _one_subject(sentence, by_id):
        return None
    after = sentence[groups[-1].end() :]
    boundary = _CLAUSE_PUNCTUATION.search(after)
    if boundary is None:
        return None
    clause = after[boundary.end() :]
    if _SCENARIO_WORDS.search(clause):
        return None
    sides = _COMPARISON.split(clause)
    if len(sides) != 2 or not all(_named_metrics(side) for side in sides):
        return None
    return clause, sides[0], sides[1]


def _groups(
    sentence: str, by_id: dict[str, RenderedStatement] | None = None
) -> list[tuple[tuple[str, ...], str]]:
    """(statement ids, attributed text) for each label group in a sentence. Given the statements,
    a shared comparison clause is left out; `_comparison_flags` checks it."""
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
        rest = sentence[start:]
        tail = _comparison_tail(sentence, by_id)
        if tail is not None:
            rest = rest[: len(rest) - len(tail[0])]
        entries[-1][1] += " " + rest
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
    for pattern, defines in _DEFINITIONS:
        if any(defines(m) for m in metrics):
            text = pattern.sub(" ", text)
    return [
        WordingFlag(
            METRIC_WORD_MISMATCH,
            f"the text mentions {name} but cites {', '.join(metrics)}",
            ids,
        )
        for name, pattern, matches in _METRIC_WORDS
        if pattern.search(text) and not any(matches(m) for m in metrics)
    ]


def _comparison_flags(sentence: str, by_id: dict[str, RenderedStatement]) -> list[WordingFlag]:
    tail = _comparison_tail(sentence, by_id)
    if tail is None:
        return []
    clause, *sides = tail
    ids = tuple(dict.fromkeys(_LABEL.findall(sentence)))
    cited = [by_id[i] for i in ids]
    flags: list[WordingFlag] = []
    used: list[str] = []
    for side in sides:
        for name, matches in _named_metrics(side):
            found = [s for s in cited if matches(s.metric)]
            if not found:
                metrics = ", ".join(s.metric for s in cited)
                flags.append(
                    WordingFlag(
                        METRIC_WORD_MISMATCH,
                        f"the comparison mentions {name} but the sentence cites {metrics}",
                        ids,
                    )
                )
            used.extend(s.id for s in found)
    direction = _direction_flag(tuple(dict.fromkeys(used)), clause, by_id)
    if direction is not None:
        flags.append(direction)
    return flags


def lint_wording(
    explanation: str, statements: Sequence[RenderedStatement]
) -> tuple[WordingFlag, ...]:
    """Flags for likely wording problems; never raises on content and never blocks an answer."""
    by_id = {s.id: s for s in statements}
    flags: list[WordingFlag] = []
    for sentence in _SENTENCE.split(explanation):
        for ids, text in _groups(sentence, by_id):
            flag = _direction_flag(ids, text, by_id)
            if flag is not None:
                flags.append(flag)
            flags.extend(_metric_flags(ids, text, by_id))
        flags.extend(_comparison_flags(sentence, by_id))
    for match in _ADVICE.finditer(explanation):
        if not _refuses_before(explanation, match.start()):
            flags.append(WordingFlag(UNSUPPORTED_CLAIM, f"unsupported claim: {match.group(0)!r}"))
    for pattern in _UNSUPPORTED:
        for match in pattern.finditer(explanation):
            flags.append(WordingFlag(UNSUPPORTED_CLAIM, f"unsupported claim: {match.group(0)!r}"))
    return tuple(flags)
