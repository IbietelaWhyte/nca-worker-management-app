from uuid import UUID

from pydantic import BaseModel

from app.schemas.models import UserRole
from app.schemas.workers.models import WorkerCreate


class RegisterRequest(WorkerCreate):
    """A new worker plus the login role they start with, so the person fields validate exactly as
    every other way of creating a worker does."""

    role: UserRole = UserRole.WORKER
    department_ids: list[str] | None = None


class RegisterResponse(BaseModel):
    message: str
    worker_id: str
    email: str


class GrantAccountRequest(BaseModel):
    # No password: the worker is emailed an invite and chooses their own.
    role: UserRole = UserRole.WORKER
    # Departments this worker should manage as assistant HOD. Only used when role is assistant_hod;
    # creates department_assistant_hods rows so the assignment actually grants management access.
    assistant_hod_departments: list[UUID] | None = None
