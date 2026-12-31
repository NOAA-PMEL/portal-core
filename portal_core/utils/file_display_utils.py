"""
Utility functions for displaying file lists across the application
(in wizard and submission table)
"""
import os
import pandas as pd
from dash import html
from portal_core.constants import UPLOAD_DIRECTORY


def format_file_size(size_bytes):
    """Convert bytes to human readable format"""
    if size_bytes is None or pd.isna(size_bytes):
        return "Unknown"
    size_val = float(size_bytes)
    for unit in ["B", "KB", "MB", "GB"]:
        if size_val < 1024.0:
            return f"{size_val:.1f} {unit}"
        size_val /= 1024.0
    return f"{size_val:.1f} TB"


def _build_scan_badge(scan_status: str):
    status = (scan_status or "clean").strip().lower()
    base_pill = {
        "fontSize": "11px",
        "fontWeight": "600",
        "padding": "2px 8px",
        "borderRadius": "999px",
        "marginLeft": "8px",
        "whiteSpace": "nowrap",
    }
    if status in ("pending_scan", "scanning"):
        return (
            html.Span(
                [
                    html.Span(
                        style={
                            "display": "inline-block",
                            "width": "10px",
                            "height": "10px",
                            "border": "2px solid rgba(247, 180, 79, 0.3)",
                            "borderTopColor": "#f7b44f",
                            "borderRadius": "50%",
                            "marginRight": "6px",
                            "flexShrink": "0",
                            "animation": "portal-spin 0.8s linear infinite",
                        }
                    ),
                    "Scanning…",
                ],
                style={
                    **base_pill,
                    "display": "inline-flex",
                    "alignItems": "center",
                    "color": "#f7b44f",
                    "backgroundColor": "rgba(247, 180, 79, 0.14)",
                    "border": "1px solid rgba(247, 180, 79, 0.4)",
                },
            ),
            "#665229",
        )
    if status == "quarantined":
        return (
            html.Span(
                "🛡️ Quarantined",
                style={
                    **base_pill,
                    "color": "#ff6b6b",
                    "backgroundColor": "rgba(255, 107, 107, 0.15)",
                    "border": "1px solid rgba(255, 107, 107, 0.45)",
                },
            ),
            "rgba(255, 107, 107, 0.55)",
        )
    if status == "scan_error":
        return (
            html.Span(
                "⚠️ Scan Error",
                style={
                    **base_pill,
                    "color": "#ff8787",
                    "backgroundColor": "rgba(255, 107, 107, 0.12)",
                    "border": "1px solid rgba(255, 107, 107, 0.4)",
                },
            ),
            "rgba(255, 107, 107, 0.45)",
        )
    return (
        html.Span(
            "✓ Scan passed",
            style={
                **base_pill,
                "color": "#38d9a9",
                "backgroundColor": "rgba(56, 217, 169, 0.12)",
                "border": "1px solid rgba(56, 217, 169, 0.35)",
            },
        ),
        "#444",
    )


def create_file_item(
    filename,
    file_size=None,
    file_type=None,
    file_id=None,
    show_delete=True,
    context="wizard",
    scan_status="clean",
    scan_detail=None,
):
    """
    Helper function to create a styled file list item with malware scan status badge.
    """
    if isinstance(file_size, (int, float)) and not pd.isna(file_size):
        file_size = format_file_size(file_size)

    if context == "wizard":
        delete_id = {"type": "wizard-delete-file", "index": file_id}
    elif context == "dropdown":
        delete_id = {"type": "dropdown-delete-file", "index": file_id}
    else:
        delete_id = {"type": "generic-delete-file", "index": file_id}

    normalized_status = (scan_status or "clean").strip().lower()
    badge_el, border_color = _build_scan_badge(normalized_status)

    children = [
        html.Div(
            [
                html.Span("📄", style={"marginRight": "8px", "fontSize": "16px"}),
                html.Span(
                    filename,
                    style={
                        "color": "#e0e0e0",
                        "fontWeight": "bold",
                        "flex": 1,
                        "wordBreak": "break-word",
                    },
                ),
                badge_el,
            ],
            style={"display": "flex", "alignItems": "center", "marginBottom": "5px"},
        ),
        html.Div(
            [
                html.Span(
                    f"Type: {file_type or 'Unknown'}",
                    style={"color": "#999", "fontSize": "12px", "marginRight": "15px"},
                ),
                html.Span(
                    f"Size: {file_size or 'Unknown'}",
                    style={"color": "#999", "fontSize": "12px"},
                ),
                html.Span(
                    "Delete",
                    id=delete_id if file_id else None,
                    n_clicks=0,
                    style={
                        "color": "red",
                        "fontSize": "12px",
                        "marginLeft": "auto",
                        "cursor": "pointer",
                        "textDecoration": "underline",
                        "display": "inline-block" if show_delete else "none",
                    },
                )
                if show_delete
                else None,
            ],
            style={"display": "flex", "alignItems": "center"},
        ),
    ]

    if normalized_status in ("quarantined", "scan_error"):
        default_reason = (
            "Blocked by malware scan and moved to quarantine. Delete this file and upload a clean replacement."
            if normalized_status == "quarantined"
            else "Malware scan could not verify this file. Delete and re-upload, or contact support."
        )
        detail_msg = f"{scan_detail} — {default_reason}" if scan_detail else default_reason
        children.append(
            html.Div(
                detail_msg,
                style={
                    "marginTop": "7px",
                    "fontSize": "11.5px",
                    "color": "#ff8787",
                    "lineHeight": "1.35",
                },
            )
        )

    return html.Div(
        children,
        style={
            "padding": "12px",
            "backgroundColor": "#212121",
            "borderRadius": "5px",
            "marginBottom": "10px",
            "border": f"1px solid {border_color}",
        },
    )


def create_file_list_from_dataframe(
    df, submission_id, show_delete=True, context="wizard", empty_message=None
):
    """
    Create a list of file items from a dataframe.
    Only probes UPLOAD_DIRECTORY for legacy rows where size_bytes is NULL and scan_status == 'clean'.
    """
    if df.empty:
        default_message = (
            "No files uploaded yet" if context == "wizard" else "No files in this submission"
        )
        message = empty_message or default_message
        return [
            html.Div(
                message, style={"color": "#999", "fontStyle": "italic", "padding": "10px"}
            )
        ]

    file_list = []
    safe_sid = os.path.basename(str(submission_id))
    for _, row in df.iterrows():
        safe_name = os.path.basename(str(row["filename"]))
        scan_status = (row.get("scan_status") if "scan_status" in row else None) or "clean"
        scan_detail = row.get("scan_detail") if "scan_detail" in row else None
        raw_size = row.get("size_bytes") if "size_bytes" in row else None

        file_size = None if raw_size is None or pd.isna(raw_size) else int(raw_size)
        if file_size is None and scan_status == "clean" and UPLOAD_DIRECTORY:
            clean_path = os.path.join(UPLOAD_DIRECTORY, safe_sid, safe_name)
            if os.path.exists(clean_path):
                file_size = os.path.getsize(clean_path)

        ext = safe_name.rsplit(".", 1)[-1].upper() if "." in safe_name else "FILE"
        file_list.append(
            create_file_item(
                filename=safe_name,
                file_size=file_size,
                file_type=ext,
                file_id=row["id"],
                show_delete=show_delete,
                context=context,
                scan_status=scan_status,
                scan_detail=scan_detail,
            )
        )
    return file_list


def _normalize_upload(contents, filename):
    """
    dcc.Upload returns scalars when multiple=False and lists when multiple=True.
    Instance config varies by portal, so normalize at runtime.
    """
    if contents is None:
        return [], []
    if not isinstance(contents, list):
        return [contents], [filename]
    return contents, filename


def build_banner(message, *, tone="ok", spinner=False, close_id="grid-notifications-close"):
    """Build a dismissible status banner for grid or top-level notification containers."""
    if tone == "warn":
        bg, border, color = "rgba(252, 211, 77, 0.14)", "rgba(252, 211, 77, 0.45)", "#f59e0b"
    elif tone == "queued":
        bg, border, color = "rgba(148, 163, 184, 0.14)", "rgba(148, 163, 184, 0.4)", "#cbd5e1"
    elif tone == "error":
        bg, border, color = "rgba(255, 107, 107, 0.12)", "rgba(255, 107, 107, 0.4)", "#ff6b6b"
    else:
        bg, border, color = "rgba(56, 217, 169, 0.11)", "rgba(56, 217, 169, 0.35)", "#38d9a9"

    title_attr = message if isinstance(message, str) else None
    text_span = html.Span(
        message,
        title=title_attr,
        style={
            "overflow": "hidden",
            "textOverflow": "ellipsis",
            "whiteSpace": "nowrap",
        },
    )

    content = (
        html.Span(
            [
                html.Span(
                    style={
                        "display": "inline-block",
                        "width": "11px",
                        "height": "11px",
                        "border": "2px solid rgba(203, 213, 225, 0.35)",
                        "borderTopColor": color,
                        "borderRadius": "50%",
                        "marginRight": "8px",
                        "flexShrink": "0",
                        "animation": "portal-spin 0.8s linear infinite",
                    }
                ),
                text_span,
            ],
            style={"display": "inline-flex", "alignItems": "center", "minWidth": 0, "overflow": "hidden"},
        )
        if spinner
        else text_span
    )

    resolved_close_id = (
        {"type": "grid-notifications-close", "index": "banner"}
        if close_id == "grid-notifications-close"
        else close_id
    )

    return html.Div(
        [
            content,
            html.Button(
                "✕",
                id=resolved_close_id,
                n_clicks=0,
                title="Dismiss",
                style={
                    "background": "transparent",
                    "border": "none",
                    "color": color,
                    "cursor": "pointer",
                    "fontSize": "14px",
                    "lineHeight": "1",
                    "padding": "4px 4px 4px 12px",
                    "opacity": "0.85",
                    "flexShrink": 0,
                },
            ),
        ],
        style={
            "display": "inline-flex",
            "alignItems": "center",
            "justifyContent": "space-between",
            "gap": "8px",
            "height": "36px",
            "minWidth": "420px",
            "maxWidth": "820px",
            "boxSizing": "border-box",
            "backgroundColor": bg,
            "border": f"1px solid {border}",
            "borderRadius": "6px",
            "color": color,
            "padding": "0 12px",
            "lineHeight": "1.2",
            "fontSize": "12px",
            "marginBottom": "0",
            "fontWeight": "500",
        },
    )