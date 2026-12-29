from portal_core.layouts.main_layout import get_layout
from portal_core.layouts.preview_card import create_preview_card
from portal_core.layouts.submission_card import create_submission_card
from portal_core.layouts.footer import create_footer
from portal_core.layouts.wizard_layout import create_wizard_layout
from portal_core.layouts.header import create_header
from portal_core.layouts.metadata_modal import create_metadata_modal
from portal_core.layouts.auth_modal import create_auth_modal
from portal_core.layouts.changes_bar import (
    build_ledger_children,
    diff_badge_children,
    diff_badge_style,
)
from portal_core.layouts.global_attrs_tab import (
    render_global_attr_note,
    render_field_label,
    global_field_component_id,
    render_declarative_global_fields,
    build_universal_global_sections,
    build_global_attrs_tab,
    _nc_key,
    _field_block,
    _err_text,
    _coverage_field,
    _extra_attr_row_children,
    _extra_attr_row,
)
from portal_core.layouts.variables_tab import (
    VAR_FIELD_COMPONENT_TYPES,
    DEFAULT_VARIABLE_ROLES,
    merge_variable_roles,
    build_variables_tab,
    _dimension_pill,
    _dimension_strip,
    _var_err_pill_style,
    _var_warn_pill_style,
    _var_type_badge,
    _var_field_label,
    _attr_inputs_for_type,
    _var_card_body_children,
    _imported_var_card,
)

__all__ = [
    "get_layout",
    "create_preview_card",
    "create_submission_card",
    "create_footer",
    "create_wizard_layout",
    "create_header",
    "create_metadata_modal",
    "create_auth_modal",
    "build_ledger_children",
    "diff_badge_children",
    "diff_badge_style",
    "render_global_attr_note",
    "render_field_label",
    "global_field_component_id",
    "render_declarative_global_fields",
    "build_universal_global_sections",
    "build_global_attrs_tab",
    "_nc_key",
    "_field_block",
    "_err_text",
    "_coverage_field",
    "_extra_attr_row_children",
    "_extra_attr_row",
    "VAR_FIELD_COMPONENT_TYPES",
    "DEFAULT_VARIABLE_ROLES",
    "merge_variable_roles",
    "build_variables_tab",
    "_dimension_pill",
    "_dimension_strip",
    "_var_err_pill_style",
    "_var_warn_pill_style",
    "_var_type_badge",
    "_var_field_label",
    "_attr_inputs_for_type",
    "_var_card_body_children",
    "_imported_var_card",
]