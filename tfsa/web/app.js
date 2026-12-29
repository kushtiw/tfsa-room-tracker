// The screen for everyday use. It only shows data and sends answers: every rule about room
// lives in the Python code. Text is always added with textContent, never as HTML, because
// descriptions come from uploaded files.

const main = document.querySelector("#main");
const dialog = document.querySelector("#dialog");
const message = document.querySelector("#message");

const KINDS = {
  contribution: "Contribution",
  withdrawal: "Withdrawal",
  transfer_in: "Transfer from another TFSA",
  transfer_out: "Transfer to another TFSA",
  unknown_in: "Money in, not identified",
  unknown_out: "Money out, not identified",
};
const CHOICES = ["contribution", "withdrawal", "transfer_in", "transfer_out"];
const isIncoming = (kind) => ["contribution", "transfer_in", "unknown_in"].includes(kind);

// --- Small helpers ------------------------------------------------------------------

/** Create an element: el("p", {class: "quiet"}, "Hello") */
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else if (name === "value") node.value = value;
    else node.setAttribute(name, value === true ? "" : value);
  }
  node.append(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

const cad = new Intl.NumberFormat("en-CA", { style: "currency", currency: "CAD" });
const money = (amount, currency = "CAD") =>
  currency === "CAD" ? cad.format(amount) : `${Number(amount).toFixed(2)} ${currency}`;

// Dates without a time are read as UTC and shown as UTC, so they never shift by a day.
const longDate = new Intl.DateTimeFormat("en-CA", { dateStyle: "medium", timeZone: "UTC" });
const day = (text) => longDate.format(new Date(`${text}T00:00:00Z`));
const moment = (text) =>
  new Intl.DateTimeFormat("en-CA", { dateStyle: "medium", timeStyle: "short" }).format(new Date(text));

function today() {
  const now = new Date();
  const two = (n) => String(n).padStart(2, "0");
  return `${now.getFullYear()}-${two(now.getMonth() + 1)}-${two(now.getDate())}`;
}

const plural = (count, one, many = `${one}s`) => `${count} ${count === 1 ? one : many}`;

let messageTimer;
function say(text) {
  message.textContent = text;
  clearTimeout(messageTimer);
  messageTimer = setTimeout(() => (message.textContent = ""), 8000);
}

// --- Talking to the app -------------------------------------------------------------

class Problem extends Error {
  constructor(status, detail) {
    super(explain(detail));
    this.status = status;
    this.detail = detail;
  }
}

function explain(detail) {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map(({ loc, msg }) => {
        const field = loc.filter((part) => typeof part === "string" && part !== "body").at(-1);
        return field ? `${field.replaceAll("_", " ")}: ${msg}` : msg;
      })
      .join(". ");
  }
  return detail?.message ?? "Something went wrong.";
}

async function api(method, path, body) {
  const isForm = body instanceof FormData;
  let response;
  try {
    response = await fetch(`/api${path}`, {
      method,
      headers: body && !isForm ? { "Content-Type": "application/json" } : {},
      body: isForm ? body : body && JSON.stringify(body),
    });
  } catch {
    throw new Problem(0, "The app is not running. Start it again, then reload this page.");
  }
  const text = await response.text();
  const data = text ? JSON.parse(text) : null;
  if (!response.ok) throw new Problem(response.status, data?.detail);
  return data;
}

/** A button that cannot be clicked twice while its work is running. */
function button(label, action, kind = "") {
  return el("button", {
    type: "button",
    class: kind,
    onclick: async (event) => {
      const clicked = event.currentTarget;
      clicked.disabled = true;
      try {
        await action();
      } catch (error) {
        say(error.message);
      } finally {
        clicked.disabled = false;
      }
    },
  }, label);
}

/** A form that shows its own errors. `save` gets the values, with blanks left out. */
function form(save, submitLabel, ...children) {
  const error = el("p", { class: "error", role: "alert", hidden: true });
  const submit = el("button", { class: "main" }, submitLabel);
  return el("form", {
    onsubmit: async (event) => {
      event.preventDefault();
      const target = event.currentTarget;
      error.hidden = true;
      submit.disabled = true;
      try {
        const values = Object.fromEntries(
          [...new FormData(target)].filter(([, value]) => value !== ""));
        await save(values, target);
      } catch (problem) {
        error.textContent = problem.message;
        error.hidden = false;
      } finally {
        submit.disabled = false;
      }
    },
  }, children, error, el("div", { class: "actions" }, submit));
}

const field = (label, props, hint) =>
  el("label", {}, label, hint && el("span", { class: "quiet small" }, hint), el("input", props));

const amountField = (label, props = {}, hint) =>
  field(label, { name: "amount", type: "number", min: "0.01", step: "0.01", inputmode: "decimal", ...props }, hint);

function choose(label, name, options, selected) {
  return el("label", {}, label, el("select", { name },
    Object.entries(options).map(([value, text]) =>
      el("option", { value, selected: value === String(selected) }, text))));
}

function openDialog(title, ...children) {
  dialog.replaceChildren(el("div", { class: "stack" },
    el("h2", { id: "dialog-title" }, title), children,
    el("div", { class: "actions" }, el("button", { type: "button", onclick: () => dialog.close() }, "Close"))));
  dialog.showModal();
}

/** Do something, close any dialog, then show the latest data. */
async function act(method, path, body, done) {
  const result = await api(method, path, body);
  if (dialog.open) dialog.close();
  await refresh();
  if (done) say(done);
  return result;
}

// --- Loading ------------------------------------------------------------------------

async function refresh() {
  let profile;
  try {
    profile = await api("GET", "/profile");
  } catch (problem) {
    if (problem.status !== 409) throw problem;
    show(false, setupProfile());
    return;
  }
  const accounts = await api("GET", "/accounts");
  if (!accounts.length) {
    show(false, setupAccount());
    return;
  }
  const [room, years, warnings, transactions, imports, reviews, figures] = await Promise.all(
    ["/room", "/years", "/warnings", "/transactions", "/imports", "/reviews", "/cra-figures"]
      .map((path) => api("GET", path)));
  const data = { profile, accounts, room, years, warnings, transactions, imports, reviews, figures };
  show(true, roomPanel(data), questions(data), upload(data), transactionList(data),
    yearList(data), importList(data), details(data));
}

function show(ready, ...sections) {
  document.querySelector("#nav").hidden = !ready;
  main.replaceChildren(...sections.filter(Boolean));
}

// --- First-time setup and details ---------------------------------------------------

function profileForm(profile, submitLabel, done) {
  const turned18 = (birth) => `${Number(birth.slice(0, 4)) + 18}-01-01`;
  const saved = profile?.residency ?? [];
  const isContinuous = !profile ||
    (saved.length === 1 && !saved[0].end && saved[0].start <= turned18(profile.date_of_birth));

  const period = ({ start = "", end = "" } = {}) => {
    const row = el("div", { class: "fields period" },
      field("Lived in Canada from", { type: "date", class: "start", value: start }),
      field("Until", { type: "date", class: "end", value: end ?? "" }, "Leave blank if you still do"),
      el("button", { type: "button", class: "plain danger", onclick: () => row.remove() }, "Remove period"));
    return row;
  };
  const periods = el("div", { class: "stack" }, (isContinuous ? [{}] : saved).map(period));
  const ranges = el("div", { class: "stack", hidden: isContinuous }, periods,
    el("div", {}, el("button", { type: "button", onclick: () => periods.append(period()) }, "Add another period")));
  const option = (value, text, checked) =>
    el("label", { class: "check" },
      el("input", { type: "radio", name: "continuous", value, checked, onchange: () => (ranges.hidden = value === "yes") }), text);

  return form(async (values) => {
    const residency = values.continuous === "yes"
      ? [{ start: turned18(values.date_of_birth) }]
      : [...periods.children].map((row) => ({
          start: row.querySelector(".start").value,
          end: row.querySelector(".end").value || null,
        }));
    if (!residency.length || residency.some((r) => !r.start)) {
      throw new Error("Enter the date each period started.");
    }
    await act("PUT", "/profile", { date_of_birth: values.date_of_birth, residency }, done);
  }, submitLabel,
  field("Birth date", { name: "date_of_birth", type: "date", required: true, max: today(), value: profile?.date_of_birth }),
  el("fieldset", {}, el("legend", {}, "Have you lived in Canada continuously since you turned 18?"),
    option("yes", "Yes", isContinuous), option("no", "No, or I moved here later", !isContinuous)),
  ranges);
}

const setupProfile = () => el("section", { class: "panel stack" },
  el("h2", {}, "Set up your tracker"),
  el("p", { class: "quiet" }, "Your birth date and time in Canada decide which years give you room. Everything stays on this computer."),
  profileForm(null, "Continue"));

const accountForm = (label, done) => form(
  (values) => act("POST", "/accounts", values, done), label,
  el("div", { class: "fields" },
    field("Institution", { name: "institution", required: true, maxlength: 100, value: "Wealthsimple" }),
    field("Name for this account", { name: "nickname", required: true, maxlength: 100, value: "TFSA" })));

const setupAccount = () => el("section", { class: "panel stack" },
  el("h2", {}, "Add your TFSA"),
  el("p", { class: "quiet" }, "If you have more than one, you can add the others later."),
  accountForm("Add TFSA"));

function details({ profile, accounts, figures }) {
  return el("section", { id: "details" }, el("h2", {}, "Your details"),
    el("div", { class: "stack" },
      el("div", { class: "panel stack" },
        el("h3", {}, "Room from CRA"),
        el("p", { class: "quiet" }, "Enter the January 1 figure from CRA My Account. It replaces the amount worked out from your history."),
        figures.length > 0 && el("ul", {}, figures.map((f) =>
          el("li", {}, `${money(f.amount)} for January 1, ${f.as_of_year}, looked up ${day(f.looked_up_on)}`))),
        form((values) => act("POST", "/cra-figures", values, "CRA figure saved."), "Save CRA figure",
          el("div", { class: "fields" },
            amountField("Room on January 1", { min: undefined, required: true }),
            field("Of the year", { name: "as_of_year", type: "number", min: 2009, max: today().slice(0, 4), required: true, value: today().slice(0, 4) }),
            field("Looked up on", { name: "looked_up_on", type: "date", required: true, max: today(), value: today() })))),
      el("div", { class: "panel stack" },
        el("h3", {}, "TFSAs"),
        el("ul", {}, accounts.map((a) => el("li", {}, accountName(a)))),
        el("details", {}, el("summary", {}, "Add another TFSA"), accountForm("Add TFSA", "TFSA added."))),
      el("details", { class: "panel" }, el("summary", {}, "Birth date and residency"),
        profileForm(profile, "Save details", "Details saved."))));
}

const accountName = (a) =>
  `${a.nickname}, ${a.institution}${a.external_id_ending ? ` (ending ${a.external_id_ending})` : ""}`;

// --- Room ---------------------------------------------------------------------------

function roomPanel({ room, figures }) {
  const over = Number(room.excess) > 0;
  const figure = figures.filter((f) => f.as_of_year <= Number(room.as_of.slice(0, 4)))
    .sort((a, b) => a.as_of_year - b.as_of_year || a.looked_up_on.localeCompare(b.looked_up_on)).at(-1);
  const basis = room.based_on === "cra_figure"
    ? `the CRA figure for January 1, ${figure.as_of_year}` : "your transaction history";
  const past = room.excess_periods.filter((p) => p.end);
  return el("section", { class: `panel room${over ? " over" : ""}`, "aria-label": "Your room" },
    el("p", {}, over ? "Over your limit by" : "You can still contribute"),
    el("p", { class: "figure" }, money(over ? room.excess : room.available_room)),
    el("p", { class: "quiet" }, over && `Since ${day(room.excess_since)}. `,
      `As of ${day(room.as_of)}, based on ${basis}.`),
    room.notes.length > 0 && el("ul", {}, room.notes.map((line) => el("li", {}, line))),
    past.length > 0 && el("details", {}, el("summary", {}, "Past over-contributions"),
      el("ul", {}, past.map((p) =>
        el("li", {}, `Up to ${money(p.peak)}, from ${day(p.start)} to ${day(p.end)}`)))));
}

// --- Questions ----------------------------------------------------------------------

const describe = (t) =>
  `${KINDS[t.kind]} of ${t.amount ? money(t.amount) : t.original_amount ? money(t.original_amount, t.currency) : "an unknown amount"} on ${day(t.transaction_date ?? t.posting_date)}`;

function card(title, ...children) {
  return el("div", { class: "panel ask stack" }, el("h3", {}, title), children);
}

function questions(data) {
  const byId = new Map(data.transactions.map((t) => [t.id, t]));
  const cards = [
    ...data.reviews.map((r) => reviewCard(r, byId)),
    ...data.room.missing_amounts.map((id) => amountCard(byId.get(id))),
    ...data.transactions.filter((t) =>
      ["transfer_in", "transfer_out"].includes(t.kind) && !t.transfer_id && !t.no_room_effect_reason)
      .map((t) => transferCard(t, data.transactions)),
    ...data.room.year_questions.map((id) => yearCard(byId.get(id))),
    ...data.warnings.map((w) => card(w.message,
      el("p", {}, "Check that nothing else is missing from that year. It is still marked complete."),
      el("div", { class: "actions" }, button("Dismiss", () => act("POST", `/warnings/${w.id}/dismiss`))))),
  ];
  if (!cards.length) return null;
  return el("section", { id: "questions" },
    el("h2", {}, `Needs your answer (${cards.length})`), el("div", { class: "stack" }, cards));
}

function reviewCard(review, byId) {
  const row = review.data;
  const cash = Number(row.net_cash_amount);
  const incoming = cash > 0 ? true : cash < 0 ? false : null;
  const amount = cash ? money(Math.abs(cash), row.currency) : "No amount given";
  const needsAmount = !cash || row.currency !== "CAD";
  const input = needsAmount && amountField("Value in Canadian dollars", {}, "You can also add this later");
  const keep = (body) => {
    const value = input && input.querySelector("input").value;
    return act("POST", `/reviews/${review.row_id}/keep`, value ? { ...body, amount: value } : body, "Answer saved.");
  };
  const kinds = CHOICES.filter((k) => incoming === null || isIncoming(k) === incoming);
  const label = [row.activity_type, row.activity_sub_type, row.description].filter((part) => part && part !== "-").join(", ");
  const matches = review.possible_matches;

  return card(matches.length ? "Is this one you already have?" : "What is this transaction?",
    el("p", {}, `${incoming === null ? "" : incoming ? "Money in: " : "Money out: "}${amount} on ${day(row.effective_date)}`),
    el("p", { class: "quiet" }, `Wealthsimple calls it “${label}”.`),
    matches.length > 0 && el("ul", { class: "matches" }, matches.map((id) =>
      el("li", {}, el("span", {}, byId.has(id) ? describe(byId.get(id)) : "A transaction you deleted"),
        button("Same transaction", () =>
          act("POST", `/reviews/${review.row_id}/merge`, { transaction_id: id }, "Counted once."))))),
    input,
    matches.length > 0 && !review.is_recognized && el("p", {}, "If it is separate, what is it?"),
    el("div", { class: "actions" },
      review.is_recognized
        ? button("Separate transaction", () => keep({}))
        : [kinds.map((k) => button(KINDS[k], () => keep({ kind: k }))),
           button("Doesn’t affect room", () => askReason((reason) => keep({ no_room_effect_reason: reason })))]),
    el("p", { class: "quiet small" }, incoming === false
      ? "Until you answer, this adds no room." : "Until you answer, this counts as using room."));
}

function askReason(save) {
  openDialog("Why doesn’t it affect room?",
    el("p", { class: "quiet" }, "For example, interest earned inside the TFSA. Be careful: a mistake here would show more room than you have."),
    form(({ reason }) => save(reason), "Save reason", field("Reason", { name: "reason", required: true, maxlength: 500 })));
}

const amountCard = (t) => card("What was this worth in Canadian dollars?",
  el("p", {}, describe(t)),
  form(({ amount }) => act("PATCH", `/transactions/${t.id}`, { amount }, "Value saved."), "Save value",
    amountField("Value in Canadian dollars", { required: true }, "Use the value on the day it moved")));

function transferCard(t, all) {
  const incoming = t.kind === "transfer_in";
  const other = all.filter((o) => o.kind === (incoming ? "transfer_out" : "transfer_in") && !o.transfer_id);
  const confirm = (pair) => act("POST", "/transfers", {
    [incoming ? "in_transaction_id" : "out_transaction_id"]: t.id,
    ...(pair && { [incoming ? "out_transaction_id" : "in_transaction_id"]: pair }),
  }, "Confirmed. This transfer does not affect room.");
  return card("Did the institutions move this directly?",
    el("p", {}, describe(t)),
    el("p", { class: "quiet" }, "A direct transfer between TFSAs does not affect room. Moving the money yourself does."),
    other.length > 0 && el("ul", { class: "matches" }, other.map((o) =>
      el("li", {}, el("span", {}, describe(o)), button("Same direct transfer", () => confirm(o.id))))),
    el("div", { class: "actions" },
      button(other.length ? "Direct, but not listed above" : "Yes, directly", () => confirm()),
      button("No, I moved it myself", () => act("PATCH", `/transactions/${t.id}`,
        { kind: incoming ? "contribution" : "withdrawal" }, "Answer saved."))));
}

function yearCard(t) {
  const dates = [t.transaction_date, t.posting_date].filter(Boolean);
  const first = dates[0];
  const year = Number(first.slice(0, 4));
  const years = dates.length === 2 ? dates.map((d) => Number(d.slice(0, 4))).sort()
    : first.slice(5, 7) === "12" ? [year, year + 1] : [year - 1, year];
  const effect = isIncoming(t.kind)
    ? "It uses room in the year the money reached your TFSA. If the wrong year is used, an over-contribution could be missed."
    : "It adds room back the year after the money left your TFSA. If the wrong year is used, room could be added too early.";
  return card("Which year does this count in?",
    el("p", {}, describe(t)), el("p", { class: "quiet" }, effect),
    el("div", { class: "actions" }, years.map((y) =>
      button(String(y), () => act("PATCH", `/transactions/${t.id}`, { confirmed_year: y }, `Counted in ${y}.`)))));
}

// --- Upload -------------------------------------------------------------------------

const accountOptions = (accounts) => Object.fromEntries(accounts.map((a) => [a.id, accountName(a)]));

function upload({ accounts }) {
  const send = async (account, file, ending) => {
    const body = new FormData();
    body.append("file", file);
    if (ending) body.append("account_ending", ending);
    let result;
    try {
      result = await api("POST", `/accounts/${account}/imports`, body);
    } catch (problem) {
      const endings = problem.detail?.account_endings;
      if (!endings) throw problem;
      openDialog("Which TFSA is this?",
        el("p", { class: "quiet" }, "The file covers several. Choose the one whose account number ends in:"),
        el("div", { class: "actions" }, endings.map((e) => button(e, () => send(account, file, e)))));
      return;
    }
    if (dialog.open) dialog.close();
    await refresh();
    const parts = [result.added.length ? `${plural(result.added.length, "transaction")} added` : "Nothing new added"];
    if (result.skipped.length) parts.push(`${result.skipped.length} already saved`);
    if (result.needs_review.length) parts.push(plural(result.needs_review.length, "needs your answer", "need your answer"));
    if (result.ignored) parts.push(`${plural(result.ignored, "row")} that ${result.ignored === 1 ? "doesn’t" : "don’t"} affect room`);
    if (result.other_accounts) parts.push(`${plural(result.other_accounts, "row")} from other accounts left out`);
    say(`${parts.join(", ")}.`);
  };
  return el("section", { id: "upload" }, el("h2", {}, "Add transactions"),
    el("div", { class: "panel stack" },
      form((values) => send(values.account ?? accounts[0].id, values.file), "Import file",
        el("div", { class: "fields" },
          accounts.length > 1 && choose("TFSA", "account", accountOptions(accounts)),
          field("Wealthsimple activities export", { name: "file", type: "file", accept: ".csv,text/csv", required: true },
            "Files can overlap. Nothing is counted twice."))),
      el("details", {}, el("summary", {}, "Enter one by hand"),
        form((values) => act("POST", "/transactions", { ...values, account_id: Number(values.account_id ?? accounts[0].id) }, "Transaction added."),
          "Add transaction",
          el("div", { class: "fields" },
            accounts.length > 1 && choose("TFSA", "account_id", accountOptions(accounts)),
            choose("Type", "kind", Object.fromEntries(CHOICES.map((k) => [k, KINDS[k]]))),
            amountField("Amount in Canadian dollars", { required: true }),
            field("Date", { name: "transaction_date", type: "date", required: true, min: "2009-01-01", max: today() }))))));
}

// --- History ------------------------------------------------------------------------

function transactionList({ transactions, accounts }) {
  const names = accountOptions(accounts);
  const sorted = transactions.toSorted((a, b) =>
    (b.transaction_date ?? b.posting_date).localeCompare(a.transaction_date ?? a.posting_date) || b.id - a.id);
  const note = (t) => [
    accounts.length > 1 && names[t.account_id],
    t.transfer_id && "Direct transfer, doesn’t affect room",
    t.no_room_effect_reason && `Doesn’t affect room: ${t.no_room_effect_reason}`,
    t.confirmed_year && `Counted in ${t.confirmed_year}`,
    t.source === "manual" && "Entered by you",
    t.source === "import" && t.user_edited && "Changed by you",
  ].filter(Boolean).join(". ");
  const amount = (t) => {
    const text = t.amount ? money(t.amount) : t.original_amount ? money(t.original_amount, t.currency) : "Not known";
    return t.amount || t.original_amount ? `${isIncoming(t.kind) ? "+" : "−"}${text}` : text;
  };
  return el("section", { id: "transactions" }, el("h2", {}, "Transactions"),
    !sorted.length
      ? el("p", { class: "quiet" }, "None yet. Import a file or enter one by hand.")
      : el("div", { class: "panel scroll" }, el("table", { class: "cards" },
        el("thead", {}, el("tr", {}, el("th", {}, "Date"), el("th", {}, "Type"),
          el("th", { class: "number" }, "Amount"), el("th", {}, el("span", { hidden: true }, "Actions")))),
        el("tbody", {}, sorted.map((t) => el("tr", {},
          el("td", { class: "date" }, day(t.transaction_date ?? t.posting_date)),
          el("td", { class: "wide" }, KINDS[t.kind], note(t) && el("div", { class: "quiet small" }, note(t))),
          el("td", { class: "number" }, amount(t)),
          el("td", { class: "wide" }, el("div", { class: "actions" },
            t.transfer_id && button("Undo transfer", () => act("DELETE", `/transfers/${t.transfer_id}`), "plain"),
            button("Edit", () => editDialog(t), "plain"),
            button("Delete", () => deleteDialog(t), "plain danger")))))))));
}

function editDialog(t) {
  const kinds = Object.fromEntries([...new Set([t.kind, ...CHOICES])].map((k) => [k, KINDS[k]]));
  openDialog("Edit transaction",
    form((values) => {
      const next = {
        kind: values.kind,
        amount: values.amount ?? null,
        transaction_date: values.transaction_date ?? null,
        no_room_effect_reason: values.no_room_effect_reason ?? null,
      };
      // Send only what changed, so an untouched field is never overwritten.
      const changes = Object.fromEntries(Object.entries(next).filter(([name, value]) =>
        name === "amount" ? Number(value) !== Number(t.amount) : value !== t[name]));
      if (!Object.keys(changes).length) return dialog.close();
      return act("PATCH", `/transactions/${t.id}`, changes, "Transaction saved.");
    }, "Save changes",
    choose("Type", "kind", kinds, t.kind),
    el("div", { class: "fields" },
      amountField("Amount in Canadian dollars", { value: t.amount ?? "" }),
      field("Date", { name: "transaction_date", type: "date", min: "2009-01-01", value: t.transaction_date ?? "" })),
    field("Why it doesn’t affect room", { name: "no_room_effect_reason", maxlength: 500, value: t.no_room_effect_reason ?? "" },
      "Leave blank for almost everything. A reason here means it is not counted.")));
}

const deleteDialog = (t) => openDialog("Delete this transaction?",
  el("p", {}, describe(t)),
  el("p", { class: "quiet" }, "It will no longer count, and importing the same file again will not bring it back."),
  el("div", {}, button("Delete transaction", () => act("DELETE", `/transactions/${t.id}`, undefined, "Transaction deleted."), "danger")));

const yearList = ({ years }) => el("section", { id: "years" }, el("h2", {}, "Years"),
  el("div", { class: "panel stack" },
    el("p", { class: "quiet" }, "Tick a year when all of its transactions are here, across every TFSA you have had. Include years when you did nothing."),
    el("div", { class: "years" }, years.map(({ year, confirmed_at }) =>
      el("label", { class: "check" }, el("input", {
        type: "checkbox", checked: Boolean(confirmed_at),
        onchange: async (event) => {
          const box = event.currentTarget;
          box.disabled = true;
          try {
            await act(box.checked ? "PUT" : "DELETE", `/years/${year}/confirmation`);
            [...document.querySelectorAll(".years label")].find((l) => l.textContent === String(year))
              ?.querySelector("input").focus();
          } catch (error) {
            box.checked = !box.checked;
            box.disabled = false;
            say(error.message);
          }
        },
      }), String(year))))));

function importList({ imports, accounts }) {
  if (!imports.length) return null;
  const names = accountOptions(accounts);
  return el("section", { id: "imports" }, el("h2", {}, "Imports"),
    el("div", { class: "panel scroll" }, el("table", { class: "cards" },
      el("tbody", {}, imports.toReversed().map((i) => el("tr", {},
        el("td", { class: "wide" }, i.filename,
          el("div", { class: "quiet small" }, [accounts.length > 1 && names[i.account_id],
            `Imported ${moment(i.uploaded_at)}`, i.undone_at && "Undone"].filter(Boolean).join(". "))),
        el("td", { class: "wide" }, !i.undone_at && el("div", { class: "actions" },
          button("Skipped rows", () => skippedDialog(i), "plain"),
          button("Undo import", () => undoDialog(i), "plain danger")))))))));
}

async function skippedDialog(record) {
  const rows = await api("GET", `/imports/${record.id}/skipped`);
  openDialog("Skipped rows",
    el("p", { class: "quiet" }, rows.length
      ? "These were already saved, so they were not counted again. Add one only if it was a separate transaction."
      : "Nothing was skipped in this import."),
    rows.length > 0 && el("ul", { class: "matches" }, rows.map(({ row_id, data }) =>
      el("li", {}, el("span", {}, `${data.description}: ${money(data.net_cash_amount || 0, data.currency)} on ${day(data.effective_date)}`),
        button("Add as separate", () => act("POST", `/rows/${row_id}/add`, undefined, "Transaction added."))))));
}

function undoDialog(record) {
  const undo = (discard) => act("POST", `/imports/${record.id}/undo`, { discard_changes: discard }, "Import undone.");
  openDialog("Undo this import?",
    el("p", {}, record.filename),
    el("p", { class: "quiet" }, "Its transactions will be removed, except any that another import also contains."),
    el("div", {}, button("Undo import", async () => {
      try {
        await undo(false);
      } catch (problem) {
        const changed = problem.detail?.changed_transactions;
        if (!changed) throw problem;
        openDialog("Lose your changes?",
          el("p", {}, `You edited, deleted or answered a question about ${plural(changed.length, "transaction")} from this import. Undoing it loses ${changed.length === 1 ? "that change" : "those changes"}.`),
          el("div", {}, button("Undo and lose changes", () => undo(true), "danger")));
      }
    }, "danger")));
}

refresh().catch((error) => main.replaceChildren(el("p", { class: "error" }, error.message)));
