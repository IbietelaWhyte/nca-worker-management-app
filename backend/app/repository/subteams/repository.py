from typing import Any, cast
from uuid import UUID

from supabase import Client

from app.core.logging import get_logger
from app.repository.repository import BaseRepository
from app.repository.subteams import queries as q
from app.schemas.subteams.models import RoleRequirement, SubteamResponse, SubteamWithWorkersResponse

logger = get_logger(__name__)


class SubteamRepository(BaseRepository[SubteamResponse]):
    def __init__(self, client: Client) -> None:
        """
        Initialize the SubteamRepository with a Supabase client.

        Args:
            client (Client): The Supabase client instance used for database operations.
        """
        super().__init__(client, q.TABLE, SubteamResponse)
        self.logger = logger.bind(repository="SubteamRepository")

    def get_by_name(self, name: str) -> SubteamResponse | None:
        """
        Retrieve a subteam by its name.

        This method performs a single-record query to find a subteam with an exact
        name match. The query is case-sensitive.

        Args:
            name (str): The exact name of the subteam to retrieve.

        Returns:
            SubteamResponse | None: The subteam if found, None if no subteam
                                      exists with the given name.
        """
        log = self.logger.bind(method="get_by_name", name=name)
        response = self.client.table(q.TABLE).select(q.SELECT_ALL).eq(q.Columns.NAME, name).maybe_single().execute()
        subteam = self._to_model(response.data) if response else None
        if subteam:
            log.debug("subteam_found_by_name", subteam_id=str(subteam.id))
        else:
            log.debug("subteam_not_found_by_name")
        return subteam

    def get_by_department(self, department_id: UUID) -> list[SubteamResponse]:
        """
        Retrieve all subteams that belong to a specific department, with their role requirements.

        This method queries the subteams table for records that have a matching
        department_id, returning a list of subteams associated with that department. Each
        carries its `role_requirements`, so the department page can show them without a
        request per subteam.

        Args:
            department_id (UUID): The unique identifier of the department.

        Returns:
            list[SubteamResponse]: A list of subteams that belong to the specified department.
                                    Returns an empty list if no subteams are found.
        """
        log = self.logger.bind(method="get_by_department", department_id=str(department_id))
        response = (
            self.client.table(q.TABLE)
            .select(q.SELECT_WITH_ROLE_REQUIREMENTS)
            .eq(q.Columns.DEPARTMENT_ID, str(department_id))
            .execute()
        )
        subteams = self._to_model_list(response.data) if response.data else []
        log.debug("fetched_subteams_by_department", count=len(subteams))
        return subteams

    def get_role_requirements(self, subteam_ids: list[UUID]) -> dict[UUID, dict[UUID, int]]:
        """Fetch the role requirements of several subteams in one round-trip.

        Args:
            subteam_ids (list[UUID]): The subteams to read.

        Returns:
            dict[UUID, dict[UUID, int]]: Subteam -> department role -> minimum count. A subteam
                with no requirements is absent.
        """
        if not subteam_ids:
            return {}
        response = (
            self.client.table(q.REQUIREMENTS_TABLE)
            .select(q.SELECT_ALL)
            .in_(q.RequirementColumns.SUBTEAM_ID, [str(s) for s in subteam_ids])
            .execute()
        )
        requirements: dict[UUID, dict[UUID, int]] = {}
        for row in cast(list[dict[str, Any]], response.data or []):
            subteam_id = UUID(row[q.RequirementColumns.SUBTEAM_ID])
            role_id = UUID(row[q.RequirementColumns.DEPARTMENT_ROLE_ID])
            requirements.setdefault(subteam_id, {})[role_id] = int(row[q.RequirementColumns.MIN_COUNT])
        return requirements

    def replace_role_requirements(self, subteam_id: UUID, requirements: list[RoleRequirement]) -> None:
        """Make a subteam's role requirements exactly `requirements`.

        Writes the new set before removing the old, as monthly leads do: a failure between the two
        statements leaves a stale extra requirement rather than a subteam that silently lost one.

        Args:
            subteam_id (UUID): The subteam whose requirements to replace.
            requirements (list[RoleRequirement]): The complete new set; empty clears them all.
        """
        log = self.logger.bind(method="replace_role_requirements", subteam_id=str(subteam_id))
        if requirements:
            rows: list[dict[str, Any]] = [
                {
                    q.RequirementColumns.SUBTEAM_ID: str(subteam_id),
                    q.RequirementColumns.DEPARTMENT_ROLE_ID: str(r.department_role_id),
                    q.RequirementColumns.MIN_COUNT: r.min_count,
                }
                for r in requirements
            ]
            self.client.table(q.REQUIREMENTS_TABLE).upsert(rows, on_conflict=q.REQUIREMENTS_CONFLICT).execute()

        delete = self.client.table(q.REQUIREMENTS_TABLE).delete().eq(q.RequirementColumns.SUBTEAM_ID, str(subteam_id))
        if requirements:
            kept = [str(r.department_role_id) for r in requirements]
            delete = delete.not_.in_(q.RequirementColumns.DEPARTMENT_ROLE_ID, kept)
        delete.execute()
        log.info("role_requirements_replaced", count=len(requirements))

    def get_with_workers(self, subteam_id: UUID) -> list[SubteamWithWorkersResponse]:
        """
        Retrieve a subteam with all its assigned workers embedded.

        This method fetches subteam details along with complete information about
        all workers assigned to the subteam through a join operation.

        Args:
            subteam_id (UUID): The unique identifier of the subteam.

        Returns:
            list[SubteamWithWorkersResponse]: List of subteam records with embedded worker data.
        """
        log = self.logger.bind(method="get_with_workers", subteam_id=str(subteam_id))
        response = (
            self.client.table(q.TABLE)
            .select(q.SELECT_WITH_WORKERS)
            .eq(q.Columns.ID, str(subteam_id))
            .maybe_single()
            .execute()
        )

        # One SubteamWithWorkersResponse per member: the subteam's columns, plus that worker.
        # A junction row whose worker was deleted has a null embed and is skipped.
        data = cast(dict[str, Any], response.data) if response and isinstance(response.data, dict) else {}
        subteam = {k: v for k, v in data.items() if k != "workers"}
        result = [
            SubteamWithWorkersResponse.model_validate(
                {**subteam, "worker": {**item["workers"], "subteam_id": str(subteam_id)}}
            )
            for item in data.get("workers") or []
            if isinstance(item, dict) and item.get("workers")
        ]
        log.debug("fetched_subteam_with_workers", worker_count=len(result))
        return result

    def assign_workers(self, department_id: UUID, subteam_id: UUID, worker_ids: list[UUID]) -> None:
        """
        Assign many workers to a subteam in a single update.

        Sets subteam_id on each worker's existing worker_departments row for the subteam's
        department, so somebody already in another subteam of that department moves across.
        One statement, so Postgres applies it atomically — every row moves or none does.

        Args:
            department_id (UUID): The subteam's parent department.
            subteam_id (UUID): The unique identifier of the subteam.
            worker_ids (list[UUID]): The workers to assign; each must already be a department member.
        """
        if not worker_ids:
            return
        log = self.logger.bind(method="assign_workers", subteam_id=str(subteam_id), count=len(worker_ids))
        (
            self.client.table(q.JUNCTION_TABLE)
            .update({q.JunctionColumns.SUBTEAM_ID: str(subteam_id)})
            .eq(q.JunctionColumns.DEPARTMENT_ID, str(department_id))
            .in_(q.JunctionColumns.WORKER_ID, [str(worker_id) for worker_id in worker_ids])
            .execute()
        )
        log.info("workers_assigned_to_subteam")

    def unassign_worker(self, subteam_id: UUID, worker_id: UUID) -> bool:
        """
        Remove a worker's assignment from a specific subteam.

        This method updates the worker_departments row to set subteam_id to NULL,
        keeping the worker assigned to the parent department but removing them from
        the subteam.

        Args:
            subteam_id (UUID): The unique identifier of the subteam.
            worker_id (UUID): The unique identifier of the worker to unassign.

        Returns:
            bool: True if the assignment was successfully removed, False if no such
                 assignment existed.
        """
        log = self.logger.bind(method="unassign_worker", subteam_id=str(subteam_id), worker_id=str(worker_id))

        # Get the subteam to find its department_id
        subteam_response = (
            self.client.table(q.TABLE).select(q.SELECT_ALL).eq(q.Columns.ID, str(subteam_id)).single().execute()
        )
        subteam_data = cast(dict[str, Any], subteam_response.data)
        department_id = subteam_data["department_id"]

        # Update the worker_departments row to set subteam_id to NULL
        response = (
            self.client.table(q.JUNCTION_TABLE)
            .update({q.JunctionColumns.SUBTEAM_ID: None})
            .eq(q.JunctionColumns.WORKER_ID, str(worker_id))
            .eq(q.JunctionColumns.DEPARTMENT_ID, str(department_id))
            .eq(q.JunctionColumns.SUBTEAM_ID, str(subteam_id))
            .execute()
        )
        success = len(response.data) > 0
        if success:
            log.info("worker_unassigned_from_subteam")
        else:
            log.debug("no_assignment_to_remove")
        return success
