"""
Callbacks related to user authentication and session initialization.
"""
import json
import flask
from dash import Input, Output, State, ctx, exceptions, html, no_update
from flask_login import login_user, logout_user
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from werkzeug.security import check_password_hash, generate_password_hash

from portal_core.auth import (
    get_public_requests_prefix,
    is_local_auth_enabled,
    pop_pending_auth_error,
    should_use_rp_logout,
)
from portal_core.constants import (
    HIDDEN_BLOCK,
    VISIBLE_BLOCK,
    metadata_url,
    postgres_engine,
)
from portal_core.models.metadata import DashboardUser
from portal_core.utils import get_submissions_with_file_lists
from portal_core.utils.auth_utils import (
    AuthenticationError,
    get_or_create_current_user,
)

_AUTH_MODAL_VISIBLE = {
    "position": "fixed",
    "inset": 0,
    "backgroundColor": "rgba(0, 0, 0, 0.78)",
    "zIndex": 2000,
    "display": "flex",
    "alignItems": "center",
    "justifyContent": "center",
}
_AUTH_MODAL_HIDDEN = {**_AUTH_MODAL_VISIBLE, "display": "none"}

_ERROR_BANNER_VISIBLE = {
    "display": "block",
    "backgroundColor": "rgba(255, 107, 107, 0.12)",
    "border": "1px solid rgba(255, 107, 107, 0.35)",
    "color": "#ff6b6b",
    "borderRadius": "4px",
    "padding": "8px 12px",
    "fontSize": "12px",
    "marginBottom": "12px",
}


def _unauthenticated_response(
    error_message: str = "",
    *,
    clear_inputs: bool = False,
    redirect_href=no_update,
):
    name_val = "" if clear_inputs else no_update
    email_val = "" if clear_inputs else no_update
    pw_val = ""
    return [
        None,
        "You are not logged in...",
        [],
        HIDDEN_BLOCK,
        _AUTH_MODAL_VISIBLE,
        HIDDEN_BLOCK,
        error_message,
        _ERROR_BANNER_VISIBLE if error_message else HIDDEN_BLOCK,
        name_val,
        email_val,
        pw_val,
        redirect_href,
    ]


def _format_welcome_children(user: DashboardUser):
    if getattr(user, "display_name", None):
        return [
            html.Div("You are currently logged in as", style={"opacity": "0.8"}),
            html.Div(user.display_name, style={"opacity": "0.9"}),
            html.Div(
                user.email,
                style={"fontWeight": "600", "color": "#ffffff", "marginTop": "1px"},
            ),
        ]
    return [
        html.Div("You are currently", style={"opacity": "0.8"}),
        html.Div("logged in as", style={"opacity": "0.8"}),
        html.Div(
            user.email,
            style={"fontWeight": "600", "color": "#ffffff", "marginTop": "1px"},
        ),
    ]


def _build_authenticated_response(user: DashboardUser):
    simple_user = {"id": user.id, "email": user.email}
    df_submissions = get_submissions_with_file_lists(simple_user["id"], metadata_url)
    df_submissions = df_submissions.sort_values(by="date_created", ascending=False)
    submissions_style = VISIBLE_BLOCK
    return [
        json.dumps(simple_user),
        _format_welcome_children(user),
        df_submissions.to_dict("records"),
        submissions_style,
        _AUTH_MODAL_HIDDEN,
        VISIBLE_BLOCK,
        "",
        HIDDEN_BLOCK,
        "",
        "",
        "",
        no_update,
    ]


def register_user_callbacks(app):
    """Register user-related callbacks."""

    @app.callback(
        [
            Output("auth-mode-store", "data"),
            Output("auth-modal-subtitle", "children"),
            Output("auth-name-wrapper", "style"),
            Output("auth-submit-btn", "children"),
            Output("auth-toggle-mode-btn", "children"),
        ],
        Input("auth-toggle-mode-btn", "n_clicks"),
        State("auth-mode-store", "data"),
        prevent_initial_call=True,
    )
    def toggle_auth_mode(n_clicks, current_mode):
        if not n_clicks or not is_local_auth_enabled():
            raise exceptions.PreventUpdate
        if current_mode == "login":
            return (
                "register",
                "Create a portal account to upload and submit datasets.",
                {"display": "block", "marginBottom": "12px"},
                "Create Account",
                "Already have an account? Sign in",
            )
        return (
            "login",
            "Sign in to manage and submit your datasets.",
            {"display": "none", "marginBottom": "12px"},
            "Sign In",
            "Need an account? Create one",
        )

    @app.callback(
        [
            Output("dashboard-user", "data"),
            Output("user-welcome", "children"),
            Output("submissions", "rowData", allow_duplicate=True),
            Output("past-submissions", "style", allow_duplicate=True),
            Output("auth-modal-overlay", "style"),
            Output("logout-container", "style"),
            Output("auth-error-banner", "children"),
            Output("auth-error-banner", "style"),
            Output("auth-display-name-input", "value"),
            Output("auth-email-input", "value"),
            Output("auth-password-input", "value"),
            Output("portal-auth-redirect", "href"),
        ],
        [
            Input("header", "children"),
            Input("logout-button", "n_clicks"),
            Input("auth-submit-btn", "n_clicks"),
            Input("auth-email-input", "n_submit"),
            Input("auth-password-input", "n_submit"),
        ],
        [
            State("auth-mode-store", "data"),
            State("auth-display-name-input", "value"),
            State("auth-email-input", "value"),
            State("auth-password-input", "value"),
        ],
        prevent_initial_call="initial_duplicate",
    )
    def handle_auth_and_session(
        _header,
        logout_clicks,
        _submit_clicks,
        _email_submit,
        _pw_submit,
        auth_mode,
        display_name,
        email_input,
        password_input,
    ):
        triggered = ctx.triggered_id

        if triggered == "logout-button" and logout_clicks:
            if should_use_rp_logout():
                logout_url = f"{get_public_requests_prefix()}auth/logout"
                return [no_update] * 11 + [logout_url]
            if flask.has_request_context():
                flask.session.pop("_portal_oauth_provider", None)
            logout_user()
            return _unauthenticated_response(clear_inputs=True)

        if triggered in {"auth-submit-btn", "auth-email-input", "auth-password-input"}:
            if not is_local_auth_enabled():
                return _unauthenticated_response(
                    "Password sign-in is disabled for this portal. Please use an external sign-in provider.",
                    clear_inputs=True,
                )

            email = (email_input or "").strip().lower()
            password = password_input or ""

            if not email or "@" not in email or len(password) < 8:
                return _unauthenticated_response(
                    "Enter a valid email address and a password of at least 8 characters."
                )

            with Session(postgres_engine) as session:
                user = session.scalars(
                    select(DashboardUser).where(func.lower(DashboardUser.email) == email)
                ).first()

                if auth_mode == "register":
                    if user is not None:
                        return _unauthenticated_response(
                            "An account with this email already exists. Please sign in instead."
                        )
                    user = DashboardUser(
                        email=email,
                        display_name=(display_name or "").strip() or None,
                        auth_provider="local",
                        password_hash=generate_password_hash(password),
                    )
                    session.add(user)
                    session.commit()
                    session.refresh(user)
                else:
                    if (
                        user is None
                        or not user.password_hash
                        or not check_password_hash(user.password_hash, password)
                    ):
                        return _unauthenticated_response(
                            "Invalid email or password (or this account uses external SSO sign-in)."
                        )

                if flask.has_request_context():
                    flask.session.permanent = True
                    flask.session.pop("_portal_oauth_provider", None)
                login_user(user, remember=False)
                return _build_authenticated_response(user)

        # Initial page load: check existing Flask-Login session
        pending_err = pop_pending_auth_error()
        try:
            with Session(postgres_engine) as session:
                user = get_or_create_current_user(session)
                return _build_authenticated_response(user)
        except AuthenticationError:
            return _unauthenticated_response(
                error_message=pending_err,
                clear_inputs=True,
            )