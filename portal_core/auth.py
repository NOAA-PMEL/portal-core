"""
Application-level authentication using Flask-Login and Authlib (OAuth2 / OIDC + Local Passwords).
"""
import hashlib
import os
from typing import Optional

import flask
from authlib.integrations.flask_client import OAuth
from flask_login import LoginManager, login_user, logout_user
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from werkzeug.middleware.proxy_fix import ProxyFix

from portal_core.config_loader import get_config
from portal_core.constants import connection_string, postgres_engine
from portal_core.models.metadata import DashboardUser
from portal_core.utils.logger import app_logger as log

login_manager = LoginManager()
oauth = OAuth()


def _resolve_active_auth_providers() -> list[dict]:
    """
    Build the list of enabled OAuth/OIDC providers whose required env vars are set.

    Reads declarative entries from `config.yaml` (`auth_providers:`).
    If none are declared in `config.yaml`, falls back to legacy env vars
    (`GOOGLE_*`, `GITHUB_*`, `OIDC_*`) with no hardcoded agency labels.
    """
    try:
        declared = list(getattr(get_config(), "AUTH_PROVIDERS", []) or [])
    except RuntimeError:
        declared = []

    if not declared:
        declared = [
            {
                "id": "google",
                "label": "Continue with Google",
                "type": "google",
                "enabled": True,
                "client_id_env": "GOOGLE_CLIENT_ID",
                "client_secret_env": "GOOGLE_CLIENT_SECRET",
                "metadata_url_env": None,
                "scope": "openid email profile",
                "acr_values": None,
                "authorize_params": {},
            },
            {
                "id": "github",
                "label": "Continue with GitHub",
                "type": "github",
                "enabled": True,
                "client_id_env": "GITHUB_CLIENT_ID",
                "client_secret_env": "GITHUB_CLIENT_SECRET",
                "metadata_url_env": None,
                "scope": "read:user user:email",
                "acr_values": None,
                "authorize_params": {},
            },
            {
                "id": "oidc",
                "label": os.environ.get("OIDC_BUTTON_LABEL", "Continue with SSO"),
                "type": "oidc",
                "enabled": True,
                "client_id_env": "OIDC_CLIENT_ID",
                "client_secret_env": "OIDC_CLIENT_SECRET",
                "metadata_url_env": "OIDC_METADATA_URL",
                "scope": os.environ.get("OIDC_SCOPE", "openid email profile"),
                "acr_values": os.environ.get("OIDC_ACR_VALUES"),
                "authorize_params": {},
            },
        ]

    active = []
    for spec in declared:
        if not spec.get("enabled", True):
            continue

        ptype = str(spec.get("type") or "oidc").strip().lower()
        cid_env = spec.get("client_id_env")
        csec_env = spec.get("client_secret_env")
        meta_env = spec.get("metadata_url_env")

        client_id = os.environ.get(cid_env) if cid_env else None
        client_secret = os.environ.get(csec_env) if csec_env else None
        if not (client_id and client_secret):
            continue

        metadata_url = os.environ.get(meta_env) if meta_env else None
        if ptype == "oidc" and not metadata_url:
            continue

        active.append(
            {
                **spec,
                "type": ptype,
                "client_id": client_id,
                "client_secret": client_secret,
                "metadata_url": metadata_url,
            }
        )

    return active

def get_configured_oauth_providers() -> list[dict]:
    """Return UI metadata ({id, label}) for active OAuth/OIDC providers."""
    return [{"id": p["id"], "label": p["label"]} for p in _resolve_active_auth_providers()]

def _upsert_oauth_user(
    provider: str,
    email: str,
    provider_sub: Optional[str] = None,
    display_name: Optional[str] = None,
) -> DashboardUser:
    normalized_email = email.strip().lower()
    with Session(postgres_engine) as session:
        user = None
        if provider_sub:
            user = session.scalars(
                select(DashboardUser).where(
                    DashboardUser.auth_provider == provider,
                    DashboardUser.provider_sub == str(provider_sub),
                )
            ).first()

        if user is None:
            user = session.scalars(
                select(DashboardUser).where(func.lower(DashboardUser.email) == normalized_email)
            ).first()

        if user is None:
            user = DashboardUser(
                email=normalized_email,
                auth_provider=provider,
                provider_sub=str(provider_sub) if provider_sub else None,
                display_name=display_name,
            )
            session.add(user)
        else:
            if provider_sub and not user.provider_sub:
                user.provider_sub = str(provider_sub)
                user.auth_provider = provider
            if display_name and not user.display_name:
                user.display_name = display_name

        session.commit()
        session.refresh(user)
        session.expunge(user)
        return user


def init_auth(server: flask.Flask) -> None:
    """Initialize Flask-Login, ProxyFix, Authlib OAuth clients, and auth routes."""
    if getattr(server, "_portal_auth_initialized", False) or "auth_login" in server.view_functions:
        return
    server._portal_auth_initialized = True

    if not server.secret_key:
        env_secret = os.environ.get("FLASK_SECRET_KEY") or os.environ.get("SECRET_KEY")
        if env_secret:
            server.secret_key = env_secret
        else:
            server.secret_key = hashlib.sha256(
                f"portal-core-session:{connection_string}".encode("utf-8")
            ).hexdigest()

    server.config.setdefault("SESSION_COOKIE_HTTPONLY", True)
    server.config.setdefault("SESSION_COOKIE_SAMESITE", "Lax")

    server.wsgi_app = ProxyFix(server.wsgi_app, x_proto=1, x_host=1)

    login_manager.init_app(server)
    oauth.init_app(server)

    @login_manager.user_loader
    def load_user(user_id: str) -> Optional[DashboardUser]:
        try:
            uid = int(user_id)
        except (TypeError, ValueError):
            return None
        with Session(postgres_engine) as session:
            user = session.get(DashboardUser, uid)
            if user is not None:
                session.expunge(user)
            return user

    active_providers = _resolve_active_auth_providers()
    provider_specs = {p["id"]: p for p in active_providers}

    for spec in active_providers:
        ptype = spec["type"]
        if ptype == "google":
            oauth.register(
                name=spec["id"],
                client_id=spec["client_id"],
                client_secret=spec["client_secret"],
                server_metadata_url=(
                    spec.get("metadata_url")
                    or "https://accounts.google.com/.well-known/openid-configuration"
                ),
                client_kwargs={"scope": spec.get("scope") or "openid email profile"},
            )
        elif ptype == "github":
            oauth.register(
                name=spec["id"],
                client_id=spec["client_id"],
                client_secret=spec["client_secret"],
                access_token_url="https://github.com/login/oauth/access_token",
                authorize_url="https://github.com/login/oauth/authorize",
                api_base_url="https://api.github.com/",
                client_kwargs={"scope": spec.get("scope") or "read:user user:email"},
            )
        else:
            oauth.register(
                name=spec["id"],
                client_id=spec["client_id"],
                client_secret=spec["client_secret"],
                server_metadata_url=spec["metadata_url"],
                client_kwargs={"scope": spec.get("scope") or "openid email profile"},
            )

    routes_prefix = os.getenv("DASH_ROUTES_PATHNAME_PREFIX", "/")
    if not routes_prefix.endswith("/"):
        routes_prefix += "/"

    @server.route(f"{routes_prefix}auth/login/<provider>")
    def auth_login(provider: str):
        client = oauth.create_client(provider)
        spec = provider_specs.get(provider)
        if client is None or spec is None:
            flask.abort(404, description=f"OAuth provider '{provider}' is not configured.")
        base_url = flask.request.url.split("?")[0]
        redirect_uri = base_url.replace(f"/auth/login/{provider}", f"/auth/callback/{provider}")

        redirect_kwargs = dict(spec.get("authorize_params") or {})
        if spec.get("acr_values"):
            redirect_kwargs.setdefault("acr_values", spec["acr_values"])

        return client.authorize_redirect(redirect_uri, **redirect_kwargs)

    @server.route(f"{routes_prefix}auth/callback/<provider>")
    def auth_callback(provider: str):
        client = oauth.create_client(provider)
        spec = provider_specs.get(provider)
        if client is None or spec is None:
            flask.abort(404, description=f"OAuth provider '{provider}' is not configured.")

        token = client.authorize_access_token()
        email = None
        provider_sub = None
        display_name = None

        if spec["type"] == "github":
            profile = client.get("user", token=token).json()
            provider_sub = str(profile.get("id")) if profile.get("id") is not None else None
            display_name = profile.get("name") or profile.get("login")
            email = profile.get("email")
            if not email:
                emails_resp = client.get("user/emails", token=token).json()
                primary = next(
                    (e["email"] for e in emails_resp if e.get("primary") and e.get("verified")),
                    None,
                )
                verified = next((e["email"] for e in emails_resp if e.get("verified")), None)
                email = primary or verified
        else:
            userinfo = token.get("userinfo") or client.userinfo(token=token)
            email = userinfo.get("email")
            provider_sub = userinfo.get("sub")
            display_name = userinfo.get("name") or userinfo.get("preferred_username")

        if not email:
            log.error("OAuth login for provider=%s succeeded but returned no verified email.", provider)
            app_root = flask.request.url.split("/auth/")[0] + "/"
            return flask.redirect(f"{app_root}?auth_error=missing_email")

        user = _upsert_oauth_user(
            provider=provider,
            email=email,
            provider_sub=provider_sub,
            display_name=display_name,
        )
        login_user(user, remember=True)
        app_root = flask.request.url.split("/auth/")[0] + "/"
        return flask.redirect(app_root)

    @server.route(f"{routes_prefix}auth/logout")
    def auth_logout():
        logout_user()
        app_root = flask.request.url.split("/auth/")[0] + "/"
        return flask.redirect(app_root)