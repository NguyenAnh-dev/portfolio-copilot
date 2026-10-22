"""One fixed instant for the app tests: the app's clock lookups, the market-data service's default
clock and the tests' reference calculations all read it, so a run never depends on the real date.

`FROZEN_NOW` is after the XNYS close of Tuesday 2026-10-20, the same instant as the `NOW` the app
test modules already use, and well inside the synthetic provider's date range.

`freeze_app_clock(monkeypatch)` (the `frozen_now` fixture) must run before the first app run,
because a demo service is built once and kept in session state. It:

* replaces the module-level `datetime` name, for one test, in each module that reads "now" for
  market data: the four tab components, the market-data service (its default clock) and the
  calendar (`latest_completed_session()` without an argument). Holding timestamps (repository and
  session store) keep the real clock; they are not market dates;
* wraps the builder installed by the root `offline_local_market_service` fixture (which the
  `frozen_now` fixture requests, so the order is explicit). The wrapper keeps that builder, and so
  the offline local-mode provider, and checks that each service it builds reads `FROZEN_NOW`.

A test that installs its own builder gives that service `FROZEN_NOW` (or the same-instant `NOW`)
explicitly. No production code changes: only names looked up at call time are patched, through
`monkeypatch`, so everything is undone after the test.
"""

from datetime import UTC, datetime

import components.coverage
import components.overview
import components.risk
import components.whatif
import overview_data
from copilot.market_data import calendar, service

FROZEN_NOW = datetime(2026, 10, 20, 21, 0, tzinfo=UTC)

CLOCK_MODULES = (
    components.coverage,
    components.overview,
    components.risk,
    components.whatif,
    service,
    calendar,
)


class FrozenDatetime(datetime):
    """`datetime` whose `now(tz)` is `FROZEN_NOW` in `tz`; a naive `now()` is refused."""

    @classmethod
    def now(cls, tz=None):
        if tz is None:
            raise AssertionError("a naive datetime.now() would read the machine's local time")
        return FROZEN_NOW.astimezone(tz)


def freeze_app_clock(monkeypatch) -> datetime:
    for module in CLOCK_MODULES:
        monkeypatch.setattr(module, "datetime", FrozenDatetime)
    installed = overview_data.build_market_service

    def build(app_mode, engine_factory):
        built = installed(app_mode, engine_factory)
        # the service's clock is private; reading it here is the only way to check the builder
        # did not bring a live clock of its own
        if built._now() != FROZEN_NOW:
            raise AssertionError(f"the {app_mode} market service does not run on the frozen clock")
        return built

    monkeypatch.setattr(overview_data, "build_market_service", build)
    return FROZEN_NOW
