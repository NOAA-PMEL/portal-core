"""
Callbacks related to user authentication and initalization
"""
import json
from dash import Input, Output
from sqlalchemy.orm import Session

from portal_core.constants import (
    HIDDEN_BLOCK,
    VISIBLE_BLOCK,
    metadata_url,
    postgres_engine,
)
from portal_core.utils import get_submissions_with_file_lists
from portal_core.utils.auth_utils import (
    AuthenticationError,
    get_or_create_current_user,
)


def register_user_callbacks(app):
    """Register user-related callbacks."""

    @app.callback(
        [
            Output("dashboard-user", "data"),
            Output("user-welcome", "children"),
            Output("submissions", "rowData", allow_duplicate=True),
            Output("past-submissions", "style", allow_duplicate=True),
        ],
        [
            Input("header", "children"),
        ],
        prevent_initial_call="initial_duplicate",
    )
    def get_and_store_username(dontcare):
        """
        Initialize user session when app loads using server-verified Dash Enterprise Auth.
        """
        try:
            with Session(postgres_engine) as session:
                dashboard_user = get_or_create_current_user(session)
                simple_user = {"id": dashboard_user.id, "email": dashboard_user.email}
        except AuthenticationError:
            return [
                None,
                "Not authenticated — please sign in through Dash Enterprise.",
                [],
                HIDDEN_BLOCK,
            ]

        df_submissions = get_submissions_with_file_lists(
            simple_user["id"], metadata_url
        )
        df_submissions = df_submissions.sort_values(by="date_created", ascending=False)

        submissions_style = VISIBLE_BLOCK if not df_submissions.empty else HIDDEN_BLOCK

        return [
            json.dumps(simple_user),
            f"You are currently logged in as {simple_user['email']}",
            df_submissions.to_dict("records"),
            submissions_style,
        ]