import dash_design_kit as ddk
from dash import html, dcc
from portal_core.config_loader import get_config
from portal_core.utils import portal_asset_url

def create_footer(app):
    """Create the application footer with links and version info"""

    # Build legal links dynamically
    legal_elements = []
    for i, link in enumerate(get_config().LEGAL_LINKS):
        if i > 0:
            legal_elements.append(" | ")
        legal_elements.append(dcc.Link(link["text"], href=link["url"]))
    
    
    return ddk.Card(
        width=100,
        style={
            "marginBottom": "0",
            "padding": "6px 20px",
            "display": "flex",
            "flexDirection": "row",
            "alignItems": "center",
            "justifyContent": "space-between",
            "gap": "16px",
            "flexWrap": "nowrap",
            "fontSize": "12px",
            "lineHeight": "1.3",
        },
        children=[
            html.Div(
                style={
                    "display": "flex",
                    "alignItems": "center",
                    "gap": "10px",
                    "flexWrap": "wrap",
                    "minWidth": 0,
                },
                children=[
                    html.Img(
                        src=portal_asset_url(get_config().FOOTER_LOGO),
                        style={"height": "26px", "width": "auto", "flexShrink": 0},
                    ),
                    dcc.Link(
                        get_config().FOOTER_ORG_NAME,
                        href=get_config().FOOTER_ORG_URL,
                    ),
                    html.Span("·", style={"opacity": 0.5}),
                    dcc.Link(
                        get_config().CONTACT_EMAIL,
                        href=f"mailto:{get_config().CONTACT_EMAIL}",
                    ),
                    html.Span("·", style={"opacity": 0.5}),
                    html.Span(children=legal_elements),
                ],
            ),
            html.Div(
                style={
                    "fontSize": "11px",
                    "opacity": 0.65,
                    "whiteSpace": "nowrap",
                    "flexShrink": 0,
                    "marginLeft": "auto",
                },
                children=[f"Version {get_config().VERSION}"],
            ),
        ],
    )