"""Small server-rendered SVG charts for the overview, plus the statistics behind the A/B chart.

No JavaScript library: each chart is an SVG string whose marks carry a `data-tip` that app.js turns
into a tooltip, and every chart has a table view, so nothing depends on hovering. Colours come from
CSS variables (style.css), validated for colour-blind readers in light and dark mode. Labels are
escaped here; the tooltip script inserts them as text only.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from markupsafe import Markup, escape


def _tip(*parts: str) -> str:
    return str(escape("|".join(p.replace("|", "/") for p in parts)))


def _fmt(n: float) -> str:
    return f"{n:,.0f}"


def _nice_max(value: float) -> int:
    """A round axis maximum at or above `value`: 1, 2, 5, 10, 20, 50..."""
    if value <= 0:
        return 1
    power = 10 ** math.floor(math.log10(value))
    for step in (1, 2, 5, 10):
        if value <= step * power:
            return int(step * power) if step * power >= 1 else 1
    return int(10 * power)


def _ticks(top: int) -> list[int]:
    """Evenly spaced, round tick values from 0 to `top` (a _nice_max value)."""
    if top <= 5:
        return list(range(0, top + 1))
    return [0, top // 2, top] if top % 2 == 0 else [0, top]


def _top_rounded_bar(x: float, y: float, w: float, h: float, r: float = 4) -> str:
    """A column with a rounded data end (top) and a square base."""
    r = min(r, w / 2, h)
    return (f"M{x:.1f},{y + h:.1f} V{y + r:.1f} Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f} H{x + w - r:.1f} "
            f"Q{x + w:.1f},{y:.1f} {x + w:.1f},{y + r:.1f} V{y + h:.1f} Z")


def _right_rounded_bar(x: float, y: float, w: float, h: float, r: float = 4) -> str:
    """A horizontal bar with a rounded data end (right) and a square base (left)."""
    r = min(r, h / 2, w)
    return (f"M{x:.1f},{y:.1f} H{x + w - r:.1f} Q{x + w:.1f},{y:.1f} {x + w:.1f},{y + r:.1f} "
            f"V{y + h - r:.1f} Q{x + w:.1f},{y + h:.1f} {x + w - r:.1f},{y + h:.1f} H{x:.1f} Z")


# ---- funnel ------------------------------------------------------------------------------


def funnel(stages: list[tuple[str, int]]) -> Markup:
    """Horizontal bars, one per pipeline stage, all on one scale, value at each bar's end."""
    width, label_w, row, bar = 560, 168, 32, 18
    plot_w = width - label_w - 56
    top = max((v for _, v in stages), default=0) or 1
    height = row * len(stages) + 6
    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="Pipeline from jobs found to interviews">']
    previous = None
    for i, (label, value) in enumerate(stages):
        y = i * row + (row - bar) / 2 + 3
        w = max(2.0, plot_w * value / top) if value else 0
        share = f"{100 * value / previous:.0f}% of the stage above" if previous else "first stage"
        tip = _tip(label, f"Count:{_fmt(value)}", f"Conversion:{share}")
        parts.append(f'<text class="lbl" x="{label_w - 10}" y="{y + bar / 2 + 4:.1f}" text-anchor="end">{escape(label)}</text>')
        parts.append(f'<rect class="hit" x="{label_w}" y="{i * row + 3}" width="{plot_w + 50}" height="{row}" '
                     f'data-tip="{tip}" data-key="--funnel" tabindex="0"/>')
        if w:
            parts.append(f'<path class="funnel-bar" d="{_right_rounded_bar(label_w, y, w, bar)}" pointer-events="none"/>')
        parts.append(f'<text class="val" x="{label_w + w + 6:.1f}" y="{y + bar / 2 + 4:.1f}" pointer-events="none">'
                     f'{_fmt(value)}</text>')
        previous = value or None
    parts.append(f'<line class="axis" x1="{label_w}" x2="{label_w}" y1="2" y2="{height - 2}"/>')
    parts.append("</svg>")
    return Markup("".join(parts))


# ---- weekly activity -----------------------------------------------------------------------


@dataclass
class Week:
    start: date
    sent: int = 0
    replies: int = 0


def weeks_of(sent_times: list[datetime], reply_times: list[datetime], today: date, count: int = 8) -> list[Week]:
    """Counts per week (Monday to Sunday, local time) for the last `count` weeks, oldest first."""
    monday = today - timedelta(days=today.weekday())
    weeks = [Week(monday - timedelta(weeks=count - 1 - i)) for i in range(count)]
    for times, attr in ((sent_times, "sent"), (reply_times, "replies")):
        for moment in times:
            day = moment.date()
            for week in weeks:
                if week.start <= day < week.start + timedelta(days=7):
                    setattr(week, attr, getattr(week, attr) + 1)
                    break
    return weeks


def weekly_columns(weeks: list[Week]) -> Markup:
    """Grouped columns per week: emails sent and responses received."""
    width, height, left, bottom, top_pad = 560, 210, 34, 26, 12
    plot_w, plot_h = width - left - 8, height - bottom - top_pad
    top = _nice_max(max([w.sent for w in weeks] + [w.replies for w in weeks] + [1]))
    ticks = _ticks(top)
    band = plot_w / len(weeks)
    col = min(20.0, (band - 14) / 2)
    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="Emails sent and responses per week">']
    for t in ticks:
        y = top_pad + plot_h * (1 - t / top)
        parts.append(f'<line class="{"axis" if t == 0 else "grid"}" x1="{left}" x2="{width - 8}" y1="{y:.1f}" y2="{y:.1f}"/>')
        parts.append(f'<text x="{left - 6}" y="{y + 4:.1f}" text-anchor="end">{t}</text>')
    for i, week in enumerate(weeks):
        x0 = left + i * band + (band - (2 * col + 2)) / 2
        label = week.start.strftime("%d %b")
        tip = _tip(f"Week of {week.start:%a %d %b}", f"Sent:{week.sent}", f"Responses:{week.replies}")
        parts.append(f'<rect class="hit" x="{left + i * band:.1f}" y="{top_pad}" width="{band:.1f}" height="{plot_h}" '
                     f'data-tip="{tip}" tabindex="0"/>')
        for j, (value, cls) in enumerate(((week.sent, "s1"), (week.replies, "s2"))):
            if value:
                h = plot_h * value / top
                x = x0 + j * (col + 2)  # the 2px surface gap between touching columns
                parts.append(f'<path class="{cls}" d="{_top_rounded_bar(x, top_pad + plot_h - h, col, h)}" '
                             f'pointer-events="none"/>')
        parts.append(f'<text x="{left + i * band + band / 2:.1f}" y="{height - 8}" text-anchor="middle">{label}</text>')
    parts.append("</svg>")
    return Markup("".join(parts))


# ---- the experiment ------------------------------------------------------------------------


def wilson(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval for a proportion; (0, 0) when there is no data."""
    if n <= 0:
        return 0.0, 0.0
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def fisher_exact(a: int, b: int, c: int, d: int) -> float:
    """Two-sided p-value of Fisher's exact test on [[a, b], [c, d]]: right for small counts."""
    n1, n2, k, total = a + b, c + d, a + c, a + b + c + d
    if total == 0 or n1 == 0 or n2 == 0:
        return 1.0

    def prob(x: int) -> float:
        return math.comb(n1, x) * math.comb(n2, k - x) / math.comb(total, k)

    observed = prob(a)
    low, high = max(0, k - n2), min(k, n1)
    return min(1.0, sum(p for x in range(low, high + 1) if (p := prob(x)) <= observed * (1 + 1e-9)))


@dataclass
class Arm:
    variant: str
    replied: int
    delivered: int

    @property
    def rate(self) -> float:
        return self.replied / self.delivered if self.delivered else 0.0


def experiment_verdict(late: Arm, early: Arm) -> str:
    """One plain sentence on what the experiment shows so far."""
    if late.delivered + early.delivered == 0:
        return "No emails delivered yet, so there is nothing to compare."
    if min(late.delivered, early.delivered) < 10:
        return (f"Too early to tell: {late.delivered} and {early.delivered} delivered. "
                "Each version needs a few dozen before a difference means much.")
    p = fisher_exact(late.replied, late.delivered - late.replied, early.replied, early.delivered - early.replied)
    if p >= 0.05:
        return (f"No clear difference yet (Fisher's exact test p = {p:.2f}). "
                "The intervals overlap; keep sending both.")
    leader = late if late.rate > early.rate else early
    return (f"{leader.variant.replace('_', ' ')} is ahead: {100 * leader.rate:.0f}% replied "
            f"(p = {p:.3f}). Worth confirming over more sends before switching.")


def interval_chart(rows: list[tuple[str, list[Arm]]], variants: list[str]) -> Markup:
    """Dot-and-whisker: reply rate with its 95% interval, per role, one row per variant."""
    width, label_w, right = 560, 130, 64
    plot_w = width - label_w - right
    row_h, group_gap = 22, 14
    height = sum(len(arms) * row_h + group_gap for _, arms in rows) + 24
    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="Reply rate by email version, with 95% intervals">']
    base = height - 18
    for pct in (0, 25, 50, 75, 100):
        x = label_w + plot_w * pct / 100
        parts.append(f'<line class="{"axis" if pct == 0 else "grid"}" x1="{x:.1f}" x2="{x:.1f}" y1="4" y2="{base}"/>')
        parts.append(f'<text x="{x:.1f}" y="{height - 4}" text-anchor="middle">{pct}%</text>')
    y = 8
    for role_label, arms in rows:
        parts.append(f'<text class="lbl" x="{label_w - 10}" y="{y + row_h * len(arms) / 2 + 4:.1f}" '
                     f'text-anchor="end">{escape(role_label)}</text>')
        for arm in arms:
            cy = y + row_h / 2
            cls = "s1" if variants.index(arm.variant) % 2 == 0 else "s2"
            key = "--series-1" if cls == "s1" else "--series-2"
            low, high = wilson(arm.replied, arm.delivered)
            if arm.delivered:
                x1, x2 = label_w + plot_w * low, label_w + plot_w * high
                cx = label_w + plot_w * arm.rate
                parts.append(f'<line class="{cls}-stroke" x1="{x1:.1f}" x2="{x2:.1f}" y1="{cy:.1f}" y2="{cy:.1f}" '
                             f'stroke-width="2" stroke-linecap="round"/>')
                parts.append(f'<circle class="{cls} ring" cx="{cx:.1f}" cy="{cy:.1f}" r="5"/>')
                note = f"{arm.replied} of {arm.delivered}"
            else:
                note = "none sent"
            tip = _tip(f"{role_label}: {arm.variant.replace('_', ' ')}",
                       f"Replied:{note}" + (f" ({100 * arm.rate:.0f}%)" if arm.delivered else ""),
                       f"95% interval:{100 * low:.0f}% to {100 * high:.0f}%" if arm.delivered else "95% interval:–")
            parts.append(f'<rect class="hit" x="{label_w}" y="{y:.1f}" width="{plot_w + right}" height="{row_h}" '
                         f'data-tip="{tip}" data-key="{key}" tabindex="0"/>')
            parts.append(f'<text x="{width - 4}" y="{cy + 4:.1f}" text-anchor="end">{escape(note)}</text>')
            y += row_h
        y += group_gap
    parts.append("</svg>")
    return Markup("".join(parts))
