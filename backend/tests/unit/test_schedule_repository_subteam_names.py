from unittest.mock import MagicMock
from uuid import uuid4

from app.repository.schedules.repository import ScheduleRepository


def _repo_returning(rows: list[dict]) -> tuple[ScheduleRepository, MagicMock]:
    client = MagicMock()
    client.table.return_value.select.return_value.in_.return_value.execute.return_value.data = rows
    return ScheduleRepository(client), client


class TestGetSubteamNamesForAssignments:
    """The notification sweeps' only source of subteam names: their RPCs cannot embed one."""

    def test_reads_both_subteam_paths_in_one_select(self):
        repo, client = _repo_returning([])

        repo.get_subteam_names_for_assignments([uuid4()])

        assert client.table.call_args.args == ("schedule_assignments",)
        select_arg = client.table.return_value.select.call_args.args[0]
        assert "subteams(name)" in select_arg
        assert "schedules(subteams(name))" in select_arg

    def test_filters_on_the_distinct_ids(self):
        # A reminder row repeats per lead time; the id list should not.
        repo, client = _repo_returning([])
        same, other = uuid4(), uuid4()

        repo.get_subteam_names_for_assignments([same, other, same])

        column, values = client.table.return_value.select.return_value.in_.call_args.args
        assert column == "id"
        assert sorted(values) == sorted({str(same), str(other)})

    def test_an_empty_list_makes_no_query(self):
        repo, client = _repo_returning([])

        assert repo.get_subteam_names_for_assignments([]) == {}
        client.table.assert_not_called()

    def test_the_assignments_own_subteam_wins_and_nameless_rows_are_left_out(self):
        stamped, unstamped, neither = uuid4(), uuid4(), uuid4()
        repo, _ = _repo_returning(
            [
                {"id": str(stamped), "subteams": {"name": "Nursery"}, "schedules": {"subteams": {"name": "Toddlers"}}},
                {"id": str(unstamped), "subteams": None, "schedules": {"subteams": {"name": "Toddlers"}}},
                {"id": str(neither), "subteams": None, "schedules": {"subteams": None}},
            ]
        )

        names = repo.get_subteam_names_for_assignments([stamped, unstamped, neither])

        assert names == {stamped: "Nursery", unstamped: "Toddlers"}
