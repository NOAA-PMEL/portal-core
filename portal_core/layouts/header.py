import dash_design_kit as ddk
from dash import html
from portal_core.config_loader import get_config
from portal_core.utils import portal_asset_url


def create_header(app):
    """Create the application header with logo, centered title, and user info."""
    return ddk.Header(
        id="header",
        children=[
            html.Div(
                style={"flex": "1", "display": "flex", "alignItems": "center"},
                children=[
                    ddk.Logo(
                        portal_asset_url(get_config().HEADER_LOGO),
                        style={"padding": 15},
                    ),
                ],
            ),
            html.Div(
                style={"flex": "0 0 auto", "textAlign": "center"},
                children=[
                    ddk.Title(
                        get_config().PAGE_TITLE,
                        style={"margin": 0, "float": "none"},
                    ),
                ],
            ),
            html.Div(
                style={
                    "flex": "1",
                    "display": "flex",
                    "alignItems": "center",
                    "justifyContent": "flex-end",
                    "gap": "16px",
                    "paddingRight": "24px",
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
        style={
            "height": "140px",
            "display": "flex",
            "alignItems": "center",
            "justifyContent": "space-between",
        },
        border_width="3",
    )