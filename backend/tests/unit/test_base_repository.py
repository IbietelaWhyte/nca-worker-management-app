from unittest.mock import MagicMock
from uuid import uuid4

from app.repository.workers.repository import WorkerRepository


class TestDelete:
    @staticmethod
    def _repo_returning(rows):
        client = MagicMock()
        client.table.return_value.delete.return_value.eq.return_value.execute.return_value.data = rows
        return WorkerRepository(client), client

    def test_returns_true_when_a_row_was_removed(self):
        worker_id = uuid4()
        repo, client = self._repo_returning([{"id": str(worker_id)}])

        assert repo.delete(worker_id) is True
        client.table.return_value.delete.return_value.eq.assert_called_once_with("id", str(worker_id))

    def test_returns_false_when_no_row_matched(self):
        repo, _ = self._repo_returning([])

        assert repo.delete(uuid4()) is False
