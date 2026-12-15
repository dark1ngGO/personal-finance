from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from finance.api import app

HEADER = "date;amount;description\n"


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("FINANCE_DB", str(tmp_path / "finance.sqlite3"))
    with TestClient(app) as client:
        assert client.get("/api/state").status_code == 401
        assert client.post("/api/login", json={"username": "demo", "password": "demo123"}).is_success
        yield client


def upload(client, account, rows):
    return client.post(
        f"/api/import?account_id={account}", content=(HEADER + rows).encode(),
        headers={"Content-Type": "text/csv"},
    )


def state(client, month="2026-09"):
    resp = client.get("/api/state", params={"month": month})
    assert resp.is_success, resp.text
    return resp.json()


def test_overlap_keeps_identical_purchases_and_is_idempotent(client):
    coffee = "2026-09-10;-180.00;Кофе\n"
    tea = "2026-09-11;-130.00;Чай\n"
    bus = "2026-09-09;-65.00;Автобус\n"
    assert upload(client, 1, bus + coffee * 2).json() == {"added": 3, "skipped": 0}
    assert upload(client, 1, coffee * 2 + tea).json() == {"added": 1, "skipped": 2}
    assert upload(client, 1, coffee * 2 + tea).json() == {"added": 0, "skipped": 3}
    assert upload(client, 2, coffee * 2).json() == {"added": 2, "skipped": 0}
    coffees = [op for op in state(client)["operations"] if op["description"] == "Кофе"]
    assert sum(op["account_id"] == 1 for op in coffees) == 2


def test_invalid_statement_does_not_insert_any_rows(client):
    valid = "2026-09-10;-180.00;Кофе\n"
    assert upload(client, 1, valid + "2026-02-31;99;Ошибка\n").status_code == 422
    assert upload(client, 1, valid).json() == {"added": 1, "skipped": 0}


def test_parallel_imports_do_not_duplicate(client):
    rows = "2026-09-10;-180.00;Кофе\n" * 2
    with ThreadPoolExecutor(max_workers=2) as pool:
        added = list(pool.map(lambda _: upload(client, 1, rows).json()["added"], range(2)))
    assert sorted(added) == [0, 2]


def test_cross_month_transfer_updates_report_and_budget(client):
    initial_sep = state(client)
    initial_oct = state(client, "2026-10")
    assert upload(client, 1, "2026-09-30;-5000;На накопительный\n").is_success
    assert state(client)["suggestions"] == []
    debit = state(client)["operations"][0]
    assert client.patch(f'/api/operations/{debit["id"]}', json={"category_id": 2}).is_success
    assert upload(client, 2, "2026-10-01;5000.00;С основной карты\n").is_success
    pair, = state(client)["suggestions"]
    assert pair["debit"]["id"] == debit["id"]
    assert state(client)["report"] != initial_sep["report"]
    assert state(client)["budgets"] != initial_sep["budgets"]
    assert state(client, "2026-10")["report"]["income"] == "5000.00"
    assert client.post(f'/api/transfers/{pair["id"]}', json={"accepted": True}).is_success
    assert state(client)["operations"][0]["transfer"] is True
    assert state(client)["report"] == initial_sep["report"]
    assert state(client)["budgets"] == initial_sep["budgets"]
    assert state(client, "2026-10")["report"] == initial_oct["report"]
    assert state(client)["suggestions"] == []


def test_refusal_persists_and_preserves_totals(client):
    assert upload(client, 1, "2026-09-27;-5000;Покупка\n").is_success
    assert upload(client, 2, "2026-09-28;5000;Возврат\n").is_success
    before = state(client)
    pair, = before["suggestions"]
    assert client.post(f'/api/transfers/{pair["id"]}', json={"accepted": False}).is_success
    assert state(client)["suggestions"] == []
    assert state(client)["report"] == before["report"]


def test_seed_persistence_and_user_isolation(client):
    assert sum(len(state(client, f"2026-{m:02d}")["operations"]) for m in range(4, 10)) == 240
    assert upload(client, 1, "2026-09-30;-5000;Моя операция\n").is_success
    with TestClient(app) as restarted:
        assert restarted.get("/openapi.json").is_success
        assert restarted.post("/api/login", json={"username": "demo", "password": "demo123"}).is_success
        assert len(state(restarted)["operations"]) == 41
        assert restarted.post("/api/login", json={"username": "empty", "password": "empty123"}).is_success
        empty = state(restarted)
        assert not empty["accounts"] and not empty["operations"] and not empty["categories"]
        assert upload(restarted, 1, "2026-09-30;5000;Чужой счёт\n").status_code == 404
        assert restarted.post("/api/logout").is_success
        assert restarted.get("/api/state").status_code == 401


def test_budget_remaining_retains_cents_with_large_totals(client):
    rows = "2026-10-10;-999999999999.99;Расход\n" * 26
    assert upload(client, 1, rows).json() == {"added": 26, "skipped": 0}
    operations = state(client, "2026-10")["operations"]
    for operation in operations:
        assert client.patch(
            f'/api/operations/{operation["id"]}', json={"category_id": 2},
        ).is_success
    assert client.put("/api/budgets", json={
        "month": "2026-10", "category_id": 2, "amount": "0.01",
    }).is_success
    budget, = state(client, "2026-10")["budgets"]
    assert budget["spent"] == "25999999999999.74"
    assert budget["remaining"] == "-25999999999999.73"
