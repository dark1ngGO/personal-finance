"use strict";

const byId = (id) => document.getElementById(id);
const month = byId("month");
const message = byId("message");
const importResult = byId("import-result");
const money = new Intl.NumberFormat("ru-RU", { style: "currency", currency: "RUB" });
const kindName = { income: "Доход", expense: "Расход" };
let latestLoad = 0;

async function api(path, options = {}) {
  const { data, ...request } = options;
  if (data !== undefined) {
    request.headers = { "Content-Type": "application/json" };
    request.body = JSON.stringify(data);
  }
  const response = await fetch(path, request);
  const payload = await response.json().catch(() => null);
  if (!response.ok) {
    const error = new Error(typeof payload?.detail === "string" ? payload.detail : "Запрос не выполнен. Проверьте введённые данные.");
    error.status = response.status;
    throw error;
  }
  return payload;
}

function notify(text, error = false) {
  message.textContent = text;
  message.classList.toggle("error", error);
  message.hidden = !text;
}

function showLogin() {
  latestLoad += 1;
  byId("dashboard").hidden = true;
  for (const form of byId("dashboard").querySelectorAll("form")) form.reset();
  month.value = month.defaultValue;
  byId("login").hidden = false;
  byId("logout").hidden = true;
  byId("username").textContent = "";
  importResult.hidden = true;
  importResult.textContent = "";
}

function fillSelect(select, items, placeholder, selected = select.value) {
  const options = [new Option(placeholder, ""), ...items.map(({ id, name }) => new Option(name, id))];
  select.replaceChildren(...options);
  const retained = options.some((option) => option.value === String(selected ?? ""));
  select.value = retained ? String(selected ?? "") : "";
  if (select.required && !select.value && items.length === 1) {
    select.value = String(items[0].id);
  }
}

function renderTable(id, rows, columns, emptyText) {
  const body = byId(id);
  const entries = rows.map((cells) => {
    const row = document.createElement("tr");
    for (const cell of cells) {
      const td = row.insertCell();
      td.append(cell);
    }
    return row;
  });
  if (!entries.length) {
    const row = document.createElement("tr");
    const td = row.insertCell();
    td.colSpan = columns;
    td.className = "empty";
    td.textContent = emptyText;
    entries.push(row);
  }
  body.replaceChildren(...entries);
}

function renderList(id, labels, emptyText) {
  const list = byId(id);
  list.replaceChildren(...(labels.length ? labels : [emptyText]).map((label) => {
    const entry = document.createElement("li");
    entry.textContent = label;
    return entry;
  }));
}

async function action(work) {
  notify("");
  try {
    await work();
    return true;
  } catch (error) {
    if (error.status === 401) showLogin();
    notify(error.message, true);
    return false;
  }
}

function renderSuggestions(suggestions, accounts) {
  byId("transfer-panel").hidden = !suggestions.length;
  byId("suggestions").replaceChildren(...suggestions.map((suggestion) => {
    const block = document.createElement("div");
    block.className = "suggestion";
    const details = document.createElement("p");
    const { debit, credit } = suggestion;
    details.textContent = `${money.format(Math.abs(Number(debit.amount)))} · ${accounts.get(debit.account_id)} → ${accounts.get(credit.account_id)}`;
    const dates = document.createElement("p");
    dates.textContent = `${debit.date} · ${debit.description} / ${credit.date} · ${credit.description}`;
    const accept = document.createElement("button");
    const decline = document.createElement("button");
    accept.type = decline.type = "button";
    accept.textContent = "Да";
    decline.textContent = "Нет";
    decline.className = "secondary";
    async function decide(accepted) {
      accept.disabled = decline.disabled = true;
      await action(async () => {
        await api(`/api/transfers/${suggestion.id}`, { method: "POST", data: { accepted } });
        await load();
        notify(accepted ? "Перевод подтверждён." : "Предложение отклонено.");
      });
      accept.disabled = decline.disabled = false;
    }
    accept.addEventListener("click", () => decide(true));
    decline.addEventListener("click", () => decide(false));
    block.append(details, dates, accept, decline);
    return block;
  }));
}

function categoryControl(operation, categories) {
  if (operation.transfer) return "Перевод";
  const select = document.createElement("select");
  select.setAttribute("aria-label", `Категория операции ${operation.description} от ${operation.date}`);
  const kind = Number(operation.amount) < 0 ? "expense" : "income";
  fillSelect(select, categories.filter((category) => category.kind === kind), "Без категории", operation.category_id);
  select.addEventListener("change", async () => {
    select.disabled = true;
    const updated = await action(async () => {
      await api(`/api/operations/${operation.id}`, {
        method: "PATCH",
        data: { category_id: select.value ? Number(select.value) : null },
      });
      await load();
    });
    if (!updated) select.value = operation.category_id ?? "";
    select.disabled = false;
  });
  return select;
}

function render(data) {
  const accounts = new Map(data.accounts.map(({ id, name }) => [id, name]));
  const categories = new Map(data.categories.map(({ id, name }) => [id, name]));
  const operationForm = byId("operation-form");
  byId("login").hidden = true;
  byId("logout").hidden = false;
  byId("dashboard").hidden = false;
  byId("username").textContent = data.username;
  byId("income").textContent = money.format(data.report.income);
  byId("expense").textContent = money.format(data.report.expense);
  renderTable("report", data.report.categories.map(({ name, kind, amount }) =>
    [name, kindName[kind], money.format(amount)]), 3, "За месяц нет записей.");
  renderTable("budgets", data.budgets.map(({ category_id, amount, spent, remaining }) =>
    [categories.get(category_id) ?? "Без категории", money.format(amount), money.format(spent),
      money.format(remaining)]), 4, "Лимиты ещё не заданы.");
  renderTable("operations", data.operations.map((operation) => [
    operation.date,
    operation.description,
    accounts.get(operation.account_id) ?? "—",
    categoryControl(operation, data.categories),
    money.format(operation.amount),
  ]), 5, "За месяц нет операций.");
  renderList("accounts", data.accounts.map(({ name }) => name), "Добавьте первый счёт.");
  renderList("categories", data.categories.map(({ name, kind }) => `${name} · ${kindName[kind]}`), "Добавьте первую категорию.");
  fillSelect(byId("import-form").elements.account_id, data.accounts, "Выберите счёт");
  fillSelect(operationForm.elements.account_id, data.accounts, "Выберите счёт");
  fillSelect(byId("budget-form").elements.category_id, data.categories.filter(({ kind }) => kind === "expense"), "Выберите категорию");
  function updateOperationCategories() {
    const amount = Number(operationForm.elements.amount.value);
    const kind = amount < 0 ? "expense" : "income";
    fillSelect(operationForm.elements.category_id,
      data.categories.filter((category) => !amount || category.kind === kind),
      "Без категории");
  }
  operationForm.elements.amount.oninput = updateOperationCategories;
  updateOperationCategories();
  renderSuggestions(data.suggestions, accounts);
}

async function load() {
  const currentLoad = ++latestLoad;
  const data = await api(`/api/state?month=${encodeURIComponent(month.value)}`);
  if (currentLoad === latestLoad) render(data);
}

function handleForm(id, submit) {
  const form = byId(id);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = form.querySelector("button");
    button.disabled = true;
    await action(() => submit(Object.fromEntries(new FormData(form)), form));
    button.disabled = false;
  });
}

function setOperationDate() {
  byId("operation-form").elements.date.value = `${month.value}-01`;
}

handleForm("login-form", async (data, form) => {
  await api("/api/login", { method: "POST", data });
  form.reset();
  setOperationDate();
  await load();
});
for (const kind of ["account", "category"]) {
  handleForm(`${kind}-form`, async (data, form) => {
    await api(`/api/${kind === "account" ? "accounts" : "categories"}`, { method: "POST", data });
    form.reset();
    await load();
  });
}
handleForm("operation-form", async (data, form) => {
  data.account_id = Number(data.account_id);
  data.category_id = data.category_id ? Number(data.category_id) : null;
  await api("/api/operations", { method: "POST", data });
  form.elements.amount.value = "";
  form.elements.description.value = "";
  form.elements.category_id.value = "";
  month.value = data.date.slice(0, 7);
  await load();
});
handleForm("budget-form", async (data) => {
  data.month = month.value;
  data.category_id = Number(data.category_id);
  await api("/api/budgets", { method: "PUT", data });
  await load();
});
handleForm("import-form", async ({ account_id, file }, form) => {
  importResult.hidden = true;
  const result = await api(`/api/import?account_id=${encodeURIComponent(account_id)}`, {
    method: "POST",
    headers: { "Content-Type": "text/csv" },
    body: file,
  });
  importResult.textContent = `Добавлено ${result.added}, пропущено ${result.skipped}.`;
  importResult.hidden = false;
  form.elements.file.value = "";
  await load();
});
month.addEventListener("change", () => {
  if (!month.reportValidity()) return;
  setOperationDate();
  action(load);
});
byId("logout").addEventListener("click", () => action(async () => {
  await api("/api/logout", { method: "POST", data: {} });
  showLogin();
}));

setOperationDate();
load().catch((error) => {
  showLogin();
  if (error.status !== 401) notify(error.message, true);
});
