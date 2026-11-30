from unittest.mock import MagicMock
from uuid import uuid4

from app.repository.workers.repository import WorkerRepository


def _worker_row(**overrides) -> dict:
    return {
        "id": str(uuid4()),
        "first_name": "Ada",
        "last_name": "Lovelace",
        "email": "ada@example.com",
        "phone": "+14165550101",
        "is_active": True,
        "created_at": "2026-01-01T08:00:00Z",
        **overrides,
    }


def _repo_returning(rows: list[dict]) -> tuple[WorkerRepository, MagicMock]:
    client = MagicMock()
    client.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = rows
    return WorkerRepository(client), client


class TestGetByPhone:
    """`phone` is not unique, so a lookup by it must never demand exactly one row."""

    def test_reads_at_most_one_row_instead_of_demanding_a_single_object(self):
        # Regression: maybe_single() raised a PostgREST 406 as soon as two workers shared a number,
        # which made create_worker's duplicate check a 500 instead of a 409.
        repo, client = _repo_returning([_worker_row()])

        repo.get_by_phone("+14165550101")

        chain = client.table.return_value.select.return_value.eq.return_value
        assert chain.limit.call_args.args == (1,)
        chain.maybe_single.assert_not_called()

    def test_returns_a_worker_when_the_number_is_shared(self):
        first = _worker_row(first_name="Ada")
        repo, _ = _repo_returning([first])

        worker = repo.get_by_phone("+14165550101")

        assert worker is not None
        assert str(worker.id) == first["id"]

    def test_returns_none_when_nobody_has_the_number(self):
        repo, _ = _repo_returning([])

        assert repo.get_by_phone("+14165550199") is None
