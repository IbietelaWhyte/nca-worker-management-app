from uuid import UUID

from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.core.logging import get_logger
from app.repository.departments.repository import DepartmentRepository
from app.schemas.departments.models import (
    DepartmentCreate,
    DepartmentResponse,
    DepartmentUpdate,
    DepartmentWithWorkersResponse,
)

logger = get_logger(__name__)


class DepartmentService:
    def __init__(self, department_repo: DepartmentRepository) -> None:
        """Initialize the DepartmentService with required repository.

        Args:
            department_repo: Repository for department database operations.
        """
        self.department_repo = department_repo
        self.logger = logger.bind(service="DepartmentService")

    def get_department(self, department_id: UUID) -> DepartmentResponse:
        """Retrieve a department by ID.

        Args:
            department_id: Unique identifier of the department.

        Returns:
            DepartmentResponse: The department data.

        Raises:
            NotFoundError: If the department does not exist.
        """
        log = self.logger.bind(method="get_department", department_id=str(department_id))
        dept = self.department_repo.get_by_id(department_id)
        if not dept:
            log.warning("department_not_found")
            raise NotFoundError(f"Department {department_id} not found")
        return dept

    def get_all_departments(
        self,
        limit: int = 100,
        offset: int = 0,
        search: str | None = None,
        department_ids: list[UUID] | None = None,
    ) -> tuple[list[DepartmentResponse], int]:
        """Retrieve one page of departments, optionally searched and restricted to a set of ids.

        Args:
            limit: Maximum number of departments to return.
            offset: Number of departments to skip before returning results.
            search: Optional case-insensitive text matched against name and description.
            department_ids: If given, only these departments are eligible (a HOD's scope).

        Returns:
            tuple[list[DepartmentResponse], int]: The page of departments and the total matching.
        """
        log = self.logger.bind(method="get_all_departments", limit=limit, offset=offset)
        depts, total = self.department_repo.search(search, ids=department_ids, limit=limit, offset=offset)
        log.info("fetched_all_departments", count=len(depts), total=total)
        return depts, total

    def get_department_with_workers(self, department_id: UUID) -> DepartmentWithWorkersResponse:
        """Retrieve a department with all assigned workers embedded.

        Args:
            department_id: Unique identifier of the department.

        Returns:
            DepartmentWithWorkersResponse: Department with worker details.

        Raises:
            NotFoundError: If the department does not exist.
        """
        log = self.logger.bind(method="get_department_with_workers", department_id=str(department_id))
        dept = self.department_repo.get_with_workers(department_id)
        if not dept:
            log.warning("department_not_found")
            raise NotFoundError(f"Department {department_id} not found")
        return dept

    def create_department(self, data: DepartmentCreate) -> DepartmentResponse:
        """Create a new department.

        Validates that no department with the same name exists.

        Args:
            data: Department creation data including name and description.

        Returns:
            DepartmentResponse: The newly created department.

        Raises:
            ConflictError: If a department with the same name already exists.
        """
        log = self.logger.bind(method="create_department", data=data.model_dump())
        existing = self.department_repo.get_by_name(data.name)
        if existing:
            log.warning("department_already_exists")
            raise ConflictError(f"Department '{data.name}' already exists")
        dept = self.department_repo.create(data.model_dump())
        log.info("department_created")
        return dept

    def update_department(self, department_id: UUID, data: DepartmentUpdate) -> DepartmentResponse:
        """Update a department's information.

        Args:
            department_id: Unique identifier of the department to update.
            data: Partial department data with fields to update.

        Returns:
            DepartmentResponse: The updated department data.

        Raises:
            NotFoundError: If the department does not exist.
            AppError: If the update fails.
        """
        log = self.logger.bind(
            method="update_department", department_id=str(department_id), data=data.model_dump(exclude_none=True)
        )
        self.get_department(department_id)
        payload = data.model_dump(exclude_none=True)
        # A null title is an instruction (turn monthly leads off), not an absent field.
        if "monthly_lead_title" in data.model_fields_set:
            payload["monthly_lead_title"] = data.monthly_lead_title
        updated = self.department_repo.update(department_id, payload)
        if not updated:
            log.error("department_update_failed")
            raise AppError(f"Failed to update department {department_id}")
        log.info("department_updated")
        return updated

    def delete_department(self, department_id: UUID) -> None:
        """Delete a department.

        Args:
            department_id: Unique identifier of the department to delete.

        Raises:
            NotFoundError: If the department does not exist.
        """
        log = self.logger.bind(method="delete_department", department_id=str(department_id))
        self.get_department(department_id)
        self.department_repo.delete(department_id)
        log.info("department_deleted")

    def assign_worker(self, department_id: UUID, worker_id: UUID) -> None:
        """Assign a worker to a department.

        Args:
            department_id: Unique identifier of the department.
            worker_id: Unique identifier of the worker to assign.

        Raises:
            NotFoundError: If the department does not exist.
        """
        log = self.logger.bind(method="assign_worker", department_id=str(department_id), worker_id=str(worker_id))
        self.get_department(department_id)
        self.department_repo.assign_worker(department_id, worker_id)
        log.info("worker_assigned_to_department")

    def unassign_worker(self, department_id: UUID, worker_id: UUID) -> None:
        """Remove a worker's assignment from a department.

        Args:
            department_id: Unique identifier of the department.
            worker_id: Unique identifier of the worker to unassign.

        Raises:
            NotFoundError: If the department does not exist.
        """
        log = self.logger.bind(method="unassign_worker", department_id=str(department_id), worker_id=str(worker_id))
        self.get_department(department_id)
        self.department_repo.unassign_worker(department_id, worker_id)
        log.info(
            "worker_unassigned_from_department",
        )

    def set_hod(self, department_id: UUID, worker_id: UUID) -> DepartmentResponse:
        """Set the Head of Department (HOD) for a department.

        Args:
            department_id: Unique identifier of the department.
            worker_id: Unique identifier of the worker to set as HOD.

        Returns:
            DepartmentResponse: The updated department with new HOD.

        Raises:
            NotFoundError: If the department does not exist.
            AppError: If the HOD assignment fails.
        """
        log = self.logger.bind(method="set_hod", department_id=str(department_id), worker_id=str(worker_id))
        self.get_department(department_id)
        updated = self.department_repo.update(department_id, {"hod_id": str(worker_id)})
        if not updated:
            log.error("set_hod_failed")
            raise AppError(f"Failed to set HOD for department {department_id}")
        log.info("hod_assigned")
        return updated
