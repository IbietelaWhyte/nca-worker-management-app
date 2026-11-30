from datetime import date
from uuid import UUID

from supabase import Client

from app.core.logging import get_logger
from app.repository.availabilities import queries as q
from app.repository.repository import BaseRepository
from app.schemas.availabilities.models import AvailabilityResponse
from app.schemas.models import AvailabilityType

logger = get_logger(__name__)


class AvailabilityRepository(BaseRepository[AvailabilityResponse]):
    def __init__(self, client: Client) -> None:
        """
        Initialize the AvailabilityRepository with a Supabase client.

        Args:
            client (Client): The Supabase client instance used for database operations.
        """
        super().__init__(client, q.TABLE, AvailabilityResponse)
        self.logger = logger.bind(repository="AvailabilityRepository")

    def get_by_worker(self, worker_id: UUID) -> list[AvailabilityResponse]:
        """
        Retrieve all availability records for a specific worker.

        Args:
            worker_id (UUID): The unique identifier of the worker.

        Returns:
            list[AvailabilityResponse]: A list of all availability records for the worker,
                                       one for each day they have availability set.
                                       Returns an empty list if no records are found.
        """
        log = self.logger.bind(method="get_by_worker", worker_id=str(worker_id))
        response = self.client.table(q.TABLE).select(q.SELECT_ALL).eq(q.Columns.WORKER_ID, str(worker_id)).execute()
        availabilities = self._to_model_list(response.data or [])
        log.debug("fetched_availabilities_by_worker", count=len(availabilities))
        return availabilities

    def get_for_workers(self, worker_ids: list[UUID], start_date: date, end_date: date) -> list[AvailabilityResponse]:
        """
        Retrieve every availability record relevant to a set of workers over a date range.

        Returns both kinds of record in two round-trips total: all recurring day-of-week
        rows for these workers, plus any specific-date overrides falling inside the range.
        Callers resolve precedence themselves (specific date beats recurring).

        Batched on purpose: a per-worker, per-date lookup would cost two queries per worker per
        date across a month of planning.

        Args:
            worker_ids (list[UUID]): The workers to fetch availability for.
            start_date (date): Start of the range for specific-date overrides (inclusive).
            end_date (date): End of the range for specific-date overrides (inclusive).

        Returns:
            list[AvailabilityResponse]: Recurring and in-range specific-date records.
                                       Empty if `worker_ids` is empty.
        """
        log = self.logger.bind(
            method="get_for_workers",
            worker_count=len(worker_ids),
            start_date=start_date.isoformat(),
            end_date=end_date.isoformat(),
        )
        if not worker_ids:
            return []

        ids = [str(wid) for wid in worker_ids]

        recurring = (
            self.client.table(q.TABLE)
            .select(q.SELECT_ALL)
            .in_(q.Columns.WORKER_ID, ids)
            .eq(q.Columns.AVAILABILITY_TYPE, AvailabilityType.RECURRING)
            .execute()
        )
        specific = (
            self.client.table(q.TABLE)
            .select(q.SELECT_ALL)
            .in_(q.Columns.WORKER_ID, ids)
            .eq(q.Columns.AVAILABILITY_TYPE, AvailabilityType.SPECIFIC_DATE)
            .gte(q.Columns.SPECIFIC_DATE, start_date.isoformat())
            .lte(q.Columns.SPECIFIC_DATE, end_date.isoformat())
            .execute()
        )

        records = self._to_model_list((recurring.data or []) + (specific.data or []))
        log.debug("fetched_availability_for_workers", count=len(records))
        return records

    def upsert_availability(self, worker_id: UUID, day_of_week: int, is_available: bool) -> AvailabilityResponse:
        """
        Create or update a worker's availability for a specific day.

        This method uses an upsert operation: if an availability record already exists
        for the given worker and day combination, it updates the availability status;
        otherwise, it creates a new record.

        Args:
            worker_id (UUID): The unique identifier of the worker.
            day_of_week (int): The day of the week to set availability for (0=Monday, 6=Sunday).
            is_available (bool): Whether the worker is available on this day.

        Returns:
            AvailabilityResponse: The created or updated availability record.
        """
        log = self.logger.bind(
            method="upsert_availability", worker_id=str(worker_id), day_of_week=day_of_week, is_available=is_available
        )
        response = (
            self.client.table(q.TABLE)
            .upsert(
                {
                    q.Columns.WORKER_ID: str(worker_id),
                    q.Columns.DAY_OF_WEEK: day_of_week,
                    q.Columns.IS_AVAILABLE: is_available,
                    q.Columns.AVAILABILITY_TYPE: AvailabilityType.RECURRING.value,
                },
                on_conflict=q.UPSERT_CONFLICT_TARGET,
            )
            .execute()
        )
        availability = self._to_model(response.data[0])
        log.info("availability_upserted", availability_id=str(availability.id))
        return availability

    def upsert_specific_date_availability(
        self, worker_id: UUID, specific_date: date, is_available: bool
    ) -> AvailabilityResponse:
        """
        Create or update a worker's availability for a specific date.

        This method uses an upsert operation: if an availability record already exists
        for the given worker and specific date combination, it updates the availability status;
        otherwise, it creates a new record.

        Args:
            worker_id (UUID): The unique identifier of the worker.
            specific_date (date): The specific date to set availability for.
            is_available (bool): Whether the worker is available on this date.

        Returns:
            AvailabilityResponse: The created or updated availability record.
        """
        log = self.logger.bind(
            method="upsert_specific_date_availability",
            worker_id=str(worker_id),
            specific_date=specific_date.isoformat(),
            is_available=is_available,
        )
        response = (
            self.client.table(q.TABLE)
            .upsert(
                {
                    q.Columns.WORKER_ID: str(worker_id),
                    q.Columns.SPECIFIC_DATE: specific_date.isoformat(),
                    q.Columns.IS_AVAILABLE: is_available,
                    q.Columns.AVAILABILITY_TYPE: AvailabilityType.SPECIFIC_DATE.value,
                },
                on_conflict=q.UPSERT_SPECIFIC_DATE_CONFLICT_TARGET,
            )
            .execute()
        )
        availability = self._to_model(response.data[0])
        log.info("specific_date_availability_upserted", availability_id=str(availability.id))
        return availability

    def delete_specific_date(self, worker_id: UUID, specific_date: date) -> bool:
        """
        Remove a worker's override for one specific date.

        Clearing the override is meaningful rather than the same as marking unavailable: it falls
        the worker back to their recurring weekly pattern for that day.

        Args:
            worker_id (UUID): The unique identifier of the worker.
            specific_date (date): The date whose override should be removed.

        Returns:
            bool: True if a record was deleted, False if there was none.
        """
        log = self.logger.bind(
            method="delete_specific_date", worker_id=str(worker_id), specific_date=specific_date.isoformat()
        )
        response = (
            self.client.table(q.TABLE)
            .delete()
            .eq(q.Columns.WORKER_ID, str(worker_id))
            .eq(q.Columns.SPECIFIC_DATE, specific_date.isoformat())
            .eq(q.Columns.AVAILABILITY_TYPE, AvailabilityType.SPECIFIC_DATE.value)
            .execute()
        )
        deleted = len(response.data or []) > 0
        log.info("specific_date_availability_deleted", deleted=deleted)
        return deleted

    def delete_worker_availability(self, worker_id: UUID) -> bool:
        """
        Delete all availability records for a specific worker.

        This method removes all availability entries across all days of the week
        for the specified worker. Useful when removing a worker from the system
        or resetting their availability.

        Args:
            worker_id (UUID): The unique identifier of the worker whose availability
                             records should be deleted.

        Returns:
            bool: True if one or more records were deleted, False if no records were found.
        """
        log = self.logger.bind(method="delete_worker_availability", worker_id=str(worker_id))
        response = self.client.table(q.TABLE).delete().eq(q.Columns.WORKER_ID, str(worker_id)).execute()
        deleted = len(response.data) > 0
        if deleted:
            log.info("worker_availability_deleted", count=len(response.data))
        else:
            log.debug("no_availability_to_delete")
        return deleted
