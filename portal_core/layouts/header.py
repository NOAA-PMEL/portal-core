from dash import html
from portal_core.config_loader import get_config
from portal_core.utils import portal_asset_url


def create_header(app):
    """Create the application header with logo, centered title, and user info."""
    return html.Header(
        id="header",
        style={
            "height": "86px",
            "width": "100%",
            "boxSizing": "border-box",
            "padding": "0 28px",
            "marginBottom": "10px",
            "position": "relative",
            "display": "flex",
            "alignItems": "center",
            "justifyContent": "space-between",
            "backgroundColor": "#050505",
            "borderBottom": "1px solid #262626",
        },
        children=[
            html.Div(
                style={"display": "flex", "alignItems": "center", "zIndex": 1},
                children=[
                    html.Img(
                        src=portal_asset_url(get_config().HEADER_LOGO),
                        alt=get_config().PAGE_TITLE,
                        style={
                            "height": "58px",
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
                    "fontSize": "25px",
                    "fontWeight": 700,
                    "letterSpacing": "0.025em",
                    "textTransform": "uppercase",
                    "color": "#ffffff",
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
                            "fontSize": "12px",
                            "lineHeight": "1.35",
                            "color": "#a3a3a3",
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
                                    "color": "#e5e5e5",
                                    "backgroundColor": "#171717",
                                    "border": "1px solid #383838",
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