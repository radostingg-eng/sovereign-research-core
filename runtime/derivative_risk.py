"""Deterministic option analytics and capital-reserve guards.

This module derives Greeks only from supplied observable inputs. It supports
Black-Scholes for equity-style options and Black-76 for options on futures.
When broker-reported IV is invalid, implied volatility may be recovered from
an observed bid/ask midpoint, provided the price is inside model no-arbitrage
bounds. When broker per-contract margin is unavailable, only explicitly
defined-risk structures may use their finite maximum loss as a capital
reserve. Naked short derivatives remain blocked.
"""
from __future__ import annotations

import math
from typing import Any, Mapping

_MIN_VOL = 1e-9
_MAX_VOL = 10.0
_MAX_ITER = 120
_PRICE_TOL = 1e-10


def _require_positive(name: str, value: float) -> float:
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name}_must_be_positive")
    return value


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _option_sign(right: str) -> int:
    right = str(right).upper()
    if right == "C":
        return 1
    if right == "P":
        return -1
    raise ValueError("right_must_be_C_or_P")


def _bs_price(
    spot: float, strike: float, time_years: float, rate: float,
    vol: float, right: str, dividend_yield: float = 0.0,
) -> float:
    sign = _option_sign(right)
    sqrt_t = math.sqrt(time_years)
    d1 = (
        math.log(spot / strike)
        + (rate - dividend_yield + 0.5 * vol * vol) * time_years
    ) / (vol * sqrt_t)
    d2 = d1 - vol * sqrt_t
    if sign == 1:
        return (
            spot * math.exp(-dividend_yield * time_years) * _norm_cdf(d1)
            - strike * math.exp(-rate * time_years) * _norm_cdf(d2)
        )
    return (
        strike * math.exp(-rate * time_years) * _norm_cdf(-d2)
        - spot * math.exp(-dividend_yield * time_years) * _norm_cdf(-d1)
    )


def _b76_price(
    forward: float, strike: float, time_years: float, rate: float,
    vol: float, right: str,
) -> float:
    sign = _option_sign(right)
    sqrt_t = math.sqrt(time_years)
    d1 = (math.log(forward / strike) + 0.5 * vol * vol * time_years) / (
        vol * sqrt_t
    )
    d2 = d1 - vol * sqrt_t
    discount = math.exp(-rate * time_years)
    if sign == 1:
        return discount * (
            forward * _norm_cdf(d1) - strike * _norm_cdf(d2)
        )
    return discount * (
        strike * _norm_cdf(-d2) - forward * _norm_cdf(-d1)
    )


def _price_bounds(
    underlying: float, strike: float, time_years: float, rate: float,
    right: str, *, model: str, dividend_yield: float = 0.0,
) -> tuple[float, float]:
    discount = math.exp(-rate * time_years)
    if model == "black76":
        discounted_underlying = underlying * discount
    else:
        discounted_underlying = underlying * math.exp(
            -dividend_yield * time_years
        )
    discounted_strike = strike * discount
    if _option_sign(right) == 1:
        return max(discounted_underlying - discounted_strike, 0.0), discounted_underlying
    return max(discounted_strike - discounted_underlying, 0.0), discounted_strike


def _implied_vol(
    price: float, underlying: float, strike: float, time_years: float,
    rate: float, right: str, *, model: str, dividend_yield: float = 0.0,
) -> float:
    if not math.isfinite(price) or price <= 0:
        raise ValueError("option_price_must_be_positive")
    low, high = _price_bounds(
        underlying, strike, time_years, rate, right,
        model=model, dividend_yield=dividend_yield,
    )
    if price < low - _PRICE_TOL or price > high + _PRICE_TOL:
        raise ValueError("option_price_outside_no_arbitrage_bounds")

    pricing = _b76_price if model == "black76" else _bs_price
    lo, hi = _MIN_VOL, _MAX_VOL
    p_lo = pricing(
        underlying, strike, time_years, rate, lo, right,
        **({"dividend_yield": dividend_yield} if model != "black76" else {}),
    )
    p_hi = pricing(
        underlying, strike, time_years, rate, hi, right,
        **({"dividend_yield": dividend_yield} if model != "black76" else {}),
    )
    if price <= p_lo + _PRICE_TOL:
        return lo
    if price >= p_hi - _PRICE_TOL:
        return hi
    for _ in range(_MAX_ITER):
        mid = 0.5 * (lo + hi)
        p_mid = pricing(
            underlying, strike, time_years, rate, mid, right,
            **({"dividend_yield": dividend_yield} if model != "black76" else {}),
        )
        if abs(p_mid - price) <= _PRICE_TOL:
            return mid
        if p_mid < price:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def equity_option_greeks(
    *, spot: float, strike: float, time_years: float, rate: float,
    vol: float, right: str, dividend_yield: float = 0.0,
) -> dict[str, float]:
    spot = _require_positive("spot", spot)
    strike = _require_positive("strike", strike)
    time_years = _require_positive("time_years", time_years)
    vol = _require_positive("vol", vol)
    sign = _option_sign(right)
    sqrt_t = math.sqrt(time_years)
    d1 = (
        math.log(spot / strike)
        + (rate - dividend_yield + 0.5 * vol * vol) * time_years
    ) / (vol * sqrt_t)
    d2 = d1 - vol * sqrt_t
    disc_q = math.exp(-dividend_yield * time_years)
    disc_r = math.exp(-rate * time_years)
    pdf = _norm_pdf(d1)
    if sign == 1:
        delta = disc_q * _norm_cdf(d1)
        theta_year = (
            -spot * disc_q * pdf * vol / (2.0 * sqrt_t)
            - rate * strike * disc_r * _norm_cdf(d2)
            + dividend_yield * spot * disc_q * _norm_cdf(d1)
        )
        rho_1pct = strike * time_years * disc_r * _norm_cdf(d2) / 100.0
    else:
        delta = -disc_q * _norm_cdf(-d1)
        theta_year = (
            -spot * disc_q * pdf * vol / (2.0 * sqrt_t)
            + rate * strike * disc_r * _norm_cdf(-d2)
            - dividend_yield * spot * disc_q * _norm_cdf(-d1)
        )
        rho_1pct = -strike * time_years * disc_r * _norm_cdf(-d2) / 100.0
    return {
        "delta": delta,
        "gamma": disc_q * pdf / (spot * vol * sqrt_t),
        "theta_per_day": theta_year / 365.0,
        "vega_per_1pct": spot * disc_q * pdf * sqrt_t / 100.0,
        "rho_per_1pct": rho_1pct,
    }


def futures_option_greeks(
    *, forward: float, strike: float, time_years: float, rate: float,
    vol: float, right: str,
) -> dict[str, float]:
    forward = _require_positive("forward", forward)
    strike = _require_positive("strike", strike)
    time_years = _require_positive("time_years", time_years)
    vol = _require_positive("vol", vol)
    sign = _option_sign(right)
    sqrt_t = math.sqrt(time_years)
    d1 = (math.log(forward / strike) + 0.5 * vol * vol * time_years) / (
        vol * sqrt_t
    )
    d2 = d1 - vol * sqrt_t
    discount = math.exp(-rate * time_years)
    pdf = _norm_pdf(d1)
    if sign == 1:
        delta = discount * _norm_cdf(d1)
        theta_year = (
            -discount * forward * pdf * vol / (2.0 * sqrt_t)
            + rate * discount * (
                forward * _norm_cdf(d1) - strike * _norm_cdf(d2)
            )
        )
    else:
        delta = -discount * _norm_cdf(-d1)
        theta_year = (
            -discount * forward * pdf * vol / (2.0 * sqrt_t)
            + rate * discount * (
                strike * _norm_cdf(-d2) - forward * _norm_cdf(-d1)
            )
        )
    return {
        "delta": delta,
        "gamma": discount * pdf / (forward * vol * sqrt_t),
        "theta_per_day": theta_year / 365.0,
        "vega_per_1pct": discount * forward * pdf * sqrt_t / 100.0,
        "rho_per_1pct": -time_years * _b76_price(
            forward, strike, time_years, rate, vol, right
        ) / 100.0,
    }


def derive_derivative_analytics(
    market: Mapping[str, Any],
    *,
    model: str,
    rate: float = 0.0,
    dividend_yield: float = 0.0,
) -> dict[str, Any]:
    """Return validated IV/Greeks, recovering IV from a valid market midpoint."""
    model = str(model).lower()
    if model not in {"blackscholes", "black76"}:
        raise ValueError("model_must_be_blackscholes_or_black76")
    underlying = _require_positive("underlying", float(market["underlying"]))
    strike = _require_positive("strike", float(market["strike"]))
    time_years = _require_positive("time_years", float(market["time_years"]))
    right = str(market["right"]).upper()
    _option_sign(right)

    direct_iv = market.get("implied_vol")
    iv_source = "broker_iv"
    try:
        iv = float(direct_iv)
        if not math.isfinite(iv) or iv <= 0:
            raise ValueError
    except (TypeError, ValueError):
        bid = market.get("bid")
        ask = market.get("ask")
        if bid is None or ask is None:
            raise ValueError("implied_vol_unavailable_and_no_valid_midpoint")
        bid, ask = float(bid), float(ask)
        if (
            not math.isfinite(bid) or not math.isfinite(ask)
            or bid <= 0 or ask <= 0 or bid > ask
        ):
            raise ValueError("invalid_bid_ask_for_iv_recovery")
        midpoint = (bid + ask) / 2.0
        iv = _implied_vol(
            midpoint, underlying, strike, time_years, rate, right,
            model=model, dividend_yield=dividend_yield,
        )
        iv_source = "midpoint_derived_iv"

    if model == "black76":
        greeks = futures_option_greeks(
            forward=underlying, strike=strike, time_years=time_years,
            rate=rate, vol=iv, right=right,
        )
    else:
        greeks = equity_option_greeks(
            spot=underlying, strike=strike, time_years=time_years,
            rate=rate, vol=iv, right=right, dividend_yield=dividend_yield,
        )
    return {
        "valid": True,
        "model": model,
        "implied_vol": iv,
        "iv_source": iv_source,
        **greeks,
    }


def derivative_capital_requirement(
    structure: Mapping[str, Any],
    *,
    broker_margin: float | None = None,
) -> dict[str, Any]:
    """Return broker margin or a finite defined-risk capital reserve."""
    if broker_margin is not None:
        margin = float(broker_margin)
        if math.isfinite(margin) and margin >= 0:
            return {
                "valid": True,
                "basis": "broker_margin",
                "capital_reserve": margin,
            }
    max_loss = structure.get("max_loss")
    defined_risk = structure.get("defined_risk") is True
    if defined_risk:
        try:
            loss = float(max_loss)
        except (TypeError, ValueError):
            loss = math.nan
        if math.isfinite(loss) and loss >= 0:
            return {
                "valid": True,
                "basis": "defined_risk_max_loss",
                "capital_reserve": loss,
            }
    return {
        "valid": False,
        "basis": "unknown",
        "blocker": "broker_margin_unavailable_and_structure_not_proven_defined_risk",
    }


def evaluate_derivative_expression(
    evidence: Mapping[str, Any],
) -> dict[str, Any]:
    """Combine Greek evidence and capital-reserve checks without choosing an action."""
    try:
        analytics = derive_derivative_analytics(
            evidence["market"],
            model=str(evidence["model"]),
            rate=float(evidence.get("rate", 0.0)),
            dividend_yield=float(evidence.get("dividend_yield", 0.0)),
        )
        capital = derivative_capital_requirement(
            evidence.get("structure") or {},
            broker_margin=evidence.get("broker_margin"),
        )
    except (KeyError, TypeError, ValueError) as error:
        return {"valid": False, "problems": [f"{type(error).__name__}:{error}"]}
    return {
        "valid": True,
        "analytics": analytics,
        "capital": capital,
        "ready": capital["valid"],
        "blockers": [] if capital["valid"] else [capital["blocker"]],
    }
