from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.middleware.auth import CurrentSession, session_with_roles
from app.schemas.dashboards import ManagementAnalytics, ManagementStats, StaffDashboard, StudentDashboard
from app.services.dashboards import (
    management_analytics,
    management_operations,
    management_platform_overview,
    management_stats,
    staff_dashboard,
    student_dashboard,
)
from app.services.providers import get_data_client
from app.services.postgres_client import PostgresClient

router = APIRouter(tags=["dashboards"])


@router.get("/dashboard/student", response_model=StudentDashboard)
async def student_stats(
    session: Annotated[CurrentSession, Depends(session_with_roles("student"))],
    sb: PostgresClient = Depends(get_data_client),
):
    return await student_dashboard(sb, session.access_token)


@router.get("/dashboard/staff", response_model=StaffDashboard)
async def staff_overview(
    session: Annotated[CurrentSession, Depends(session_with_roles("faculty", "authority"))],
    sb: PostgresClient = Depends(get_data_client),
):
    return await staff_dashboard(sb, session.access_token)


@router.get("/management/stats", response_model=ManagementStats)
async def management_overview(
    _session: Annotated[CurrentSession, Depends(session_with_roles("management"))],
    sb: PostgresClient = Depends(get_data_client),
):
    return await management_stats(sb)


@router.get("/management/analytics", response_model=ManagementAnalytics)
async def management_analytics_overview(
    _session: Annotated[CurrentSession, Depends(session_with_roles("management"))],
    sb: PostgresClient = Depends(get_data_client),
):
    """Read-only, aggregate. Management only: the role comes from the database profile."""
    return await management_analytics(sb)


@router.get("/management/overview")
async def management_full_overview(
    _session: Annotated[CurrentSession, Depends(session_with_roles("management"))],
    sb: PostgresClient = Depends(get_data_client),
):
    """Management only. University-wide counts and recent rows, read from the database. No document text is returned."""
    return await management_platform_overview(sb)


@router.get("/management/operations")
async def management_operations_overview(
    _session: Annotated[CurrentSession, Depends(session_with_roles("management"))],
    days: Annotated[int, Query(ge=1, le=90)] = 30,
    sb: PostgresClient = Depends(get_data_client),
):
    """Management only. Operational performance: AI and retrieval outcomes, Gemini usage, request errors per portal.
    Aggregates only: no names, questions, answers, conversations or ticket contents."""
    return await management_operations(sb, days)
