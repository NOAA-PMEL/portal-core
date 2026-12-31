from dash import dcc, html
from portal_core.auth import (
    get_configured_oauth_providers,
    get_public_requests_prefix,
    is_local_auth_enabled,
)
from portal_core.config_loader import get_config
from portal_core.constants import _input_style, _label_style


def create_auth_modal():
    """Create the blocking Sign-In / Create Account modal shown when unauthenticated."""
    requests_prefix = get_public_requests_prefix()
    local_enabled = is_local_auth_enabled()

    providers = get_configured_oauth_providers()
    oauth_buttons = [
        html.A(
            p["label"],
            href=f"{requests_prefix}auth/login/{p['id']}",
            style={
                "display": "block",
                "width": "100%",
                "textAlign": "center",
                "padding": "10px 14px",
                "marginBottom": "10px",
                "borderRadius": "4px",
                "border": "1px solid #3a3a3a",
                "backgroundColor": "#2a2d34",
                "color": "#f1f3f5",
                "textDecoration": "none",
                "fontWeight": "600",
                "fontSize": "13px",
                "boxSizing": "border-box",
            },
        )
        for p in providers
    ]

    divider = (
        html.Div(
            "or continue with email",
            style={
                "textAlign": "center",
                "color": "#888",
                "fontSize": "11px",
                "textTransform": "uppercase",
                "letterSpacing": "0.06em",
                "margin": "14px 0",
            },
        )
        if (oauth_buttons and local_enabled)
        else None
    )

    no_providers_notice = (
        html.Div(
            "No sign-in providers are currently active. Check server authentication configuration.",
            style={
                "color": "#aaa",
                "fontSize": "12px",
                "padding": "10px 12px",
                "border": "1px solid #3a3a3a",
                "borderRadius": "4px",
                "marginBottom": "12px",
            },
        )
        if (not local_enabled and not oauth_buttons)
        else None
    )

    return html.Div(
        id="auth-modal-overlay",
        style={
            "position": "fixed",
            "inset": 0,
            "backgroundColor": "rgba(0, 0, 0, 0.78)",
            "zIndex": 2000,
            "display": "none",
            "alignItems": "center",
            "justifyContent": "center",
        },
        children=[
            dcc.Store(id="auth-mode-store", data="login"),
            dcc.Location(id="portal-auth-redirect", refresh=True),
            html.Div(
                style={
                    "width": "400px",
                    "maxWidth": "92vw",
                    "backgroundColor": "#1e1e1e",
                    "border": "1px solid #3a3a3a",
                    "borderRadius": "8px",
                    "padding": "28px",
                    "boxShadow": "0 12px 32px rgba(0,0,0,0.55)",
                    "color": "#e0e0e0",
                },
                children=[
                    html.H3(
                        get_config().PAGE_TITLE,
                        style={"margin": "0 0 6px 0", "fontSize": "18px", "color": "#fff"},
                    ),
                    html.P(
                        id="auth-modal-subtitle",
                        children="Sign in to manage and submit your datasets.",
                        style={"margin": "0 0 18px 0", "fontSize": "13px", "color": "#aaa"},
                    ),
                    *oauth_buttons,
                    *([no_providers_notice] if no_providers_notice else []),
                    html.Div(
                        id="auth-error-banner",
                        style={
                            "display": "none",
                            "backgroundColor": "rgba(255, 107, 107, 0.12)",
                            "border": "1px solid rgba(255, 107, 107, 0.35)",
                            "color": "#ff6b6b",
                            "borderRadius": "4px",
                            "padding": "8px 12px",
                            "fontSize": "12px",
                            "marginBottom": "12px",
                        },
                    ),
                    *([divider] if divider else []),
                    html.Div(
                        id="auth-local-form-container",
                        style={"display": "block" if local_enabled else "none"},
                        children=[
                            html.Div(
                                id="auth-name-wrapper",
                                style={"display": "none", "marginBottom": "12px"},
                                children=[
                                    html.Label("Full Name", style=_label_style),
                                    dcc.Input(
                                        id="auth-display-name-input",
                                        type="text",
                                        placeholder="Dr. Jane Doe",
                                        style=_input_style,
                                    ),
                                ],
                            ),
                            html.Div(
                                style={"marginBottom": "12px"},
                                children=[
                                    html.Label("Email Address", style=_label_style),
                                    dcc.Input(
                                        id="auth-email-input",
                                        type="email",
                                        placeholder="you@institution.org",
                                        n_submit=0,
                                        style=_input_style,
                                    ),
                                ],
                            ),
                            html.Div(
                                style={"marginBottom": "16px"},
                                children=[
                                    html.Label("Password", style=_label_style),
                                    dcc.Input(
                                        id="auth-password-input",
                                        type="password",
                                        placeholder="••••••••",
                                        n_submit=0,
                                        style=_input_style,
                                    ),
                                ],
                            ),
                            html.Button(
                                id="auth-submit-btn",
                                children="Sign In",
                                n_clicks=0,
                                style={
                                    "width": "100%",
                                    "padding": "10px",
                                    "backgroundColor": "#2563eb",
                                    "color": "#fff",
                                    "border": "none",
                                    "borderRadius": "4px",
                                    "fontWeight": "600",
                                    "fontSize": "13px",
                                    "cursor": "pointer",
                                },
                            ),
                            html.Div(
                                style={"marginTop": "14px", "textAlign": "center", "fontSize": "12px"},
                                children=[
                                    html.Button(
                                        id="auth-toggle-mode-btn",
                                        children="Need an account? Create one",
                                        n_clicks=0,
                                        style={
                                            "background": "none",
                                            "border": "none",
                                            "color": "#60a5fa",
                                            "cursor": "pointer",
                                            "textDecoration": "underline",
                                            "fontSize": "12px",
                                        },
                                    )
                                ],
                            ),
                        ],
                    ),
                ],
            ),
        ],
    )