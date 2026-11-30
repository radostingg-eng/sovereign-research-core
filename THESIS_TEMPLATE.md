# Thesis record

A thesis is a dated belief about a business and its share price at an option
horizon. It is never a sell price, a strike, a position size or any other
detail of the operator's book: strikes are derived each time from the current
version and the live chain. The Mac keeps every version in the journal
(`thesis_version`) and renders the latest one per name to `theses/<SYM>.md`.
Code: `runtime/theses.py`.

## How a version is written

- Off-hours, one name per run, the host writes `thesis_update` in its
  candidate (FEEDBACK `theses.write_shape` has the template). A run that
  creates an IBKR instruction never edits a thesis; a pricing run cites the
  current `version_id` from NEXT_RUN `theses`.
- A panel or a long-session agent may draft one first
  (`python3 -m ops.thesis_draft`, a research_inbox record with role
  `thesis_draft`); the host adopts it by citing the draft id in
  `thesis_update.provenance.draft_ids`.

## Shape

- `symbol`, `horizon` (the expiry the scenarios refer to).
- `scenarios`: `bear`, `base`, `bull`, each `p` (the three sum to 1),
  `price` (share price at the horizon) and `drivers`: `claim`, `source` (URL
  or filing reference), `observed_at`. Each `price` is the band's
  conditional mean: the average price inside that band, not its edge, so
  there are prices above the bull and below the bear. The payoff
  calculator values every option under the lognormal fitted to the three
  bands (runtime/option_payoff.py `fit_lognormal`, reporting its band fit
  error), never the three prices as point masses; a set it cannot fit (a
  band without odds, prices that do not rise from bear to bull) has no
  thesis value.
- `market_contrast_note`: where the view differs from the market and why, or
  "no edge". Market odds are recomputed live and never stored.
- `kill_signals`, `upgrade_signals`: observable signals, each with a `by` date.
- `operator_views`: the operator's `words` verbatim, `at`, and `how_treated`.
- `challenger`: `by`, `points`, `unresolved`.
- `dividend`: required for a name that pays dividends, omitted for one that
  does not. A dated, sourced estimate, never a guess: `ex_dates`
  (`[{date, per_share}]`, declared or announced ex-dates), else
  `per_share_per_year` or `yield_per_year` (the next year), with `currency`,
  `share_class` (the class held: QQY is the ordinary share, not VOW3),
  `period` (what it covers, such as "FY2025, paid 2026"), `observed_at` and
  `source` (URL or filing). The roll valuation counts it
  before any other dividend record; without it a payer's rolls say
  "dividend not modelled". A malformed one is dropped, never the thesis.
- `share_basis`: `{as_of, note}`, the day whose listed share the scenario
  prices are per, and which share that is. Required when a split or
  distribution in `corporate_actions.json` falls before the horizon (QYKX's
  January 2027 Class C distribution): without it the name gets no strike
  verdict ("thesis share basis not stated"). Prices across the action are
  converted with the record's `post_per_pre` (runtime/corporate_actions.py).
- `provenance`: `kind` (host, panel or bootstrap_agent) and `draft_ids`.
- `supersedes`: the current version id, or omitted.

The Mac adds `version` (monotonic per name), `version_id`, `written_at` (the
run's `as_of`), `cycle_id` and the authoritative `supersedes`.

## Staleness

A version is stale when the name's latest results date is after
`written_at`, when a price seen since is outside the bear to bull band, when
the date of one of its own kill or upgrade signals has come, or when the
horizon is reached. A stale or missing thesis allows no new premium.

A version stale only because of results needs a results update, not a
rewrite: a `thesis_update` that supersedes it, restates its content (from
`theses/<SYM>.md`) with the results added as a dated, sourced driver,
revisits each scenario's `p` and `price` and re-dates any kill or upgrade
signal whose date has come. Admission takes it like any version (the Mac
does not carry a field over from the version it supersedes). While a held
name is refresh due (results in the last 5 US trading days and no version
written after them) or has results in the next 2 trading days and no
current thesis, NEXT_RUN duty `thesis_refresh` names it and off-hours runs
take it before the new-name slot, leads and open opportunities.
