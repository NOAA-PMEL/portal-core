import dash_design_kit as ddk
from dash import html
from portal_core.config_loader import get_config
from portal_core.utils import portal_asset_url


def create_header(app):
    """Create the application header with logo, centered title, and user info."""
    return ddk.Header(
        id="header",
        children=[
            ddk.Logo(
                portal_asset_url(get_config().HEADER_LOGO),
                style={"padding": "8px 12px", "maxHeight": "80px"},
            ),
            ddk.Title(
                get_config().PAGE_TITLE,
                style={
                    "position": "absolute",
                    "left": "50%",
                    "transform": "translateX(-50%)",
                    "width": "max-content",
                    "maxWidth": "none",
                    "overflow": "visible",
                    "whiteSpace": "nowrap",
                    "margin": 0,
                    "padding": 0,
                },
            ),
            html.Div(
                style={
                    "position": "absolute",
                    "right": "24px",
                    "top": "50%",
                    "transform": "translateY(-50%)",
                    "display": "flex",
                    "alignItems": "center",
                    "gap": "16px",
                },
                children=[
                    html.Div(
                        id="user-welcome",
                        children="You are not logged in...",
                        style={
                            "textAlign": "right",
                            "fontSize": "12px",
                            "lineHeight": "1.35",
                            "color": "#d0d7de",
                        },
                    ),
                    html.Div(
                        id="logout-container",
                        style={"display": "none"},
                        children=[
                            html.Button(
                                "LOGOUT",
                                id="logout-button",
                                n_clicks=0,
                            )
                        ],
                    ),
                ],
            ),
        ],
        style={"height": "96px", "position": "relative"},
        border_width="2",
    )