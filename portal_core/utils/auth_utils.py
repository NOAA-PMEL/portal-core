"""
Server-side user identity resolution and per-submission authorization guards.
"""
import os
from typing import Optional

import flask
from flask_login import current_user
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

try:
    import dash_enterprise_auth as auth
except ImportError:
    auth = None

from portal_core.models.metadata import DashboardUser, Submission
from portal_core.utils.logger import app_logger as log

LOCKED_SUBMISSION_STATUSES = frozenset({"submitting", "submitted"})


class AuthenticationError(PermissionError):
    """Raised when a request has no valid authenticated user."""


class SubmissionAccessError(PermissionError):
    """Raised when a user attempts to access another user's submission."""


class SubmissionLockedError(ValueError):
    """Raised when a user attempts to mutate a submitted or in-flight submission."""


def _admin_emails() -> set[str]:
    raw = os.environ.get("PORTAL_ADMIN_EMAILS", "")
    return {e.strip().lower() for e in raw.split(",") if e.strip()}


def is_user_admin(user: DashboardUser) -> bool:
    """Return True if the user has explicit DB admin flag or is listed in PORTAL_ADMIN_EMAILS."""
    return bool(getattr(user, "is_admin", False)) or (
        user.email.strip().lower() in _admin_emails()
    )


def get_or_create_current_user(
    session: Session,
    email_override: Optional[str] = None,
) -> DashboardUser:
    """
    Resolve the authenticated DashboardUser bound to `session`.
    - If `email_override` is passed (unit tests / trusted workers), looks up or provisions by email.
    - Otherwise checks Flask-Login `current_user` first, then optional DE SSO / Workspace dev fallback.
    """
    if email_override:
        email = email_override.strip().lower()
        stmt = select(DashboardUser).where(func.lower(DashboardUser.email) == email)
        user = session.scalars(stmt).first()
        if user is None:
            try:
                user = DashboardUser(email=email, auth_provider="local")
                session.add(user)
                session.commit()
                session.refresh(user)
            except IntegrityError:
                session.rollback()
                user = session.scalars(stmt).first()
        if user is None:
            raise AuthenticationError(f"Failed to provision DashboardUser for {email}")
        return user

    # 1. Primary path: Flask-Login session cookie
    if flask.has_request_context() and getattr(current_user, "is_authenticated", False):
        uid = int(current_user.get_id())
        user = session.get(DashboardUser, uid)
        if user is not None and user.is_active:
            return user

    # 2. Optional Workspace dev impersonation or DE SSO fallback
    if os.environ.get("DASH_ENTERPRISE_ENV") == "WORKSPACE":
        dev_email = os.environ.get("DEV_USER_EMAIL", "").strip().lower()
        if dev_email:
            return get_or_create_current_user(session, email_override=dev_email)

    if (
        flask.has_request_context()
        and auth is not None
        and os.environ.get("ENABLE_DE_SSO_FALLBACK", "").strip().lower() in {"1", "true", "yes"}
    ):
        user_data = auth.get_user_data() or {}
        identifier = (
            user_data.get("email")
            or user_data.get("preferred_username")
            or user_data.get("username")
            or auth.get_username()
        )
        if identifier:
            return get_or_create_current_user(session, email_override=str(identifier))

    raise AuthenticationError("User is not authenticated.")


def require_submission_access(
    session: Session,
    submission_id: str,
    user: DashboardUser,
    *,
    require_editable: bool = False,
) -> Submission:
    """
    Fetch a Submission and verify ownership (or admin status) and optional editability.
    """
    submission = session.get(Submission, submission_id)
    if submission is None:
        raise LookupError(f"Submission {submission_id} not found.")

    if submission.dashboard_user_id != user.id and not is_user_admin(user):
        log.warning(
            "Unauthorized access attempt: user_id=%s (%s) -> submission_id=%s (owner_id=%s)",
            user.id,
            user.email,
            submission_id,
            submission.dashboard_user_id,
        )
        raise SubmissionAccessError("You do not have permission to access this submission.")

    if require_editable:
        status = getattr(submission, "status", None)
        if status in LOCKED_SUBMISSION_STATUSES or bool(submission.submitted_to_ncei):
            raise SubmissionLockedError(
                f"Submission {submission_id} is locked (status={status or 'submitted'}) and cannot be modified."
            )

    return submission

def _check_submission_ownership(
    submission_id: str, *, require_editable: bool = False
) -> None:
    """Resolve current user from session and verify submission ownership."""
    from sqlalchemy.orm import Session
    from portal_core.constants import postgres_engine

    with Session(postgres_engine) as session:
        user = get_or_create_current_user(session)
        require_submission_access(
            session, submission_id, user, require_editable=require_editable
        )