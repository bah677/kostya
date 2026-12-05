"""Помесячная выручка клуба в текстовом формате Telegram."""


def _rub(amount):
    return f"{amount:,.0f}".replace(",", " ") + " ₽"


def format_club_revenue(rows):
    lines = ["<b>Выручка клуба</b>"]
    if not rows:
        return "\n".join(lines + ["Оплат пока нет."])
    peak = max(row["partial_amount"] for row in rows)
    day = rows[0]["cmp_day"]
    lines.append(f"С 1-го по {day}-е число каждого месяца")
    for row in rows:
        amount = row["partial_amount"]
        filled = round(10 * amount / peak) if peak else 0
        bar = "█" * filled + "░" * (10 - filled)
        delta = row["delta_amount"]
        diff = "" if delta is None else f" · Δ {('+' if delta > 0 else '−' if delta < 0 else '')}{_rub(abs(delta))}"
        lines.append(f"<code>{row['month']} {bar}</code> <b>{_rub(amount)}</b>{diff}")
    total = sum(row["total_amount"] for row in rows)
    lines.extend(["", f"<b>Всего за всё время · {_rub(total)}</b>"])
    return "\n".join(lines)
