import dash_design_kit as ddk
import dash_ag_grid as dag
from dash import dcc, html
from portal_core.config_loader import get_config

_TEAL_BG = "rgba(56,217,169,0.07)"
_TEAL_BORDER = "rgba(56,217,169,0.25)"
_TEAL = "#38d9a9"
_RED_BG = "rgba(247,111,111,0.10)"
_RED_BORDER = "rgba(247,111,111,0.20)"
_RED = "#f76f6f"
_TEXT = "#e0e0e0"
_TEXT_MUTED = "#999"
_SURFACE = "#252525"
_BORDER = "1px solid #333"

def _action_btn(label, btn_id, variant="ghost"):
    """
    Reusable button. 
    variant: "teal" | "red" | "ghost"
    """
    if variant == "teal":
        style = {
            "backgroundColor": _TEAL_BG,
            "border": f"1px solid {_TEAL_BORDER}",
            "color": _TEAL
        }
    elif variant == "red":
        style = {
            "backgroundColor": _RED_BG,
            "border": f"1px solid {_RED_BORDER}",
            "color": _RED
        }
    elif variant == "ghost":
        style = {
            "backgroundColor": "transparent",
            "border": "1px solid #444",
            "color": _TEXT_MUTED
        }

    return html.Button(
        label,
        id=btn_id,
        n_clicks=0,
        style={
            **style,
            "height": "28px",
            "boxSizing": "border-box",
            "display": "inline-flex",
            "alignItems": "center",
            "borderRadius": "5px",
            "cursor": "pointer",
            "fontSize": "12px",
            "fontWeight": "600",
            "padding": "0 10px",
            "lineHeight": "1",
            "letterSpacing": "0.01em",
            "whiteSpace": "nowrap",
        }
    )

def _bulk_modal(modal_id, title, message_id, cancel_id, confirm_id, confirm_label, confirm_variant="red"):
    """
    Reusable modal shell - same structure for both delete and clone.
    confirm_variant: "red" | "teal"
    """
    confirm_style = {
        "backgroundColor": _TEAL_BG if confirm_variant == "teal" else _RED_BG,
        "border": f"1px solid {_TEAL_BORDER if confirm_variant == 'teal' else _RED_BORDER}",
        "color": _TEAL if confirm_variant == "teal" else _RED,
        "borderRadius": "4px",
        "cursor": "pointer",
        "fontSize": "12px",
        "fontWeight": "600",
        "padding": "6px 14px"
    }

    return html.Div(
        id=modal_id,
        style={'display': 'none'},
        children=[
            #Dark backdrop
            html.Div(
                style={
                    "position": "fixed",
                    "inset": "0",
                    "backgroundColor": "rgba(0,0,0,0.65)",
                    "zIndex": 9998,
                }
            ),
            # Modal box
            html.Div(
                style={
                    "position": "fixed",
                    "top": "50%", "left": "50%",
                    "transform": "translate(-50%, -50%)",
                    "zIndex": 9999,
                    "backgroundColor": _SURFACE,
                    "border": "1px solid #3a3a3a",
                    "borderRadius": "6px",
                    "padding": "28px 32px",
                    "minWidth": "400px",
                    "maxWidth": "480px",
                    "boxShadow": "0 12px 40px rgba(0,0,0,0.6)",
                },
                children=[
                    html.H3(
                        title,
                        style={
                            "color": _TEXT,
                            "marginTop": 0,
                            "marginBottom": "8px",
                            "fontSize": "15px",
                            "fontWeight": "600"
                        }
                    ),
                    html.P(
                        id=message_id,
                        style={
                            "color": _TEXT_MUTED,
                            "fontSize": "13px",
                            "marginBottom": "24px",
                            "lineHeight": "1.6"
                        }
                    ),
                    html.Div(
                        style={"display": "flex", "gap": "8px", "justifyContent": "flex-end"},
                        children=[
                            # Cancel - always ghost
                            html.Button(
                                "Cancel",
                                id=cancel_id,
                                n_clicks=0,
                                style={
                                    "backgroundColor": "transparent",
                                    "border": "1px solid #444", 
                                    "color": _TEXT_MUTED,
                                    "borderRadius": "4px",
                                    "cursor": "pointer",
                                    "fontSize": "12px",
                                    "fontWeight": "600",
                                    "padding": "6px 14px"
                                },
                            ),
                            # Confirm - teal or red
                            html.Button(
                                confirm_label,
                                id=confirm_id,
                                n_clicks=0,
                                style=confirm_style
                            ),
                        ],
                    ),
                ],
            ),
        ],
    )

def create_submission_card():
    column_defs = [
        {
            "field": "checkbox",
            "headerName": "",
            "checkboxSelection": True,
            "headerCheckboxSelection": True,
            "width": 48,
            "maxWidth": 48,
            "pinned": "left",
            "lockPosition": True,
            "sortable": False,
            "filter": False,
            "resizable": False,
            "suppressMenu": True,
            "suppressMovable": True,
        },
        {
            "field": "id",
            "headerName": "Submission",
            "filter": True,
            "width": 165,
            "minWidth": 145,
            "maxWidth": 185,
            "cellRenderer": "SubmissionIdRenderer",
            "cellClass": "overflow-visible",
            "cellStyle": {
                "overflow": "visible",
                "display": "flex",
                "alignItems": "center",
            },
        },
        {
            "headerName": "Data Files",
            "field": "data_files",
            "colId": "data_files",
            "cellRenderer": "DataFileListRenderer",
            "autoHeight": True,
            "flex": 2,
            "minWidth": 280,
            "maxWidth": 520,
            "filter": True,
            "cellStyle": {
                "display": "flex",
                "alignItems": "center",
                "overflow": "hidden"
            },
        },
        {
            "headerName": "Supplemental Files",
            "field": "supp_files",
            "colId": "supp_files",
            "cellRenderer": "SuppFileListRenderer",
            "autoHeight": True,
            "flex": 1,
            "minWidth": 155,
            "maxWidth": 280,
            "filter": True,
            "cellStyle": {
                "display": "flex",
                "alignItems": "center",
            },
        },
    ]

    if get_config().SHOW_VALIDATION_COUNTS:
        column_defs.append(
            {
                "colId": "validation",
                "headerName": "Validation",
                "valueGetter": {
                    "function": "params.data.error_count == null ? -1 : (params.data.error_count * 100000) + (params.data.warning_count || 0)"
                },
                "cellRenderer": "ValidationRenderer",
                "width": 215,
                "minWidth": 115,
                "maxWidth": 245,
                "filter": False,
                "cellStyle": {
                    "display": "flex",
                    "alignItems": "center",
                    "paddingLeft": "8px",
                    "paddingRight": "8px",
                },
            }
        )

    column_defs.extend(
        [
            {
              "field": "date_created",
              "headerName": "Date Created",
              "filter": True,
              "width": 152,
              "minWidth": 144,
              "maxWidth": 172,
              "cellStyle": {
                  "display": "flex",
                  "alignItems": "center",
                  "overflow": "hidden",
              },
          },
            {
                "field": "date_submitted",
                "headerName": "Date Submitted",
                "filter": True,
                "autoHeight": True,
                "flex": 1,
                "minWidth": 280,
                "maxWidth": 440,
                "cellRenderer": "DateSubmittedRenderer",
                "comparator": {"function": "compareLastSubmitted"},
                "cellStyle": {
                    "display": "flex",
                    "alignItems": "center",
                    "overflow": "hidden",
                },
            },
            {
                "headerName": "Edit",
                "field": "edit",
                "headerClass": "ag-header-center",
                "width": 95,
                "maxWidth": 105,
                "sortable": False,
                "filter": False,
                "resizable": False,
                "suppressMenu": True,
                "cellRenderer": "EditDropdownButton",
                "cellClass": "overflow-visible",
                "cellStyle": {
                    "display": "flex",
                    "justifyContent": "center",
                    "alignItems": "center",
                },
            },
            {
                "field": "submit",
                "headerName": "Submit",
                "headerClass": "ag-header-center",
                "width": 105,
                "maxWidth": 115,
                "sortable": False,
                "filter": False,
                "resizable": False,
                "suppressMenu": True,
                "cellRenderer": "SubmitDropdownButton",
                "cellClass": "overflow-visible",
                "cellStyle": {
                    "display": "flex",
                    "justifyContent": "center",
                    "alignItems": "center",
                },
            },
        ]
    )

    return ddk.Card(
        id="past-submissions",
        width=100,
        children=[
    
            # --- Delete confirmation modal --------
            _bulk_modal(
                modal_id="delete-confirm-modal",
                title="Delete submissions?",
                message_id="delete-modal-message",
                cancel_id="delete-cancel-btn",
                confirm_id="delete-confirm-btn",
                confirm_label="Yes, Delete",
                confirm_variant="red",
            ),

            # --- Clone confirmation modal --------
            _bulk_modal(
                modal_id="clone-confirm-modal",
                title="Clone submissions?",
                message_id="clone-modal-message",
                cancel_id="clone-cancel-btn",
                confirm_id="clone-confirm-btn",
                confirm_label="Yes, Clone",
                confirm_variant="teal",
            ),

            # -- Stores ------------------
            dcc.Store(id="pending-delete-ids", data=[]),
            dcc.Store(id="pending-clone-ids", data=[]),
            dcc.Store(id="pending-submit-payload", data=None),
            dcc.Store(id="selected-submissions", data=[]),
            dcc.Store(id="open-metadata-store", data=None),
            dcc.Store(id="new-submission-ids", data=[]), # used to track new submissions so the new badge can be used in the grid.
            dcc.Store(id="pending-delivery-store", data=None),
            dcc.Interval(
                id="delivery-poll-interval",
                interval=2000,
                n_intervals=0,
                max_intervals=30,
                disabled=True,
            ),

            # Top toolbar: "+ New Submission" + inline Bulk Actions Bar (no vertical layout shift)
            html.Div(
                id="submissions-toolbar",
                style={
                    "display": "flex",
                    "alignItems": "center",
                    "justifyContent": "flex-start",
                    "gap": "10px",
                    "flexWrap": "nowrap",
                    "height": "36px",
                    "marginBottom": "10px",
                    "minWidth": 0,
                },
                children=[
                    html.Button(
                        id="new-submission",
                        n_clicks=0,
                        children=["+ New Submission"],
                        style={
                            "height": "36px",
                            "boxSizing": "border-box",
                            "padding": "0 16px",
                            "display": "inline-flex",
                            "alignItems": "center",
                            "fontSize": "13px",
                            "fontWeight": 600,
                            "letterSpacing": "0.01em",
                            "color": "#ffffff",
                            "backgroundColor": "#0284c7",
                            "border": "1px solid #38bdf8",
                            "borderRadius": "6px",
                            "cursor": "pointer",
                            "whiteSpace": "nowrap",
                            "flexShrink": 0,
                        },
                    ),
                    html.Div(
                        id="bulk-actions-bar",
                        style={"display": "none"},
                        children=[
                            html.Span(
                                id="selection-count",
                                style={
                                    "fontSize": "12px",
                                    "fontWeight": 600,
                                    "color": _TEXT_MUTED,
                                    "marginRight": "4px",
                                    "whiteSpace": "nowrap",
                                },
                            ),
                            _action_btn("📄 Clone selected", "bulk-clone-btn", variant="teal"),
                            _action_btn("🗑️ Delete selected", "bulk-delete-btn", variant="red"),
                            _action_btn("✕ Cancel", "cancel-selection-btn", variant="ghost"),
                        ],
                    ),
                    html.Div(
                        id="grid-notifications",
                        style={
                            "display": "flex",
                            "alignItems": "center",
                            "minWidth": 0,
                            "flex": "0 1 auto",
                        },
                    ),
                ],
            ),

            dag.AgGrid(
                id="submissions",
                style={
                    "minHeight": "360px",
                    "width": "100%",
                },
                defaultColDef={
                    "cellRenderer": "markdown",
                    "sortable": True,
                    "resizable": True,
                },
                columnSize="responsiveSizeToFit",
                dashGridOptions={
                    "headerHeight": 38,
                    "rowSelection": "multiple",
                    "suppressRowClickSelection": True,
                    "masterDetail": True,
                    "detailRowAutoHeight": True,
                    "getRowId": "params.data.id",
                    "suppressRowTransform": True,
                },
                columnDefs=column_defs,
                getRowId="params.data.id",
            ),
        ],
        style={"display": "none"},
    )