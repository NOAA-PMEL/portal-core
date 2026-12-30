"""
Utility functions for the application.
"""
from portal_core.utils.file_operations import sha256sum, save_file, archive_file
from portal_core.utils.assets import portal_asset_url, PORTAL_ASSETS_SEGMENT
from portal_core.utils.preview_utils import make_preview
from portal_core.utils.logger import app_logger
from portal_core.utils.submission_db_utils import (
    delete_file,
    delete_submission,
    get_data_files,
    file_exists,
    lookup_use_by_email,
    get_submissions_with_file_lists,
    update_submission_validation_counts,
    get_submissions_with_counts,
    insert_file,
    insert_submission,
    get_or_create_oads_metadata_id,
    get_oads_metadata_id
)
from portal_core.utils.file_display_utils import create_file_list_from_dataframe, _normalize_upload
from portal_core.utils.identifer_utils import create_submission_id
from portal_core.utils.layout_utils import _section_label
from portal_core.utils.clone_submission import clone_submission
from portal_core.utils.auth_utils import (
    AuthenticationError,
    LOCKED_SUBMISSION_STATUSES,
    SubmissionAccessError,
    SubmissionLockedError,
    get_or_create_current_user,
    is_user_admin,
    require_submission_access,
)
from portal_core.utils.carryover import (
    apply_matching_edits,
    extract_prior_portal_edits,
    filter_matching_edits,
)
from portal_core.utils.vocabularies import (
    download_vocabulary,
    get_file_mtime_ns,
    refresh_vocabularies,
    resolve_vocabulary_path,
    slim_cf_standard_names,
    slim_seavox_collection,
)
from portal_core.utils.netcdf_patcher import ExportResult, NetcdfMetadataPatcher
from portal_core.utils.metadata_diff import build_metadata_diff, summarize_diff_counts
from portal_core.utils.netcdf_parser import (
    NetcdfParser,
    _format_value_for_ui,
    _sanitize_for_json,
    clone_netcdf_metadata,
    load_netcdf_metadata,
    load_original_netcdf_metadata,
    save_netcdf_metadata,
)
from portal_core.utils.cf_validation import (
    CF_STANDARD_NAMES_LINK_TEXT,
    CF_STANDARD_NAMES_LINK_URL,
    ERROR,
    GLOBAL,
    VARIABLE,
    VARIABLE_STRING_FIELDS,
    WARNING,
    Problem,
    blocks_submission,
    count_problems,
    error_count_by_variable,
    global_extra_problems_by_field,
    global_problems_by_field,
    variable_problems_by_name,
    warning_count_by_variable,
)

__all__ = [
    'sha256sum', 
    'save_file', 
    'archive_file',
    'portal_asset_url',
    'PORTAL_ASSETS_SEGMENT',
    'make_preview',
    'app_logger',
    'delete_file',
    'delete_submission',
    'get_data_files',
    'file_exists',
    'lookup_use_by_email',
    'get_submissions_with_file_lists',
    'update_submission_validation_counts',
    'get_submissions_with_counts',
    'insert_file',
    'insert_submission',
    'get_or_create_oads_metadata_id',
    'get_oads_metadata_id',
    'create_file_list_from_dataframe',
    'create_submission_id',
    '_section_label',
    "_normalize_upload",
    "clone_submission",
    "AuthenticationError",
    "LOCKED_SUBMISSION_STATUSES",
    "SubmissionAccessError",
    "SubmissionLockedError",
    "get_or_create_current_user",
    "is_user_admin",
    "require_submission_access",
    "apply_matching_edits",
    "extract_prior_portal_edits",
    "filter_matching_edits",
    "download_vocabulary",
    "get_file_mtime_ns",
    "refresh_vocabularies",
    "resolve_vocabulary_path",
    "slim_cf_standard_names",
    "slim_seavox_collection",
    "ExportResult", 
    "NetcdfMetadataPatcher",
    "build_metadata_diff", 
    "summarize_diff_counts",
    "NetcdfParser",
    "_format_value_for_ui",
    "_sanitize_for_json",
    "clone_netcdf_metadata",
    "load_netcdf_metadata",
    "load_original_netcdf_metadata",
    "save_netcdf_metadata",
    "CF_STANDARD_NAMES_LINK_TEXT",
    "CF_STANDARD_NAMES_LINK_URL",
    "ERROR",
    "GLOBAL",
    "VARIABLE",
    "VARIABLE_STRING_FIELDS",
    "WARNING",
    "Problem",
    "blocks_submission",
    "count_problems",
    "error_count_by_variable",
    "global_extra_problems_by_field",
    "global_problems_by_field",
    "variable_problems_by_name",
    "warning_count_by_variable",
]