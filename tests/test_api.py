"""Tests the web API on PostgreSQL. All data is made up."""

import unittest
from datetime import date
from unittest import mock

from .database import DatabaseTest  # Skips this file if packages are missing.
from .test_wealthsimple import make_csv, row

try:
    from fastapi.testclient import TestClient

    from tfsa.api import app as api
except ImportError:
    raise unittest.SkipTest("web packages are not installed; see README.md") from None

from sqlalchemy import event
from sqlalchemy.orm import Session

LOCAL = "http://127.0.0.1:8000"
PROFILE = {"date_of_birth": "1980-01-01", "residency": [{"start": "1980-01-01"}]}


class ApiTest(DatabaseTest):
    def setUp(self):
        super().setUp()

        def new_session():
            return Session(self.connection, join_transaction_mode="create_savepoint")

        self.client = TestClient(
            api.create_app(new_session), base_url=LOCAL, raise_server_exceptions=False)

    def call(self, method, path, expected=200, **extra):
        response = self.client.request(method, f"/api{path}", **extra)
        self.assertEqual(response.status_code, expected, response.text)
        return response.json() if response.content else None

    def set_up(self):
        self.call("PUT", "/profile", json=PROFILE)
        body = {"institution": "Wealthsimple", "nickname": "TFSA"}
        return self.call("POST", "/accounts", 201, json=body)["id"]

    def add(self, account, expected=201, **changes):
        body = {"account_id": account, "kind": "contribution", "amount": "500",
                "transaction_date": "2026-03-02"} | changes
        return self.call("POST", "/transactions", expected, json=body)

    def upload(self, account, *rows, expected=201, content=None, **form):
        files = {"file": ("a.csv", content or make_csv(*rows), "text/csv")}
        return self.call("POST", f"/accounts/{account}/imports", expected, files=files, data=form)

    def room(self, as_of="2026-12-01"):
        return self.call("GET", f"/room?as_of={as_of}")


class Protection(ApiTest):
    def status(self, method="GET", path="/api/accounts", **headers):
        names = {k.replace("_", "-"): v for k, v in headers.items()}
        return self.client.request(method, path, headers=names).status_code

    def test_other_websites_are_refused(self):
        self.set_up()
        for headers in (
            dict(host="evil.example"),
            dict(host="127.0.0.1.evil.example"),
            dict(host="localhost@evil.example"),
            dict(host="["),
            dict(origin="https://evil.example"),
            dict(origin="null"),
            dict(origin="http://127.0.0.1:3000"),  # Another program on this computer.
            dict(sec_fetch_site="cross-site"),
            dict(sec_fetch_site="same-site"),
        ):
            with self.subTest(headers):
                self.assertEqual(self.status(**headers), 403)
                self.assertEqual(self.status(path="/docs", **headers), 403)

    def test_own_pages_are_accepted(self):
        self.set_up()
        for headers in ({}, dict(host="localhost:8000"), dict(origin=LOCAL),
                        dict(sec_fetch_site="same-origin")):
            with self.subTest(headers):
                self.assertEqual(self.status(**headers), 200)

    def test_refused_change_is_not_saved(self):
        response = self.client.put(
            "/api/profile", json=PROFILE, headers={"origin": "https://evil.example"})
        self.assertEqual(response.status_code, 403)
        self.call("GET", "/profile", 409)

    def test_replies_are_not_cached_or_framed(self):
        for path in ("/docs", "/api/profile"):
            headers = self.client.get(path).headers
            self.assertEqual(headers["cache-control"], "no-store")
            self.assertEqual(headers["x-frame-options"], "DENY")

    def test_large_uploads_are_refused(self):
        account = self.set_up()
        self.upload(account, content=b"x" * (api.MAX_FILE_BYTES + 1), expected=413)
        self.upload(account, content=b"x" * (api.MAX_REQUEST_BYTES + 1), expected=413)


class Pages(ApiTest):
    def test_screen_is_served_and_loads_only_from_the_app(self):
        page = self.client.get("/")
        self.assertIn("/static/app.js", page.text)
        self.assertNotIn("http", page.text)
        self.assertIn("default-src 'self'", page.headers["content-security-policy"])
        for name, kind in (("app.js", "javascript"), ("style.css", "css")):
            file = self.client.get(f"/static/{name}")
            self.assertEqual(file.status_code, 200)
            self.assertIn(kind, file.headers["content-type"])

    def test_other_files_cannot_be_read(self):
        for path in ("/static/../api/app.py", "/static/%2e%2e/%2e%2e/.env", "/static/..%5c..%5c.env"):
            self.assertEqual(self.client.get(path).status_code, 404, path)


class Saving(ApiTest):
    def test_failed_save_is_not_reported_as_success(self):
        def fail(_session):
            raise RuntimeError("the final save failed")

        event.listen(Session, "before_commit", fail)
        try:
            self.call("PUT", "/profile", 500, json=PROFILE)
        finally:
            event.remove(Session, "before_commit", fail)
        self.call("GET", "/profile", 409)

    def test_error_undoes_the_whole_request(self):
        account = self.set_up()
        with mock.patch.object(api, "_transactions_out", side_effect=RuntimeError("private")):
            response = self.client.post("/api/transactions", json={
                "account_id": account, "kind": "contribution", "amount": "5",
                "transaction_date": "2026-03-02"})
        self.assertEqual(response.status_code, 500)
        self.assertNotIn("private", response.text)
        self.assertEqual(self.call("GET", "/transactions"), [])


class Setup(ApiTest):
    def test_profile_comes_first_and_can_be_corrected(self):
        self.call("GET", "/room", 409)
        self.set_up()
        self.assertEqual(self.room()["available_room"], "109000.00")
        self.call("PUT", "/profile", json=PROFILE | {"date_of_birth": "2008-05-01"})
        self.assertEqual(self.room()["available_room"], "7000.00")
        self.assertEqual(self.call("GET", "/profile")["date_of_birth"], "2008-05-01")

    def test_bad_input_is_explained(self):
        account = self.set_up()
        overlap = [{"start": "1980-01-01"}, {"start": "2000-01-01"}]
        self.call("PUT", "/profile", 422, json=PROFILE | {"residency": overlap})
        self.assertEqual(self.room()["available_room"], "109000.00")
        for changes in (dict(amount="-5"), dict(amount="1.005"), dict(kind="gift"),
                        dict(transaction_date=None), dict(transaction_date="2008-01-01"),
                        dict(currency="dollars"), dict(no_room_effect_reason=" "),
                        dict(ammount="5"), dict(amount="99999999999")):
            with self.subTest(changes):
                self.add(account, 422, **changes)
        self.add(2**62, 404)
        self.call("DELETE", f"/transactions/{2**64}", 422)
        self.call("GET", "/room?as_of=2028-01-01", 422)
        self.call("POST", "/accounts", 422, json={"institution": "a\x00b", "nickname": "x"})

    def test_cra_figure(self):
        self.set_up()
        body = {"as_of_year": 2026, "amount": "20000", "looked_up_on": "2026-01-05"}
        self.call("POST", "/cra-figures", 201, json=body)
        room = self.room()
        self.assertEqual((room["available_room"], room["based_on"], room["is_provisional"]),
                         ("20000.00", "cra_figure", True))
        self.assertEqual(room["difference_from_cra"], "89000.00")
        notes = " ".join(room["notes"])
        self.assertIn("Cautious estimate until then: $20,000.00", notes)
        self.assertIn("which alone gives $109,000.00", notes)
        self.assertEqual(len(self.call("GET", "/cra-figures")), 1)
        self.call("POST", "/cra-figures", 422, json=body | {"looked_up_on": "2025-12-01"})


class Tracking(ApiTest):
    def test_transaction_can_be_added_changed_and_deleted(self):
        account = self.set_up()
        txn = self.add(account)
        self.assertEqual((txn["amount"], txn["source"]), ("500.00", "manual"))
        path = f"/transactions/{txn['id']}"
        changed = self.call("PATCH", path, json={"amount": "600.50"})
        self.assertEqual((changed["amount"], changed["transaction_date"]),
                         ("600.50", "2026-03-02"))
        self.assertEqual(self.room()["available_room"], "108399.50")
        self.call("PATCH", path, 422, json={})
        self.call("PATCH", path, 422, json={"kind": None})
        self.call("PATCH", path, 422, json={"source": "import"})
        self.call("DELETE", path, 204)
        self.call("DELETE", path, 404)
        self.assertEqual(self.room()["available_room"], "109000.00")

    def test_excess_is_shown_with_its_note(self):
        self.call("PUT", "/profile", json=PROFILE | {"date_of_birth": "2008-05-01"})
        account = self.call("POST", "/accounts", 201,
                            json={"institution": "Bank", "nickname": "TFSA"})["id"]
        self.add(account, amount="8000")
        room = self.room()
        self.assertEqual((room["available_room"], room["excess"], room["excess_since"]),
                         ("0.00", "1000.00", "2026-03-02"))
        self.assertIn("1% per month", room["notes"][0])

    def test_years_and_warnings(self):
        account = self.set_up()
        self.call("PUT", "/years/2026/confirmation", 204)
        self.call("PUT", f"/years/{date.today().year + 1}/confirmation", 422)
        confirmed = [y["year"] for y in self.call("GET", "/years") if y["confirmed_at"]]
        self.assertEqual(confirmed, [2026])
        self.add(account)
        (warning,) = self.call("GET", "/warnings")
        self.assertIn("2026", warning["message"])
        self.call("POST", f"/warnings/{warning['id']}/dismiss", 204)
        self.assertEqual(self.call("GET", "/warnings"), [])
        self.call("DELETE", "/years/2026/confirmation", 204)
        self.assertIn(2026, self.room()["unconfirmed_years"])

    def test_transfer_can_be_confirmed_and_taken_back(self):
        account = self.set_up()
        txn = self.add(account, kind="transfer_in")
        self.assertEqual(self.room()["available_room"], "108500.00")
        transfer = self.call("POST", "/transfers", 201, json={"in_transaction_id": txn["id"]})
        self.assertEqual(self.room()["available_room"], "109000.00")
        self.assertEqual(self.call("GET", "/transactions")[0]["transfer_id"], transfer["id"])
        self.call("DELETE", f"/transfers/{transfer['id']}", 204)
        self.call("DELETE", f"/transfers/{transfer['id']}", 404)
        self.assertEqual(self.room()["available_room"], "108500.00")


class Imports(ApiTest):
    def test_import_skip_add_back_and_undo(self):
        account = self.set_up()
        first = self.upload(account, row())
        second = self.upload(account, row())
        self.assertEqual((len(first["added"]), len(second["skipped"])), (1, 1))
        self.assertEqual(self.call("GET", "/accounts")[0]["external_id_ending"], "0001")

        (skipped,) = self.call("GET", f"/imports/{second['import_id']}/skipped")
        self.assertEqual(skipped["data"]["account_id"], "…0001")
        self.call("POST", f"/rows/{skipped['row_id']}/add", 201)
        self.assertEqual(self.room()["available_room"], "108000.00")

        txn = self.call("GET", "/transactions")[0]["id"]
        self.call("PATCH", f"/transactions/{txn}", json={"amount": "700"})
        undo = f"/imports/{first['import_id']}/undo"
        problem = self.call("POST", undo, 409, json={})
        self.assertEqual(problem["detail"]["changed_transactions"], [txn])
        self.call("POST", undo, 204, json={"discard_changes": True})
        self.call("POST", undo, 404, json={})
        self.assertEqual(self.room()["available_room"], "108500.00")
        self.assertEqual([bool(i["undone_at"]) for i in self.call("GET", "/imports")],
                         [True, False])

    def test_questions(self):
        account = self.set_up()
        manual = self.add(account, transaction_date="2026-03-10")
        self.upload(account, row(), row("2026-06-01", "-200", description="Withdrawal"))
        near, unknown = self.call("GET", "/reviews")
        self.assertNotIn("FAKE00000001", str((near, unknown)))
        self.assertEqual(near["possible_matches"], [manual["id"]])
        self.assertFalse(unknown["is_recognized"])
        self.call("POST", f"/reviews/{near['row_id']}/merge", 204,
                  json={"transaction_id": manual["id"]})
        self.call("POST", f"/reviews/{unknown['row_id']}/keep", 422, json={})
        self.call("POST", f"/reviews/{unknown['row_id']}/keep", 204, json={"kind": "withdrawal"})
        self.assertEqual(self.call("GET", "/reviews"), [])
        self.assertEqual(self.room("2027-01-10")["available_room"], "116200.00")

    def test_file_with_several_accounts(self):
        account = self.set_up()
        rows = (row(), row(account_id="FAKE00000002"))
        problem = self.upload(account, *rows, expected=409)
        self.assertEqual(problem["detail"]["account_endings"], ["0001", "0002"])
        self.assertEqual(self.call("GET", "/imports"), [])
        self.upload(account, *rows, expected=422, account_ending="9999")
        got = self.upload(account, *rows, account_ending="0002")
        self.assertEqual((len(got["added"]), got["other_accounts"]), (1, 1))

    def test_endings_grow_until_they_differ(self):
        self.assertEqual(set(api._short_endings(["XA0001", "XB0001"])), {"A0001", "B0001"})

    def test_bad_file_is_explained(self):
        account = self.set_up()
        problem = self.upload(account, content=b"a,b\n1,2\n", expected=422)
        self.assertIn("not a Wealthsimple", problem["detail"])


if __name__ == "__main__":
    unittest.main()
