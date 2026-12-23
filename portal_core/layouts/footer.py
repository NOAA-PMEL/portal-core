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
    
    
    return html.Footer(
        style={
            "width": "100%",
            "boxSizing": "border-box",
            "marginTop": "8px",
            "padding": "8px 28px",
            "display": "flex",
            "flexDirection": "row",
            "alignItems": "center",
            "justifyContent": "space-between",
            "gap": "24px",
            "flexWrap": "nowrap",
            "backgroundColor": "#080f18",
            "borderTop": "1px solid rgba(148, 163, 184, 0.15)",
            "fontSize": "12px",
            "lineHeight": "1.35",
            "color": "#94a3b8",
        },
        children=[
            html.Div(
                style={
                    "display": "flex",
                    "alignItems": "center",
                    "gap": "14px",
                    "flexWrap": "wrap",
                    "minWidth": 0,
                },
                children=[
                    html.Img(
                        src=portal_asset_url(get_config().FOOTER_LOGO),
                        style={
                            "height": "28px",
                            "width": "auto",
                            "flexShrink": 0,
                            "marginRight": "4px",
                        },
                    ),
                    dcc.Link(
                        get_config().FOOTER_ORG_NAME,
                        href=get_config().FOOTER_ORG_URL,
                    ),
                    html.Span("·", style={"opacity": 0.45}),
                    dcc.Link(
                        get_config().CONTACT_EMAIL,
                        href=f"mailto:{get_config().CONTACT_EMAIL}",
                    ),
                    html.Span("·", style={"opacity": 0.45}),
                    html.Span(children=legal_elements),
                ],
            ),
            html.Div(
                style={
                    "fontSize": "11.5px",
                    "color": "#64748b",
                    "whiteSpace": "nowrap",
                    "flexShrink": 0,
                    "marginLeft": "auto",
                },
                children=[f"Version {get_config().VERSION}"],
            ),
        ],
    )