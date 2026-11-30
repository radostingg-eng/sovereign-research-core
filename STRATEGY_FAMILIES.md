# Open Strategy Family Search Space v1

These are discovery anchors, not a closed whitelist. The agent may invent families outside them when the mechanism is plausible.

| Family | Typical mechanism | Preferred evidence |
|---|---|---|
| Deep value / FCF | price below normalized cash generation | statements, valuation history, filings |
| Quality at discount | temporary price compression without durable impairment | margins, ROIC/ROE, balance sheet, valuation |
| GARP | growth exceeds what valuation implies | growth, estimates, unit economics, valuation |
| Special situations | corporate action creates non-market supply/demand | filings, corp actions, IR releases |
| Event-driven | catalyst changes information or cash-flow path | primary event source, timeline, scenarios |
| Relative value | linked assets diverge beyond justified range | paired fundamentals + normalized spread |
| Volatility / options | implied/realized mismatch or skew/term structure edge | option chain, IV, realized vol, OI, liquidity |
| Hedging | reduce portfolio tail risk cheaply | correlation, beta, stress scenarios, hedge cost |
| Factor / macro | regime creates systematic mispricing or protection | macro series, factor exposure, regime history |
| Insider / ownership | informed ownership change is informative | Form 4/ownership filings, persistence |
| Institutional / 13F | capital allocation changes that persist | holdings and filing changes |
| Buybacks / capital return | shrinking share count or capital distribution changes value | filings, buyback authorization/execution |
| Restructuring / turnaround | self-help changes earnings power | debt, segments, guidance, operating metrics |
| Sentiment dislocation | crowding becomes mispriced relative to fundamentals | Stocktwits + independent fundamentals |
| Momentum / mean reversion | price behavior contains incremental information | clean historical data, regime controls |
| Source-disagreement | credible sources disagree in an exploitable way | timestamped multi-source observations |
| Instrument substitution | same thesis better expressed with another instrument | shares/options/spreads/ETF/hedge economics |

For every family, require a falsifiable mechanism, counter-hypothesis, portfolio-fit test and best counterfactual. A family is promoted only after evidence shows it adds decision value beyond the existing process.

## Variants and venue-specific families

Variants sit under a family as `strategy/<family>/<variant>` in TREE records
(see `RESEARCH_METHOD.md`). New families outside both lists are welcome when
the mechanism is plausible.

| Variant | Family | Mechanism | Preferred evidence |
|---|---|---|---|
| Congressional trades | insider_ownership | disclosed trades by legislators may carry information despite the reporting lag | periodic transaction reports, lag-adjusted returns |
| Activist stakes | insider_ownership | an activist's 13D precedes changes in capital allocation | 13D filings, activist track record |
| Social / consumer-trend arbitrage | sentiment_dislocation | a product or trend is visible in public behaviour before reported numbers | search, app and social data, then the next reported quarter |
| Post-earnings drift | event_driven | prices under-react to earnings surprises | surprise history, estimate revisions |
| Index inclusion and rebalancing | special_situations | forced index buying and selling around changes | index rules, announcement and effective dates |
| Spin-offs | special_situations | forced selling by holders who cannot keep the new entity | Form 10, holder base |
| Merger arbitrage | special_situations | deal spread versus completion probability | merger agreement, regulatory path |
| Covered calls on held shares | volatility_options | sell premium against shares already held | chain, IV versus realized, upside cost |
| Cash-secured puts / the wheel | volatility_options | sell premium on names the operator would own at the strike | chain, assignment economics, reserved cash |
| Rolls of short options | volatility_options | defend or improve a short option for a net credit or zero | chain at both expiries, credit arithmetic |
| Yield on reserved cash | factor_macro | cash held against obligations can earn a short-rate yield | T-bill or money-market terms, IBKR cash rules |
| Prediction-market mispricing | source_disagreement | event-contract prices diverge from independent base rates or other venues | contract rules, resolution source, fees, liquidity |
