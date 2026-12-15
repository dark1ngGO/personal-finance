import csv
import io
import re
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal


def parse_amount(value):
    if not re.fullmatch(r"[+-]?[0-9]{1,12}(?:\.[0-9]{1,2})?", value):
        raise ValueError("Введите сумму с точностью до копеек")
    return int(Decimal(value) * 100)


def money(cents):
    return f"{Decimal(cents) / 100:.2f}"


def parse_statement(body):
    stream = io.StringIO(body.decode("utf-8-sig"), newline="")
    reader = csv.reader(stream, delimiter=";", strict=True)
    if next(reader, None) != ["date", "amount", "description"]:
        raise ValueError("Ожидается заголовок date;amount;description")
    transactions = Counter()
    for row in reader:
        if len(row) != 3:
            raise ValueError(f"Строка {reader.line_num}: ожидалось три поля")
        day, amount, description = row
        try:
            if date.fromisoformat(day).isoformat() != day:
                raise ValueError
            cents = parse_amount(amount)
            if cents == 0 or not description.strip():
                raise ValueError
        except ValueError as exc:
            raise ValueError(f"Строка {reader.line_num}: неверная дата, сумма или описание") from exc
        transactions[day, cents, description] += 1
    return transactions


def import_statement(conn, account_id, transactions):
    added = 0
    for (day, amount, description), count in transactions.items():
        existing = conn.execute(
            "SELECT count(*) FROM operations WHERE account_id = ? AND date = ?"
            " AND amount = ? AND description = ? AND imported = 1",
            (account_id, day, amount, description),
        ).fetchone()[0]
        missing = max(0, count - existing)
        conn.executemany(
            "INSERT INTO operations(account_id, date, amount, description, imported)"
            " VALUES (?, ?, ?, ?, 1)",
            [(account_id, day, amount, description)] * missing,
        )
        added += missing
    return {"added": added, "skipped": sum(transactions.values()) - added}


def user_operations(conn, user_id):
    return conn.execute(
        "SELECT o.* FROM operations o JOIN accounts a ON a.id = o.account_id"
        " WHERE a.user_id = ? ORDER BY o.date DESC, o.id DESC", (user_id,),
    ).fetchall()


def transfer_state(conn, operations):
    ids = {row["id"] for row in operations}
    decisions = {(row["debit_id"], row["credit_id"]): row["accepted"] for row in conn.execute(
        "SELECT * FROM transfer_decisions"
    ) if row["debit_id"] in ids}
    confirmed = {item for pair, accepted in decisions.items() if accepted for item in pair}
    credits = defaultdict(list)
    dates = {row["id"]: date.fromisoformat(row["date"]) for row in operations}
    for row in operations:
        if row["amount"] > 0 and row["id"] not in confirmed:
            credits[row["amount"]].append(row)
    candidates = []
    for debit in operations:
        if debit["amount"] >= 0 or debit["id"] in confirmed:
            continue
        for credit in credits[-debit["amount"]]:
            pair = debit["id"], credit["id"]
            distance = abs((dates[pair[0]] - dates[pair[1]]).days)
            if debit["account_id"] != credit["account_id"] and distance <= 3 and pair not in decisions:
                candidates.append((distance, *pair))
    used = set(confirmed)
    suggestions = []
    for _, debit, credit in sorted(candidates):
        if debit not in used and credit not in used:
            suggestions.append((debit, credit))
            used.update((debit, credit))
    return confirmed, suggestions


def operation_json(row, confirmed):
    return {**dict(row), "amount": money(row["amount"]), "transfer": row["id"] in confirmed}


def monthly_state(conn, user_id, month):
    accounts = conn.execute(
        "SELECT id, name FROM accounts WHERE user_id = ? ORDER BY id", (user_id,),
    ).fetchall()
    categories = conn.execute(
        "SELECT id, name, kind FROM categories WHERE user_id = ? ORDER BY id", (user_id,),
    ).fetchall()
    names = {row["id"]: row["name"] for row in categories}
    operations = user_operations(conn, user_id)
    confirmed, pairs = transfer_state(conn, operations)
    serialized = {row["id"]: operation_json(row, confirmed) for row in operations}
    monthly = [row for row in operations if row["date"].startswith(month + "-")]
    totals = Counter()
    breakdown = Counter()
    for row in monthly:
        if row["id"] in confirmed:
            continue
        kind = "income" if row["amount"] > 0 else "expense"
        totals[kind] += abs(row["amount"])
        breakdown[kind, row["category_id"]] += abs(row["amount"])
    budgets = conn.execute(
        "SELECT b.category_id, b.amount FROM budgets b JOIN categories c ON c.id = b.category_id"
        " WHERE c.user_id = ? AND b.month = ? ORDER BY c.id", (user_id, month),
    )
    return {
        "accounts": list(map(dict, accounts)),
        "categories": list(map(dict, categories)),
        "operations": [serialized[row["id"]] for row in monthly],
        "suggestions": [
            {"id": f"{debit}-{credit}", "debit": serialized[debit], "credit": serialized[credit]}
            for debit, credit in pairs
        ],
        "budgets": [
            {
                "category_id": row["category_id"],
                "amount": money(row["amount"]),
                "spent": money(breakdown["expense", row["category_id"]]),
                "remaining": money(row["amount"] - breakdown["expense", row["category_id"]]),
            }
            for row in budgets
        ],
        "report": {
            "income": money(totals["income"]), "expense": money(totals["expense"]),
            "categories": [
                {"kind": kind, "name": names.get(category, "Без категории"), "amount": money(amount)}
                for (kind, category), amount in breakdown.items()
            ],
        },
    }
