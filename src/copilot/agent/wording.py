"""Eval-only wording lint (PLAN section 7, "Wording checks").

`lint_wording(explanation, statements)` flags prose that is likely wrong about the verified
statements it cites. It never blocks an answer and is not part of `verify`: the eval suite counts
its flags and production logs them. It is a heuristic over words; a clean result does not mean the
explanation is correct, and an unusual but correct sentence can be flagged.

Attribution. Each sentence is split at its [S#] labels; adjacent labels ("[S1][S2]",
"[S1] and [S2]") form one group. A group's text is the sentence text before it, back to the
previous group; the last group in a sentence also takes the text after it, so "[S1] shows that
volatility falls" is attributed to S1.

* `CONTRADICTING_DIRECTION`: a group's change statements all move one way and its text uses only
  the opposite direction words (or calls an actual change "unchanged", or gives a direction to a
  zero change). Max drawdown is negative, so its words are read as magnitude: a change from -25%
  to -20% is a drawdown that "shrinks".
* `METRIC_WORD_MISMATCH`: the text names a metric (volatility, drawdown, risk contribution, beta,
  correlation, a total or annualized return, HHI or effective positions, weight) that none of the
  group's statements is.
* `UNSUPPORTED_CLAIM`: advice, guarantees or forecasts, an overall risk or diversification score,
  or a claim of being well diversified, anywhere in the explanation.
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

_UNSUPPORTED = (
    re.compile(r"\byou should (?:buy|sell|hold|invest|move|switch|rebalance)\b", _I),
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


def _groups(sentence: str) -> list[tuple[tuple[str, ...], str]]:
    """(statement ids, attributed text) for each label group in a sentence."""
    matches = list(_GROUP.finditer(sentence))
    out = []
    start = 0
    for i, match in enumerate(matches):
        text = sentence[start : match.start()]
        if i == len(matches) - 1:
            text += " " + sentence[match.end() :]
        out.append((tuple(dict.fromkeys(_LABEL.findall(match.group(0)))), text))
        start = match.end()
    return out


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
    for pattern in _UNSUPPORTED:
        for match in pattern.finditer(explanation):
            flags.append(WordingFlag(UNSUPPORTED_CLAIM, f"unsupported claim: {match.group(0)!r}"))
    return tuple(flags)
