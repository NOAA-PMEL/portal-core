from dash import html
from portal_core.config_loader import get_config
from portal_core.utils import portal_asset_url


def create_header(app):
    """Create the application header with logo, centered title, and user info."""
    return html.Header(
        id="header",
        style={
            "height": "82px",
            "width": "100%",
            "boxSizing": "border-box",
            "padding": "0 28px",
            "marginBottom": "12px",
            "position": "relative",
            "display": "flex",
            "alignItems": "center",
            "justifyContent": "space-between",
            "background": "linear-gradient(180deg, #07111e 0%, #0c1929 100%)",
            "borderBottom": "1px solid rgba(56, 189, 248, 0.2)",
            "boxShadow": "0 2px 10px rgba(0, 0, 0, 0.35)",
        },
        children=[
            html.Div(
                style={"display": "flex", "alignItems": "center", "zIndex": 1},
                children=[
                    html.Img(
                        src=portal_asset_url(get_config().HEADER_LOGO),
                        alt=get_config().PAGE_TITLE,
                        style={
                            "height": "54px",
                            "width": "auto",
                            "display": "block",
                        },
                    ),
                ],
            ),
            html.Div(
                get_config().PAGE_TITLE,
                style={
                    "position": "absolute",
                    "left": "50%",
                    "transform": "translateX(-50%)",
                    "whiteSpace": "nowrap",
                    "fontSize": "19px",
                    "fontWeight": 600,
                    "letterSpacing": "0.09em",
                    "textTransform": "uppercase",
                    "color": "#f1f5f9",
                    "pointerEvents": "none",
                },
            ),
            html.Div(
                style={
                    "display": "flex",
                    "alignItems": "center",
                    "gap": "14px",
                    "zIndex": 1,
                },
                children=[
                    html.Div(
                        id="user-welcome",
                        children="You are not logged in...",
                        style={
                            "textAlign": "right",
                            "fontSize": "11.5px",
                            "lineHeight": "1.35",
                            "color": "#94a3b8",
                        },
                    ),
                    html.Div(
                        id="logout-container",
                        style={"display": "none"},
                        children=[
                            html.Button(
                                "Log out",
                                id="logout-button",
                                n_clicks=0,
                                style={
                                    "padding": "6px 14px",
                                    "fontSize": "12px",
                                    "fontWeight": 600,
                                    "letterSpacing": "0.02em",
                                    "color": "#e2e8f0",
                                    "backgroundColor": "rgba(148, 163, 184, 0.1)",
                                    "border": "1px solid rgba(148, 163, 184, 0.3)",
                                    "borderRadius": "6px",
                                    "cursor": "pointer",
                                    "whiteSpace": "nowrap",
                                },
                            )
                        ],
                    ),
                ],
            ),
        ],
    )