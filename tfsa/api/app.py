"""The API's routes. Each request is one database transaction: all of it is saved, or none."""

import mimetypes
import pathlib
from collections.abc import Callable, Iterator
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Form, HTTPException, Path, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.requests import Request

from ..limits import FIRST_YEAR
from ..models import CraFigure, ResidencyPeriod
from ..storage import importer, repository
from ..storage.config import database_url
from ..storage.tables import (
    AccountRow,
    CraFigureRow,
    ImportRecord,
    ImportRow,
    RowStatus,
    TransactionRow,
    TransferConfirmationRow,
    UserRow,
    YearConfirmationRow,
)
from ..wealthsimple import CsvError
from . import schemas as s
from .docs import DOCS_PAGE, DOCS_POLICY
from .security import HEADERS, refusal

WEB_FOLDER = pathlib.Path(__file__).resolve().parents[1] / "web"
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_REQUEST_BYTES = MAX_FILE_BYTES + 64 * 1024  # Leaves space for the rest of the form.

# Some Windows computers register .js as plain text, and browsers then refuse to run it.
mimetypes.add_type("text/javascript", ".js")

router = APIRouter(prefix="/api")


def get_session(request: Request) -> Iterator[Session]:
    with request.app.state.new_session() as session, session.begin():
        yield session


# "function" saves the changes before the reply is sent. A reply that says something worked
# must never go out before it is really saved.
DbSession = Annotated[Session, Depends(get_session, scope="function")]


def get_user_id(session: DbSession) -> int:
    """The only user, for now. A sign-in service would replace just this function."""
    user_id = session.scalar(select(UserRow.id).order_by(UserRow.id).limit(1))
    if user_id is None:
        raise HTTPException(409, "Set up your profile first.")
    return user_id


UserId = Annotated[int, Depends(get_user_id, scope="function")]
PathId = Annotated[int, Path(ge=1, le=2**63 - 1)]
PathYear = Annotated[int, Path(ge=FIRST_YEAR, le=2200)]


# --- Profile, accounts and CRA figures ----------------------------------------------


@router.get("/profile", tags=["Setup"])
def read_profile(session: DbSession, user_id: UserId) -> s.ProfileOut:
    return s.ProfileOut.model_validate(repository.load_profile(session, user_id))


@router.put("/profile", tags=["Setup"])
def save_profile(session: DbSession, body: s.ProfileBody) -> s.ProfileOut:
    """Set up your birth date and residency, or correct them."""
    periods = [ResidencyPeriod(p.start, p.end) for p in body.residency]
    user_id = session.scalar(select(UserRow.id).order_by(UserRow.id).limit(1))
    if user_id is None:
        user_id = repository.add_user(session, body.date_of_birth, periods).id
    else:
        repository.replace_profile(session, user_id, body.date_of_birth, periods)
    return s.ProfileOut.model_validate(repository.load_profile(session, user_id))


def _account_out(row: AccountRow) -> s.AccountOut:
    ending = row.external_id[-4:] if row.external_id else None
    return s.AccountOut(
        id=row.id, institution=row.institution, nickname=row.nickname, external_id_ending=ending
    )


@router.get("/accounts", tags=["Setup"])
def list_accounts(session: DbSession, user_id: UserId) -> list[s.AccountOut]:
    rows = session.scalars(
        select(AccountRow).where(AccountRow.user_id == user_id).order_by(AccountRow.id)
    )
    return [_account_out(row) for row in rows]


@router.post("/accounts", status_code=201, tags=["Setup"])
def add_account(session: DbSession, user_id: UserId, body: s.AccountBody) -> s.AccountOut:
    return _account_out(
        repository.add_account(session, user_id, body.institution, body.nickname)
    )


@router.get("/cra-figures", tags=["Setup"])
def list_cra_figures(session: DbSession, user_id: UserId) -> list[s.CraFigureOut]:
    return session.scalars(
        select(CraFigureRow).where(CraFigureRow.user_id == user_id).order_by(CraFigureRow.id)
    ).all()


@router.post("/cra-figures", status_code=201, tags=["Setup"])
def add_cra_figure(session: DbSession, user_id: UserId, body: s.CraFigureBody) -> s.CraFigureOut:
    """Save the room shown in CRA My Account. The latest lookup is used."""
    figure = CraFigure(body.as_of_year, body.amount, body.looked_up_on)
    return repository.add_cra_figure(session, user_id, figure)


# --- Room, years and warnings -------------------------------------------------------


@router.get("/room", tags=["Room"])
def read_room(
    session: DbSession,
    user_id: UserId,
    as_of: Annotated[date | None, Query(description="Leave out for today.")] = None,
) -> s.RoomOut:
    report = repository.room_report(session, user_id, as_of or date.today())
    return s.RoomOut.from_report(report)


@router.get("/years", tags=["Room"])
def list_years(session: DbSession, user_id: UserId) -> list[s.YearOut]:
    """The years that give you room, and when you confirmed each one's history."""
    profile = repository.load_profile(session, user_id)
    confirmed = {
        row.year: row.confirmed_at
        for row in session.scalars(
            select(YearConfirmationRow).where(YearConfirmationRow.user_id == user_id)
        )
    }
    return [
        s.YearOut(year=year, confirmed_at=confirmed.get(year))
        for year in range(FIRST_YEAR, date.today().year + 1)
        if profile.is_eligible(year)
    ]


@router.put("/years/{year}/confirmation", status_code=204, tags=["Room"])
def confirm_year(session: DbSession, user_id: UserId, year: PathYear) -> None:
    """Say that all of a year's transactions are here, even if there were none."""
    if year > date.today().year:
        raise HTTPException(422, "A future year cannot be confirmed.")
    repository.confirm_year(session, user_id, year)


@router.delete("/years/{year}/confirmation", status_code=204, tags=["Room"])
def unconfirm_year(session: DbSession, user_id: UserId, year: PathYear) -> None:
    repository.unconfirm_year(session, user_id, year)


@router.get("/warnings", tags=["Room"])
def list_warnings(session: DbSession, user_id: UserId) -> list[s.WarningOut]:
    return [
        s.WarningOut(
            id=row.id,
            year=row.year,
            message=f"{row.year} was changed after you confirmed it.",
            created_at=row.created_at,
        )
        for row in repository.open_warnings(session, user_id)
    ]


@router.post("/warnings/{warning_id}/dismiss", status_code=204, tags=["Room"])
def dismiss_warning(session: DbSession, user_id: UserId, warning_id: PathId) -> None:
    repository.dismiss_warning(session, user_id, warning_id)


# --- Transactions and transfers -----------------------------------------------------


def _transactions_out(
    session: Session, user_id: int, only: int | None = None
) -> list[s.TransactionOut]:
    query = (
        select(TransactionRow, TransferConfirmationRow.id)
        .join(AccountRow)
        .outerjoin(
            TransferConfirmationRow,
            (TransferConfirmationRow.out_transaction_id == TransactionRow.id)
            | (TransferConfirmationRow.in_transaction_id == TransactionRow.id),
        )
        .where(AccountRow.user_id == user_id, TransactionRow.deleted_at.is_(None))
        .order_by(TransactionRow.id)
    )
    if only is not None:
        query = query.where(TransactionRow.id == only)
    fields = s.TransactionOut.model_fields.keys() - {"transfer_id"}
    return [
        s.TransactionOut(transfer_id=transfer_id, **{f: getattr(row, f) for f in fields})
        for row, transfer_id in session.execute(query)
    ]


@router.get("/transactions", tags=["Transactions"])
def list_transactions(session: DbSession, user_id: UserId) -> list[s.TransactionOut]:
    return _transactions_out(session, user_id)


@router.post("/transactions", status_code=201, tags=["Transactions"])
def add_transaction(
    session: DbSession, user_id: UserId, body: s.TransactionBody
) -> s.TransactionOut:
    """Enter a transaction by hand."""
    row = repository.add_manual_transaction(session, user_id, **body.model_dump())
    return _transactions_out(session, user_id, row.id)[0]


@router.patch("/transactions/{transaction_id}", tags=["Transactions"])
def change_transaction(
    session: DbSession, user_id: UserId, transaction_id: PathId, body: s.TransactionChanges
) -> s.TransactionOut:
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(422, "Send at least one field to change.")
    repository.update_transaction(session, user_id, transaction_id, **changes)
    return _transactions_out(session, user_id, transaction_id)[0]


@router.delete("/transactions/{transaction_id}", status_code=204, tags=["Transactions"])
def delete_transaction(session: DbSession, user_id: UserId, transaction_id: PathId) -> None:
    repository.delete_transaction(session, user_id, transaction_id)


@router.post("/transfers", status_code=201, tags=["Transactions"])
def confirm_transfer(session: DbSession, user_id: UserId, body: s.TransferBody) -> s.TransferOut:
    """Confirm a direct transfer between TFSAs. Either side can be confirmed alone."""
    return repository.confirm_transfer(
        session, user_id, out_id=body.out_transaction_id, in_id=body.in_transaction_id
    )


@router.delete("/transfers/{transfer_id}", status_code=204, tags=["Transactions"])
def remove_transfer(session: DbSession, user_id: UserId, transfer_id: PathId) -> None:
    """Take back a confirmation. The transactions stay."""
    repository.remove_transfer(session, user_id, transfer_id)


# --- Imports ------------------------------------------------------------------------


def _hide_account_id(data: dict) -> dict:
    account_id = str(data.get("account_id") or "")
    return data | {"account_id": f"…{account_id[-4:]}"}


def _short_endings(external_ids: list[str]) -> dict[str, str]:
    """The shortest endings, of at least four characters, that tell the accounts apart."""
    for length in range(4, max(map(len, external_ids)) + 1):
        endings = {i[-length:]: i for i in external_ids}
        if len(endings) == len(external_ids):
            return endings
    return {i: i for i in external_ids}


@router.post("/accounts/{account_id}/imports", status_code=201, tags=["Imports"])
def import_file(
    session: DbSession,
    user_id: UserId,
    account_id: PathId,
    file: UploadFile,
    account_ending: Annotated[
        str | None, Form(description="Only if the file covers several TFSAs.")
    ] = None,
) -> s.ImportSummaryOut:
    """Import a Wealthsimple activities export."""
    content = file.file.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        raise HTTPException(413, "The file is larger than 5 MB.")
    filename = (file.filename or "file.csv").replace("\x00", "")
    try:
        # A savepoint, so nothing is left behind if the user has to choose an account.
        with session.begin_nested():
            return importer.import_file(session, user_id, account_id, filename, content)
    except importer.ChooseAccount as choice:
        endings = _short_endings(choice.external_ids)
        if account_ending is None:
            raise HTTPException(
                409, {"message": str(choice), "account_endings": sorted(endings)}
            ) from None
        if account_ending not in endings:
            raise CsvError("The chosen TFSA is not in this file.") from None
        return importer.import_file(
            session, user_id, account_id, filename, content, endings[account_ending]
        )


@router.get("/imports", tags=["Imports"])
def list_imports(session: DbSession, user_id: UserId) -> list[s.ImportOut]:
    return session.scalars(
        select(ImportRecord)
        .join(AccountRow)
        .where(AccountRow.user_id == user_id)
        .order_by(ImportRecord.id)
    ).all()


@router.post("/imports/{import_id}/undo", status_code=204, tags=["Imports"])
def undo_import(session: DbSession, user_id: UserId, import_id: PathId, body: s.UndoBody) -> None:
    """Undo an import. Set discard_changes only after the user agrees to lose their changes."""
    importer.undo_import(session, user_id, import_id, discard_changes=body.discard_changes)


@router.get("/imports/{import_id}/skipped", tags=["Imports"])
def list_skipped(session: DbSession, user_id: UserId, import_id: PathId) -> list[s.RowOut]:
    """Rows left out because they were already stored."""
    rows = session.scalars(
        select(ImportRow)
        .join(ImportRecord)
        .join(AccountRow)
        .where(
            AccountRow.user_id == user_id,
            ImportRecord.id == import_id,
            ImportRecord.undone_at.is_(None),
            ImportRow.status == RowStatus.DUPLICATE,
        )
        .order_by(ImportRow.row_number)
    )
    return [s.RowOut(row_id=r.id, data=_hide_account_id(r.raw_data)) for r in rows]


@router.post("/rows/{row_id}/add", status_code=201, tags=["Imports"])
def add_skipped_row(session: DbSession, user_id: UserId, row_id: PathId) -> s.TransactionOut:
    """Add a skipped row that was really a separate transaction."""
    row = importer.add_skipped_row(session, user_id, row_id)
    return _transactions_out(session, user_id, row.id)[0]


@router.get("/reviews", tags=["Questions"])
def list_reviews(session: DbSession, user_id: UserId) -> list[s.ReviewOut]:
    """Imported rows waiting for an answer."""
    return [
        s.ReviewOut(
            row_id=r.row_id,
            data=_hide_account_id(r.raw),
            is_recognized=r.is_recognized,
            possible_matches=list(r.possible_matches),
        )
        for r in importer.open_reviews(session, user_id)
    ]


@router.post("/reviews/{row_id}/keep", status_code=204, tags=["Questions"])
def keep_row(session: DbSession, user_id: UserId, row_id: PathId, body: s.KeepBody) -> None:
    """The row is its own transaction. Send its kind if the app did not recognize it."""
    importer.keep_row(session, user_id, row_id, **body.model_dump())


@router.post("/reviews/{row_id}/merge", status_code=204, tags=["Questions"])
def merge_row(session: DbSession, user_id: UserId, row_id: PathId, body: s.MergeBody) -> None:
    """The row is the same as one of its possible matches."""
    importer.merge_row(session, user_id, row_id, body.transaction_id)


# --- The app ------------------------------------------------------------------------


def _problem(status: int, detail: object) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status)


def create_app(new_session: Callable[[], Session] | None = None) -> FastAPI:
    """Build the app. Tests pass in their own sessions."""
    app = FastAPI(title="TFSA Contribution Room Tracker", docs_url=None, redoc_url=None)
    if new_session is None:
        engine = create_engine(database_url())
        new_session = lambda: Session(engine)  # noqa: E731
    app.state.new_session = new_session
    app.include_router(router)

    @app.middleware("http")
    async def protect(request: Request, call_next):
        length = request.headers.get("content-length", "0")
        if reason := refusal(request):
            response = _problem(403, reason)
        elif not length.isdecimal() or int(length) > MAX_REQUEST_BYTES:
            response = _problem(413, "The request is too large.")
        else:
            response = await call_next(request)
        for name, value in HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    @app.exception_handler(repository.NotFound)
    def not_found(_: Request, error: repository.NotFound) -> JSONResponse:
        return _problem(404, str(error).capitalize() + ".")

    @app.exception_handler(importer.ChangesWouldBeLost)
    def changes_lost(_: Request, error: importer.ChangesWouldBeLost) -> JSONResponse:
        return _problem(
            409, {"message": str(error), "changed_transactions": error.transaction_ids}
        )

    @app.exception_handler(ValueError)  # Includes CsvError.
    def invalid(_: Request, error: ValueError) -> JSONResponse:
        return _problem(422, str(error))

    @app.exception_handler(IntegrityError)
    def conflict(_: Request, error: IntegrityError) -> JSONResponse:
        # The database's own message can contain personal data, so it is not repeated.
        return _problem(409, "This conflicts with data that is already saved.")

    @app.exception_handler(Exception)
    def unexpected(_: Request, error: Exception) -> JSONResponse:
        # The details go to the terminal, not into the reply.
        return _problem(500, "Something went wrong, and nothing was saved.")

    @app.get("/", include_in_schema=False)
    def home() -> FileResponse:
        return FileResponse(WEB_FOLDER / "index.html")

    app.mount("/static", StaticFiles(directory=WEB_FOLDER), name="static")

    @app.get("/docs", include_in_schema=False)
    def docs() -> HTMLResponse:
        return HTMLResponse(DOCS_PAGE, headers={"Content-Security-Policy": DOCS_POLICY})

    return app
