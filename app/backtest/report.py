"""Phase 9 report: compact results JSON, markdown tables and an SVG equity chart from run outputs."""

from __future__ import annotations

import json
from pathlib import Path

ORDER = ("hold", "buy_and_hold", "ema_cross", "ml_only", "smc_only", "ml_smc")
COLORS = {"hold": "#7f7f7f", "buy_and_hold": "#bcbd22", "ema_cross": "#1f77b4", "ml_only": "#9467bd",
          "smc_only": "#ff7f0e", "ml_smc": "#d62728"}


def _pct(x, nd=2):
    return "–" if x is None else f"{100 * x:+.{nd}f}%"


def _dd(x):
    return "–" if x is None else f"{100 * x:.2f}%"


def _num(x, nd=2):
    return "–" if x is None else f"{x:.{nd}f}"


def _ci(m):
    b = (m.get("uncertainty") or {}).get("bootstrap_mean_r")
    return "–" if not b else f"[{b['ci95'][0]:+.2f}, {b['ci95'][1]:+.2f}]"


def compact(results: list[dict]) -> dict:
    """Drop per-trade detail outside the test period and per-fill detail everywhere (sizes for git)."""
    out = []
    for r in results:
        r = dict(r)
        m = dict(r["metrics"])
        if r["period"] != "test":
            m.pop("daily_pnl", None)
            r.pop("trades", None)
        else:
            r["trades"] = [{k: v for k, v in t.items() if k != "exits"} |
                           {"exits": [{k: e.get(k) for k in ("reason", "price", "market_price", "quantity", "fee",
                                                              "fill_ts", "at_open", "ambiguous")}
                                      for e in t.get("exits", [])]}
                           for t in r.get("trades", [])]
        r["metrics"] = m
        out.append(r)
    return out


def _row(r) -> str:
    m = r["metrics"]
    return (f"| `{r['strategy']}` | {m['trades']} | {_pct(m['net_return'])} | {_pct(m['gross_return'])} | "
            f"{_num(m['win_rate'] and 100 * m['win_rate'], 1)}{'%' if m['win_rate'] is not None else ''} | "
            f"{_num(m['profit_factor'])} | {_num(m['expectancy_r'])} | {_ci(m)} | {_dd(m['max_drawdown'])} | "
            f"{_num(m['sharpe'])} | {_num(m['sortino'])} | {_num(m['calmar'])} | `{m['verdict']['code']}` |")


HEAD = ("| Strategy | Trades | Net | Gross | Win rate | PF | Mean R | 95% CI mean R | Max DD | Sharpe | Sortino | "
        "Calmar | Verdict |\n|---|---|---|---|---|---|---|---|---|---|---|---|---|")


def table(runs: list[dict], period: str, mode: str, variant: str = "configured") -> str:
    sel = [r for r in runs if r["period"] == period and r["mode"] == mode and r.get("variant", "configured") == variant]
    sel.sort(key=lambda r: ORDER.index(r["strategy"]))
    if not sel:
        return ""
    return "\n".join([HEAD] + [_row(r) for r in sel])


def svg_equity(runs: list[dict], path: Path, *, period: str = "test", mode: str = "spot", w: int = 900,
               h: int = 380) -> Path:
    sel = [r for r in runs if r["period"] == period and r["mode"] == mode and r.get("variant") == "configured"]
    series = {r["strategy"]: list(r["daily_equity"].items()) for r in sel}
    allv = [v for s in series.values() for _, v in s]
    lo, hi = min(allv), max(allv)
    n = max(len(s) for s in series.values())
    pad_l, pad_r, pad_t, pad_b = 70, 150, 30, 40

    def xy(i, v):
        x = pad_l + (w - pad_l - pad_r) * i / max(1, n - 1)
        y = pad_t + (h - pad_t - pad_b) * (1 - (v - lo) / (hi - lo or 1))
        return f"{x:.1f},{y:.1f}"

    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" font-family="sans-serif" '
             f'font-size="12"><rect width="100%" height="100%" fill="white"/>',
             f'<text x="{pad_l}" y="18" font-size="14">Equity, {period} period, {mode} mode '
             f'(10,000 USDT start; daily closes)</text>']
    for k in range(5):
        v = lo + (hi - lo) * k / 4
        y = pad_t + (h - pad_t - pad_b) * (1 - k / 4)
        parts.append(f'<line x1="{pad_l}" x2="{w - pad_r}" y1="{y:.1f}" y2="{y:.1f}" stroke="#eee"/>'
                     f'<text x="{pad_l - 6}" y="{y + 4:.1f}" text-anchor="end">{v:,.0f}</text>')
    dates = next(iter(series.values()))
    for i in (0, len(dates) // 2, len(dates) - 1):
        x = xy(i, lo).split(",")[0]
        parts.append(f'<text x="{x}" y="{h - 12}" text-anchor="middle">{dates[i][0]}</text>')
    for j, name in enumerate(s for s in ORDER if s in series):
        pts = " ".join(xy(i, v) for i, (_, v) in enumerate(series[name]))
        dash = ' stroke-dasharray="5,3"' if name == "smc_only" else ""
        parts.append(f'<polyline fill="none" stroke="{COLORS[name]}" stroke-width="1.6"{dash} points="{pts}"/>')
        parts.append(f'<rect x="{w - pad_r + 12}" y="{pad_t + 18 * j}" width="12" height="3" fill="{COLORS[name]}"/>'
                     f'<text x="{w - pad_r + 30}" y="{pad_t + 18 * j + 5}">{name}</text>')
    parts.append("</svg>")
    path.write_text("\n".join(parts) + "\n")
    return path


def write_report(results_path: str, out: str | None = None) -> str:
    data = json.loads(Path(results_path).read_text())
    runs = data["runs"]
    md = [f"# Phase 9 results tables (generated from `{Path(results_path).name}`)", ""]
    for period in ("test", "validation", "train"):
        for mode in ("spot", "futures"):
            t = table(runs, period, mode)
            if t:
                md += [f"## {period} / {mode}", "", t, ""]
    for period in ("test", "validation", "train"):
        for mode in ("spot", "futures"):
            t = table(runs, period, mode, "no_account_halts")
            if t:
                md += [f"## Diagnostic (no account halts): {period} / {mode}", "", t, ""]
    text = "\n".join(md)
    if out:
        Path(out).write_text(text + "\n")
    return text


__all__ = ["compact", "svg_equity", "table", "write_report"]
