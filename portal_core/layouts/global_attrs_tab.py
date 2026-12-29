from typing import Optional
from dash import html, dcc
from portal_core.constants import _BORDER_COLOR, _input_style, _label_style
from portal_core.layouts.changes_bar import diff_badge_children, diff_badge_style
from portal_core.utils import _section_label


def render_global_attr_note(extra_text=None):
    """Blue left-border callout explaining that fields map to NetCDF global attributes."""
    base = "These fields map directly to global attributes in your netCDF file."
    if extra_text:
        base = f"{base} {extra_text}"
    return html.Div(
        style={
            "display": "flex",
            "alignItems": "flex-start",
            "gap": "9px",
            "backgroundColor": "#1a1a1a",
            "border": "1px solid #4f8ef7",
            "borderLeft": "3px solid #3faef7",
            "borderRadius": "4px",
            "padding": "9px 12px",
            "marginBottom": "18px",
            "fontSize": "11px",
            "color": "#666",
            "lineHeight": "1.6",
        },
        children=[
            html.Span("ⓘ", style={"color": "#4f8ef7", "flexShrink": "0", "marginTop": "1px"}),
            html.Span([
                base + " If anything looks wrong, fix it here - or correct the attribute in the source file and re-upload. ",
            ]),
        ],
    )


def render_field_label(text: str, field_key: str):
    """
    Label + a hidden-by-default dot that update_field_dots() reveals when
    metadata-diff-store shows this field as changed. field_key must match
    a key in FIXED_GLOBAL_ATTR_FIELDS (metadata_diff.py) exactly.
    """
    return html.Div(
        style={'display': 'flex', 'alignItems': 'center', 'gap': '6px', 'marginBottom': '4px'},
        children=[
            html.Label(text, style={**_label_style, 'marginBottom': '0'}),
            html.Span(
                id={'type': 'nc-field-dot', 'field': field_key},
                className='nc-field-dot',
                style={'display': 'none'},
                children=[],
            ),
        ],
    )


def build_global_attrs_tab(
    title: str = "Global Attributes",
    description: str = (
        "Review the global attributes imported from your netCDF file. "
        "Correct any values that look wrong before saving."
    ),
    extra_note: str = None,
    portal_sections: list = None,
    universal_sections: list = None,
):
    """
    Reusable Global Attributes modal tab container.
    Portals inject domain-specific sections (e.g., OceanSITES Identification)
    via `portal_sections` while keeping universal NetCDF sections shared.
    """
    children = [
        html.Div(
            id={"type": "nc-field-err", "field": "filename"},
            className="nc-field-err",
            style={"marginBottom": "12px"},
            children=[],
        ),
        html.H4(title, style={"color": "#e0e0e0", "marginBottom": "10px"}),
        html.P(description, style={"color": "#999", "marginBottom": "20px"}),
        render_global_attr_note(extra_text=extra_note),
    ]
    if portal_sections:
        children.extend(portal_sections)
    if universal_sections:
        children.extend(universal_sections)
    return html.Div(children=children)

# -----------------------------------------------------------------------------
# Helper: monospace attribute-key hint that sits between the label and input.
# Mirrors the pattern used in the arctic spatial coverage tab for nc_key hints.
# -----------------------------------------------------------------------------
def _nc_key(key: str):
    return html.Span(
        key,
        style={
            'display': 'block',
            'fontSize': '9px',
            'fontFamily': 'monospace',
            'color': '#444',
            'marginBottom': '4px'
        }
    )

def _field_block(label: str, nc_key: str, field_key: str, component):
    """
    label       - what the user reads, e.g. 'Data mode'
    nc_key      - the netCDF attribute name show in monospace under it
    field_key   - the DB column name; must match the 'field' on a Problem
    component   - the dcc.Input / dcc.Dropdown itself 
    """
    return html.Div(
        id={'type': 'nc-field-wrap', 'field': field_key},
        className='nc-field-wrap',
        children=[
            render_field_label(label, field_key),
            _nc_key(nc_key),
            component,
            html.Div(
                id={'type': 'nc-field-err', 'field': field_key},
                className='nc-field-err',
                children=[]
            )
        ]
    )

def _err_text(
    message: str,
    severity: str,
    link_text: Optional[str] = None,
    link_url: Optional[str] = None,
):
    """
    Renders clean, minimal inline validation text below field elements.
    """
    if not message:
        return []
        
    is_error = severity == 'error'
    text_color = '#ff4d4d' if is_error else '#f7b44f'
    message_children = [html.Span(message)]
    if link_text and link_url and link_text in message:
        before, _, after = message.partition(link_text)
        message_children = []
        if before:
            message_children.append(html.Span(before))
        message_children.append(html.A(
            link_text,
            href=link_url,
            target='_blank',
            rel='noopener noreferrer',
        ))
        if after:
            message_children.append(html.Span(after))

    return html.Div(
        style={
            'color': text_color,
            'fontSize': '11px',
            'marginTop': '5px',
            'display': 'flex',
            'alignItems': 'flex-start',
            'gap': '4px',
            'fontWeight': '500'
        },
        children=[
            html.Span("✕" if is_error else "⚠️", style={'fontSize': '10px', 'marginTop': '1px'}),
            html.Span(message_children, style={'whiteSpace': 'pre-line'})
        ]
    )
# -----------------------------------------------------------------------------
# Helper: build the coverage field (for lat/lon min/max and vertical min/max)
# -----------------------------------------------------------------------------
def _coverage_field(field_id: str, label: str, nc_key: str, placeholder: str, diff_field: str = None):
    return _field_block(
        label=label,
        nc_key=nc_key,
        field_key=diff_field or nc_key,
        component=dcc.Input(
            id=field_id,
            type='text', # Needed to turn to text to preserve decimal places (e.g. 50.00 instead of 50)
            step='any',
            debounce=True,
            style=_input_style,
            placeholder=placeholder,
        ),
    )

# -----------------------------------------------------------------------------
# Helper: add extra attribute row (used in the callbacks)
# -----------------------------------------------------------------------------
def _extra_attr_row_children(uid: str, key: str, value: str, var_uid: str, removed: bool, is_original: bool,
    key_problem: dict = None,
    value_problem: dict = None,):
    """
    Builds the inner children of one extra-attr row. Factored out of the _extra_attr_row function so
    the soft-remove/undo callback can regenerate ONLY this row's contents via a MATCH-scoped Output, 
    without ever touching the container's children list (which seems to cause a visual glitch in the UI)
    """
    if var_uid is not None:
        key_id = {'type': 'nc-var-extra-attr-key', 'index': var_uid, 'attr_uid': uid}
        value_id = {'type': 'nc-var-extra-attr-value', 'index': var_uid, 'attr_uid': uid}
        dot = html.Span(
            id={'type': 'nc-var-extra-attr-dot', 'index': var_uid, 'attr_uid': uid},
            className='nc-field-dot', # Pulls in hover action definitions
            style={'display': 'none'},
            children=[]
        )
    else:
        key_id = {'type': 'nc-extra-attr-key', 'index': uid}
        value_id = {'type': 'nc-extra-attr-value', 'index': uid}
        dot = html.Span(
            id={'type': 'nc-extra-attr-dot', 'index': uid},
            className='nc-field-dot', # Matches your working CSS hover class selector
            style={'display': 'none'},
            children=[]
        )
    strike = {'textDecoration': 'line-through', 'color': '#777'} if removed else {}
    if var_uid is not None:
        action_id = {'type': 'btn-action-nc-var-extra-attr', 'index': var_uid, 'attr_uid': uid}
    else:
        action_id = {'type': 'btn-action-nc-extra-attr', 'index': uid}

    # Style configuration variables dynamically
    btn_text = 'Undo' if removed else 'Remove'
    btn_style = {
        'backgroundColor': 'rgba(0, 210, 255, 0.08)' if removed else 'rgba(247,111,111,.08)',
        'border': '1px solid rgba(0, 210, 255, 0.18)' if removed else '1px solid rgba(247,111,111,.18)',
        'borderRadius': '4px',
        'color': '#00d2ff' if removed else '#f76f6f',
        'cursor': 'pointer',
        'fontSize': '11px',
        'padding': '3px 9px',
        'flexShrink': '0'
    }

    # Render a single button container element
    action_button = html.Button(btn_text, id=action_id, n_clicks=0, style=btn_style)
    
    base_val_cls = 'nc-var-extra-attr-value' if var_uid is not None else 'nc-extra-attr-value'
    val_cls = (
        f"{base_val_cls} is-{value_problem['severity']}"
        if (value_problem and not removed) else base_val_cls
    )
    val_err_children = (
        _err_text(
            value_problem['message'],
            value_problem['severity'],
            value_problem.get('link_text'),
            value_problem.get('link_url'),
        )
        if (
            value_problem
            and not removed
            and value_problem.get('field') == (key or '').strip()
        ) else []
    )

    value_input = dcc.Input(
        id=value_id,
        className=val_cls,
        type='text',
        value=value,
        placeholder='value',
        debounce=True,
        disabled=removed,
        style={
            **_input_style,
            'flex': '2',
            'fontSize': '12px',
            **strike
        },
    )
    if var_uid is not None:
        value_input = html.Div(
            style={'display': 'flex', 'flexDirection': 'column', 'flex': '2', 'minWidth': 0},
            children=[
                value_input,
                html.Div(
                    id={'type': 'nc-var-extra-attr-err', 'index': var_uid, 'attr_uid': uid},
                    className='nc-field-err',
                    children=val_err_children,
                ),
            ],
        )
    else:
        value_input = html.Div(
            style={'display': 'flex', 'flexDirection': 'column', 'flex': '2', 'minWidth': 0},
            children=[
                value_input,
                html.Div(
                    id={'type': 'nc-extra-attr-err', 'index': uid},
                    className='nc-field-err',
                    children=val_err_children,
                ),
            ],
        )

    base_key_cls = 'nc-var-extra-attr-key' if var_uid is not None else 'nc-extra-attr-key'
    key_cls = (
        f"{base_key_cls} is-{key_problem['severity']}"
        if (key_problem and not removed) else base_key_cls
    )
    key_err_children = (
        _err_text(key_problem['message'], key_problem['severity'])
        if (key_problem and not removed) else []
    )

    key_input = dcc.Input(
        id=key_id,
        className=key_cls,
        type='text',
        value=key,
        placeholder='attribute name',
        debounce=True,
        disabled=removed,
        style={
            **_input_style,
            'flex': '1',
            'fontFamily': 'monospace',
            'fontSize': '12px',
            **strike
        },
    )
    key_err_id = (
        {'type': 'nc-var-extra-attr-key-err', 'index': var_uid, 'attr_uid': uid}
        if var_uid is not None else
        {'type': 'nc-extra-attr-key-err', 'index': uid}
    )
    key_col = html.Div(
        style={'display': 'flex', 'flexDirection': 'column', 'flex': '1', 'minWidth': 0},
        children=[
            key_input,
            html.Div(
                id=key_err_id,
                className='nc-field-err',
                children=key_err_children,
            ),
        ],
    )

    return [
        dot,
        key_col,
        value_input,
        html.Span(
            className='nc-field-dot',
            style=diff_badge_style('removed'),
            children=diff_badge_children('removed', f"was: {value}" if value else None),
        ) if removed else None,
        action_button
    ]
    
def _extra_attr_row(uid: str, key: str = '', value: str = '', var_uid: str=None, removed: bool = False, is_original: bool = False,
    key_problem: dict = None,
    value_problem: dict = None):
    """
    A single key/value row for the extra_global_attrs section.
    Rendered by callback into nc-extra-attrs-container.

    uid - unique string id (e.g. str(uuid.uuid4()))
    key - pre-populated attribute name (from file parse)
    value - pre-populated attribute value (from file parse)
    var_uid - pass teh parent variable's uid when this row lives inside a
                variable card's extra-attributes list. This swaps the 
                component id "type"s to a variable scoped set so the 
                remove button doesn't collide with the global attributes
                remove button.
    removed - true if this row was soft-removed (cross-out, undo shown)
    is_original - true if this key existed in the ORIGINAL parsed file. 
    """
    row_id = (
        {'type': 'nc-var-extra-attr-row', 'index': var_uid, 'attr_uid': uid}
        if var_uid is not None else
        {'type': 'nc-extra-attr-row', 'index': uid}
    )

    return html.Div(
        id=row_id,
        style={
            'backgroundColor': '#1c1c1c' if removed else '#252525',
            'border': '1px solid #333' if removed else f'1px solid {_BORDER_COLOR}',
            'borderRadius': '6px',
            'padding': '8px 12px',
            'display': 'flex',
            'alignItems': 'center',
            'gap': '10px',
            'marginBottom': '6px', 
            'opacity': '0.55' if removed else '1'
        },
        children=_extra_attr_row_children(uid, key, value, var_uid, removed, is_original,
                key_problem=key_problem,value_problem=value_problem)
    )