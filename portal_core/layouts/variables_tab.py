from typing import Any
import uuid
from dash import html, dcc
from portal_core.constants import (
    _label_style,
    _input_style,
    _BORDER_COLOR,
    _TEXT_COLOR,
)
from portal_core.utils import _section_label
from portal_core.utils.netcdf_parser import _format_value_for_ui
from portal_core.layouts.global_attrs_tab import _extra_attr_row


VAR_FIELD_COMPONENT_TYPES: dict[str, str] = {
    "standard_name": "nc-var-standard-name",
    "long_name": "nc-var-long-name",
    "units": "nc-var-units",
    "_FillValue": "nc-var-fill-value",
    "coordinates": "nc-var-coordinates",
    "axis": "nc-var-axis",
    "flag_values": "nc-var-flag-values",
    "flag_meanings": "nc-var-flag-meanings",
}

DEFAULT_VARIABLE_ROLES: dict[str, dict[str, Any]] = {
    "data": {
        "label": "Data",
        "color": "#b968e0",
        "fields": [
            {"field": "standard_name", "label": "Standard name", "placeholder": "CF  standard name"},
            {"field": "long_name", "label": "Long name", "placeholder": "Descriptive name"},
            {"field": "units", "label": "Units", "placeholder": "e.g. meters"},
            {"field": "_FillValue", "label": "Fill value", "placeholder": "e.g. NaNf", "monospace": True},
            {"field": "coordinates", "label": "Coordinates", "placeholder": "e.g. TIME LATITUDE LONGITUDE", "monospace": True, "span": 2},
        ],
        "persisted_fields": ("standard_name", "long_name", "units", "_FillValue", "coordinates"),
    },
    "coordinate": {
        "label": "Coord",
        "color": "#38d9a9",
        "fields": [
            {"field": "standard_name", "label": "Standard name", "placeholder": "CF  standard name"},
            {"field": "long_name", "label": "Long name", "placeholder": "Descriptive name"},
            {"field": "units", "label": "Units", "placeholder": "e.g. meters"},
            {"field": "axis", "label": "Axis", "placeholder": "x / Y / Z / T", "monospace": True},
        ],
        "persisted_fields": ("standard_name", "long_name", "units", "axis"),
    },
}


def merge_variable_roles(
    extra_roles: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Return built-in `data` and `coordinate` roles merged with any portal-declared roles."""
    merged = dict(DEFAULT_VARIABLE_ROLES)
    if extra_roles:
        merged.update(extra_roles)
    return merged


# ----------------------------------------------------------
# Dimension pill strip
# ----------------------------------------------------------
def _dimension_pill(name: str, size: int, unlimited: bool = False):
    """A single dimension pill showing name = size with optional unlimited tag."""
    return html.Div(
        style={
            'display': 'inline-flex',
            'alignItems': 'baseline',
            'gap': '0',
            'backgroundColor': '#1e1e1e',
            'border': f'1px solid {_BORDER_COLOR}',
            'borderRadius': '3px',
            'padding': '3px 8px',
            'fontFamily': 'monospace',
            'fontSize': '11px',
            'whiteSpace': 'nowrap',
        },
        children=[
            html.Span(name, style={'color': '#4f8ef7'}),
            html.Span('=', style={'color': '#333', 'margin': '0 3px'}),
            html.Span(
                str(size),
                style={'color': '#38d9a9' if unlimited else '#888'},
            ),
            html.Span(
                'unlimited',
                style={
                    'fontSize': '9px',
                    'fontWeight': '600',
                    'backgroundColor': 'rgba(56,217,169,.1)',
                    'color': '#38d9a9',
                    'border': '1px solid rgba(56,217,169,.2)',
                    'borderRadius': '2px',
                    'padding': '1px 4px',
                    'marginLeft': '5px',
                    'fontFamily': 'inherit',
                },
            ) if unlimited else None,
        ],
    )


def _dimension_strip(dimensions: list):
    """Compact pill strip showing all file dimensions above the variable cards."""
    return html.Div(
        style={
            'display': 'flex',
            'alignItems': 'center',
            'gap': '6px',
            'flexWrap': 'wrap',
            'padding': '8px 12px',
            'backgroundColor': '#1a1a1a',
            'border': '1px solid #2a2a2a',
            'borderRadius': '5px',
            'marginBottom': '18px',
        },
        children=[
            html.Span(
                'Dimensions',
                style={
                    'fontSize': '10px',
                    'fontWeight': '600',
                    'color': '#666',
                    'textTransform': 'uppercase',
                    'letterSpacing': '.06em',
                    'marginRight': '2px',
                    'flexShrink': '0',
                },
            ),
            *[
                _dimension_pill(
                    name=d['name'],
                    size=d['size'],
                    unlimited=d.get('unlimited', False),
                )
                for d in dimensions
            ],
        ],
    )


# ----------------------------------------------------------
# Variable errors count pill
# ----------------------------------------------------------
def _var_err_pill_style():
    return {
        'fontSize': '10px',
        'fontWeight': '700',
        'textTransform': 'uppercase',
        'letterSpacing': '0.06em',
        'padding': '2px 8px',
        'borderRadius': '4px',
        'lineHeight': '1.4',
        'whiteSpace': 'nowrap',
        'color': '#ff4d4d',
        'backgroundColor': '#2a1215',
        'border': '1px solid rgba(255, 77, 77, 0.45)',
        'display': 'inline-flex',
        'alignItems': 'center',
        'gap': '4px',
        'boxShadow': '0 1px 3px rgba(0,0,0,0.3)',
    }


def _var_warn_pill_style():
    return {
        **_var_err_pill_style(),
        'color': '#f7b44f',
        'backgroundColor': 'rgba(247, 180, 79, .1)',
        'border': '1px solid rgba(247, 180, 79, .45)',
        'marginLeft': '6px',
    }


# ----------------------------------------------------------
# Imported Variable Card
# ----------------------------------------------------------
def _var_type_badge(
    var_type: str,
    variable_roles: dict[str, dict[str, Any]] | None = None,
):
    """Neutral silver badge identifying the variable role without colliding with status colors."""
    roles = merge_variable_roles(variable_roles)
    label = roles.get(var_type, {}).get('label', var_type)
    return html.Span(
        label,
        style={
            'fontSize': '10px',
            'padding': '2px 7px',
            'borderRadius': '3px',
            'fontWeight': '600',
            'color': '#cbd5e1',
            'background': 'rgba(203,213,225,.08)',
            'border': '1px solid rgba(203,213,225,.15)',
        },
    )


def _var_field_label(label: str, uid: str, field_key: str):
    return html.Div(
        style={'display': 'flex', 'alignItems': 'center', 'gap': '6px', 'marginBottom': '4px'},
        children=[
            html.Label(label, style={**_label_style, 'marginBottom': '0'}),
            html.Span(
                id={'type': 'nc-var-field-dot', 'index': uid, 'field': field_key},
                className='nc-field-dot',
                style={'display': 'none'},
                children=[],
            ),
        ],
    )


def _attr_inputs_for_type(
    uid: str,
    var_type: str,
    attributes: dict,
    variable_roles: dict[str, dict[str, Any]] | None = None,
):
    """Return attribute input Divs configured for `var_type`."""
    def _field(label, component, span=1, field_key=None):
        style = {'gridColumn': f'span {span}'} if span > 1 else {}

        if not field_key:
            return html.Div(style=style, children=[html.Label(label, style=_label_style), component])

        return html.Div(
            id={'type': 'nc-var-field-wrap', 'index': uid, 'field': field_key},
            className='nc-field-wrap',
            style=style,
            children=[
                _var_field_label(label, uid, field_key),
                component,
                html.Div(
                    id={'type': 'nc-var-field-err', 'index': uid, 'field': field_key},
                    className='nc-field-err',
                    children=[],
                ),
            ],
        )

    def _inp(comp_id, placeholder, db_key, monospace=False):
        display_value = _format_value_for_ui(attributes.get(db_key, None))
        return dcc.Input(
            id=comp_id,
            type='text',
            value=display_value,
            placeholder=placeholder,
            debounce=True,
            style={
                **_input_style,
                **({'fontFamily': 'monospace', 'fontSize': '12px'} if monospace else {}),
            },
        )

    roles = merge_variable_roles(variable_roles)
    role_cfg = roles.get(var_type)
    if role_cfg and 'fields' in role_cfg:
        rendered = []
        for spec in role_cfg['fields']:
            field_key = spec['field']
            comp_type = spec.get('component_type') or VAR_FIELD_COMPONENT_TYPES.get(
                field_key, f'nc-var-attr-{field_key}'
            )
            rendered.append(
                _field(
                    spec['label'],
                    _inp(
                        {'type': comp_type, 'index': uid},
                        spec.get('placeholder', ''),
                        field_key,
                        monospace=bool(spec.get('monospace', False)),
                    ),
                    span=int(spec.get('span', 1)),
                    field_key=field_key,
                )
            )
        return rendered

    return [
        _field(k, _inp({'type': 'nc-var-atrr-k', 'index': uid}, '', k))
        for k in attributes.keys()
    ]


def _var_card_body_children(
    uid: str,
    var_type: str,
    attributes: dict,
    extra_store_data: list,
    variable_roles: dict[str, dict[str, Any]] | None = None,
):
    """Body content of a variable card, built lazily on first expand."""
    attr_inputs = _attr_inputs_for_type(
        uid, var_type, attributes, variable_roles=variable_roles
    )

    if extra_store_data:
        extra_attr_children = [
            _extra_attr_row(
                uid=e['uid'],
                key=e['key'],
                value=e['value'],
                var_uid=uid,
                is_original=e.get('is_original', False),
                removed=e.get('removed', False),
            )
            for e in extra_store_data
        ]
    else:
        extra_attr_children = [
            html.P(
                'No extra attributes',
                style={'color': '#555', 'fontStyle': 'italic', 'fontSize': '12px', 'marginBottom': '8px'},
            )
        ]

    return [
        html.Div(
            id={'type': 'nc-var-record-err', 'index': uid},
            style={'marginTop': '-6px', 'marginBottom': 'px'},
            children=[],
        ),
        html.Div(
            style={
                'display': 'grid',
                'gridTemplateColumns': '1fr 1fr 1fr',
                'gap': '12px',
                'marginBottom': '16px',
            },
            children=attr_inputs,
        ),
        _section_label('Extra attributes'),
        html.Div(
            id={'type': 'nc-var-extra-section-err', 'index': uid},
            children=[],
        ),
        html.Div(id={'type': 'nc-var-extra-container', 'index': uid}, children=extra_attr_children),
        html.Button(
            '+ add attribute',
            id={'type': 'btn-add-nc-var-attr', 'index': uid},
            n_clicks=0,
            style={
                'backgroundColor': 'rgba(79,142,247,.05)',
                'border': f'1px dashed {_BORDER_COLOR}',
                'borderRadius': '4px',
                'color': '#4f8ef7',
                'cursor': 'pointer',
                'fontSize': '11px',
                'fontWeight': '600',
                'padding': '5px 12px',
                'fontFamily': 'inherit',
                'marginTop': '8px',
                'transition': 'all 0.2s ease',
            },
        ),
    ]


def _imported_var_card(
    uid: str,
    name: str,
    var_type: str,
    dtype: str,
    dimensions: str,
    attributes: dict,
    original_extra_attrs=None,
    variable_roles: dict[str, dict[str, Any]] | None = None,
):
    """Lightweight variable card shell: header + always-mounted store + lazy empty body."""
    original_extra_attrs = original_extra_attrs or {}
    extra_attrs_dict = attributes.get('extra_attrs', {}) or {}

    initial_store_data = [
        {
            'uid': str(uuid.uuid4()),
            'key': k,
            'value': _format_value_for_ui(v),
            'is_original': k in original_extra_attrs,
            'removed': False,
        }
        for k, v in extra_attrs_dict.items()
    ]
    for k, v in original_extra_attrs.items():
        if k not in extra_attrs_dict:
            initial_store_data.append({
                'uid': str(uuid.uuid4()),
                'key': k,
                'value': _format_value_for_ui(v),
                'is_original': True,
                'removed': True,
            })

    return html.Div(
        id={'type': 'nc-var-card', 'index': uid},
        className='nc-var-card',
        style={
            'backgroundColor': '#252525',
            'border': f'1px solid {_BORDER_COLOR}',
            'borderRadius': '6px',
            'marginBottom': '10px',
            'overflow': 'hidden',
        },
        children=[
            html.Div(
                id={'type': 'nc-var-card-header', 'index': uid},
                className='nc-var-card-hd',
                n_clicks=0,
                style={
                    'display': 'flex',
                    'alignItems': 'center',
                    'justifyContent': 'space-between',
                    'padding': '10px 14px',
                    'backgroundColor': '#2a2a2a',
                    'borderBottom': f'1px solid {_BORDER_COLOR}',
                    'borderTopLeftRadius': '6px',
                    'borderTopRightRadius': '6px',
                    'cursor': 'pointer',
                },
                children=[
                    html.Div(
                        style={'display': 'flex', 'alignItems': 'center', 'gap': '10px'},
                        children=[
                            html.Span(
                                '▶',
                                id={'type': 'nc-var-arrow', 'index': uid},
                                style={'fontSize': '12px', 'color': '#666'},
                            ),
                            html.Div(
                                style={'display': 'flex', 'alignItems': 'center', 'gap': '8px'},
                                children=[
                                    html.Span(
                                        name,
                                        style={
                                            'fontSize': '13px',
                                            'fontWeight': '600',
                                            'fontFamily': 'monospace',
                                            'color': _TEXT_COLOR,
                                        },
                                    ),
                                    html.Span(
                                        style={'fontSize': '11px', 'color': '#666'},
                                        children=[
                                            html.Span(
                                                id={'type': 'nc-var-field-wrap', 'index': uid, 'field': 'dtype'},
                                                className='nc-field-wrap',
                                                children=[
                                                    html.Span(dtype, className='nc-var-dtype'),
                                                ],
                                            ),
                                            ' ⋅ ',
                                            html.Span(
                                                id={'type': 'nc-var-field-wrap', 'index': uid, 'field': 'dimensions'},
                                                className='nc-field-wrap',
                                                children=[
                                                    html.Span(f'({dimensions})', className='nc-var-dimensions'),
                                                ],
                                            ),
                                        ],
                                    ),
                                    _var_type_badge(var_type, variable_roles=variable_roles),
                                ],
                            ),
                        ],
                    ),
                    html.Div(
                        style={'display': 'flex', 'alignItems': 'center'},
                        children=[
                            html.Span(
                                id={'type': 'nc-var-err-count', 'index': uid},
                                style={'display': 'none'},
                                children=[],
                            ),
                            html.Span(
                                id={'type': 'nc-var-warn-count', 'index': uid},
                                style={'display': 'none'},
                                children=[],
                            ),
                        ],
                    ),
                ],
            ),
            dcc.Store(id={'type': 'nc-var-extra-store', 'index': uid}, data=initial_store_data),
            html.Div(
                id={'type': 'nc-var-card-body', 'index': uid},
                style={'display': 'none', 'padding': '16px'},
                children=[],
            ),
        ],
    )


# ----------------------------------------------------------
# Main Tab Layout
# ----------------------------------------------------------
def build_variables_tab(
    variable_roles: dict[str, dict[str, Any]] | None = None,
    title: str = 'Variables',
    description: str = (
        'Variables are imported from your netCDF file. '
        'Review and correct their attributes, or add/remove any attributes.'
    ),
):
    roles = merge_variable_roles(variable_roles)
    filter_options = [('All', 'all')] + [
        (cfg.get('label', role_key), role_key) for role_key, cfg in roles.items()
    ]
    _placeholder_dims = [
        {'name': 'Latitude', 'size': 0, 'unlimited': False},
        {'name': 'Longitude', 'size': 0, 'unlimited': False},
        {'name': 'Time', 'size': 0, 'unlimited': True},
    ]
    return html.Div(
        children=[
            html.H4(title, style={'color': '#e0e0e0', 'marginBottom': '10px'}),
            html.P(description, style={'color': '#999', 'marginBottom': '20px'}),
            html.Div(
                id='nc-dimension-strip',
                children=[_dimension_strip(_placeholder_dims)],
            ),
            html.Div(
                style={
                    'display': 'flex',
                    'gap': '12px',
                    'marginBottom': '16px',
                    'alignItems': 'center',
                },
                children=[
                    dcc.Input(
                        id='nc-var-search',
                        type='text',
                        placeholder='Search variables...',
                        debounce=False,
                        style={**_input_style, 'flex': '1', 'fontSize': '12px'},
                    ),
                    html.Div(
                        id='nc-var-filter-btns',
                        style={'display': 'flex', 'gap': '3px'},
                        children=[
                            html.Button(
                                label,
                                id={'type': 'nc-var-filter-btn', 'index': val},
                                n_clicks=0,
                                style={
                                    'background': 'none',
                                    'border': f'1px solid {"#2d2d2d" if val != "all" else "rgba(79,142,247,.25)"}',
                                    'borderRadius': '3px',
                                    'color': '#4f8ef7' if val == 'all' else '#999',
                                    'backgroundColor': 'rgba(79,142,247,.08)' if val == 'all' else 'none',
                                    'fontSize': '10px',
                                    'fontWeight': '600',
                                    'padding': '4px 8px',
                                    'cursor': 'pointer',
                                    'textTransform': 'uppercase',
                                    'letterSpacing': '.04em',
                                    'fontFamily': 'inherit',
                                },
                            )
                            for label, val in filter_options
                        ],
                    ),
                    html.Button(
                        'Group by Type',
                        id='nc-var-group-btn',
                        n_clicks=0,
                        style={
                            'background': 'transparent',
                            'border': '1px solid #2d2d2d',
                            'borderRadius': '3px',
                            'color': '#999',
                            'fontSize': '10px',
                            'fontWeight': '600',
                            'padding': '4px 8px',
                            'cursor': 'pointer',
                            'textTransform': 'uppercase',
                            'letterSpacing': '.04em',
                            'whiteSpace': 'nowrap',
                            'fontFamily': 'inherit',
                        },
                    ),
                ],
            ),
            html.Div(
                id='nc-var-count',
                style={
                    'fontSize': '11px',
                    'color': '#4f8ef7',
                    'fontWeight': '600',
                    'textTransform': 'uppercase',
                    'letterSpacing': '.04em',
                    'marginBottom': '10px',
                },
                children='0 variables',
            ),
            html.Div(
                id='nc-var-cards-container',
                children=[
                    html.P(
                        'No variables imported yet.',
                        id='nc-var-empty-msg',
                        style={
                            'color': '#555',
                            'fontStyle': 'italic',
                            'fontSize': '12px',
                            'marginBottom': '8px',
                        },
                    )
                ],
            ),
            dcc.Store(id='nc-vars-store', data=[]),
            dcc.Store(id='nc-var-filter-store', data='all'),
            dcc.Store(id='nc-var-group-store', data=False),
        ]
    )