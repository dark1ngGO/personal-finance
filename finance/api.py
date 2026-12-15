import csv
import secrets
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Body, Cookie, Depends, FastAPI, HTTPException, Query, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, StringConstraints

from .db import database, initialize
from .domain import (
    import_statement,
    monthly_state,
    parse_amount,
    parse_statement,
    transfer_state,
    user_operations,
)

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Month = Annotated[str, StringConstraints(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")]


@asynccontextmanager
async def lifespan(app):
    initialize()
    yield


app = FastAPI(title="Личные финансы", version="1", lifespan=lifespan)


class Login(BaseModel):
    username: str
    password: str


class Account(BaseModel):
    name: Name


class Category(Account):
    kind: Literal["income", "expense"]


class Classification(BaseModel):
    category_id: int | None = None


class Operation(Classification):
    account_id: int
    date: date
    amount: str
    description: Name


class Budget(BaseModel):
    month: Month
    category_id: int
    amount: str


class Decision(BaseModel):
    accepted: bool


def current_user(finance_session: Annotated[str | None, Cookie()] = None):
    with database() as conn:
        user = conn.execute(
            "SELECT u.id, u.username FROM users u JOIN sessions s ON s.user_id = u.id"
            " WHERE s.token = ?", (finance_session,),
        ).fetchone()
    if user is None:
        raise HTTPException(401, "Войдите в приложение")
    return user


User = Annotated[dict, Depends(current_user)]


def account_for(conn, user, account_id):
    if conn.execute(
        "SELECT id FROM accounts WHERE id = ? AND user_id = ?", (account_id, user["id"]),
    ).fetchone() is None:
        raise HTTPException(404, "Счёт не найден")


def category_for(conn, user, category_id, kind):
    if category_id is not None and conn.execute(
        "SELECT id FROM categories WHERE id = ? AND user_id = ? AND kind = ?",
        (category_id, user["id"], kind),
    ).fetchone() is None:
        raise HTTPException(422, "Выберите категорию нужного типа")


def amount_in_cents(amount):
    try:
        return parse_amount(amount)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/login")
def login(data: Login, response: Response):
    with database() as conn:
        user = conn.execute("SELECT * FROM users WHERE username = ?", (data.username,)).fetchone()
        if user is None or not secrets.compare_digest(user["password"].encode(), data.password.encode()):
            raise HTTPException(401, "Неверный логин или пароль")
        token = secrets.token_urlsafe(32)
        conn.execute("INSERT INTO sessions VALUES (?, ?)", (token, user["id"]))
    response.set_cookie("finance_session", token, httponly=True)
    return {"username": user["username"]}


@app.post("/api/logout")
def logout(response: Response, finance_session: Annotated[str | None, Cookie()] = None):
    with database() as conn:
        conn.execute("DELETE FROM sessions WHERE token = ?", (finance_session,))
    response.delete_cookie("finance_session")
    return {"ok": True}


@app.get("/api/state")
def state(user: User, month: Month = "2026-09"):
    with database() as conn:
        return {"username": user["username"], **monthly_state(conn, user["id"], month)}


@app.post("/api/accounts", status_code=201)
def add_account(data: Account, user: User):
    with database() as conn:
        result = conn.execute(
            "INSERT INTO accounts(user_id, name) VALUES (?, ?) ON CONFLICT DO NOTHING",
            (user["id"], data.name),
        )
        if result.rowcount == 0:
            raise HTTPException(409, "Счёт с таким названием уже есть")
        return {"id": result.lastrowid}


@app.post("/api/categories", status_code=201)
def add_category(data: Category, user: User):
    with database() as conn:
        result = conn.execute(
            "INSERT INTO categories(user_id, name, kind) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
            (user["id"], data.name, data.kind),
        )
        if result.rowcount == 0:
            raise HTTPException(409, "Категория с таким названием и типом уже есть")
        return {"id": result.lastrowid}


@app.post("/api/operations", status_code=201)
def add_operation(data: Operation, user: User):
    amount = amount_in_cents(data.amount)
    if amount == 0:
        raise HTTPException(422, "Сумма операции должна быть ненулевой")
    with database() as conn:
        account_for(conn, user, data.account_id)
        category_for(conn, user, data.category_id, "income" if amount > 0 else "expense")
        result = conn.execute(
            "INSERT INTO operations(account_id, date, amount, description, category_id) VALUES (?, ?, ?, ?, ?)",
            (data.account_id, data.date.isoformat(), amount, data.description, data.category_id),
        )
        return {"id": result.lastrowid}


@app.patch("/api/operations/{operation_id}")
def classify(operation_id: int, data: Classification, user: User):
    with database() as conn:
        operation = conn.execute(
            "SELECT o.amount FROM operations o JOIN accounts a ON a.id = o.account_id"
            " WHERE o.id = ? AND a.user_id = ?", (operation_id, user["id"]),
        ).fetchone()
        if operation is None:
            raise HTTPException(404, "Операция не найдена")
        category_for(conn, user, data.category_id, "income" if operation["amount"] > 0 else "expense")
        conn.execute("UPDATE operations SET category_id = ? WHERE id = ?", (data.category_id, operation_id))
    return {"ok": True}


@app.put("/api/budgets")
def save_budget(data: Budget, user: User):
    amount = amount_in_cents(data.amount)
    if amount < 0:
        raise HTTPException(422, "Лимит должен быть неотрицательным")
    with database() as conn:
        category_for(conn, user, data.category_id, "expense")
        conn.execute(
            "INSERT INTO budgets VALUES (?, ?, ?) ON CONFLICT(month, category_id)"
            " DO UPDATE SET amount = excluded.amount", (data.month, data.category_id, amount),
        )
    return {"ok": True}


@app.post("/api/import")
def import_csv(user: User, account_id: Annotated[int, Query()], body: Annotated[bytes, Body(media_type="text/csv")]):
    try:
        transactions = parse_statement(body)
    except UnicodeDecodeError as exc:
        raise HTTPException(422, "Сохраните выписку в UTF-8") from exc
    except (ValueError, csv.Error) as exc:
        raise HTTPException(422, str(exc)) from exc
    with database() as conn:
        account_for(conn, user, account_id)
        return import_statement(conn, account_id, transactions)


@app.post("/api/transfers/{pair_id}")
def decide_transfer(pair_id: str, data: Decision, user: User):
    with database() as conn:
        _, pairs = transfer_state(conn, user_operations(conn, user["id"]))
        pair = next((pair for pair in pairs if f"{pair[0]}-{pair[1]}" == pair_id), None)
        if pair is None:
            raise HTTPException(409, "Предложение изменилось. Обновите список")
        conn.execute("INSERT INTO transfer_decisions VALUES (?, ?, ?)", (*pair, data.accepted))
    return {"ok": True}


app.mount("/", StaticFiles(directory=Path(__file__).resolve().parents[1] / "static", html=True), name="frontend")
