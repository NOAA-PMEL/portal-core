"""Domain-agnostic metadata edit carry-over helpers for replacement file uploads."""
import copy
from typing import Iterable

DEFAULT_STRUCTURAL_VAR_FIELDS = frozenset({"name", "dimensions", "data_type", "_FillValue", "var_type"})


def extract_prior_portal_edits(
    prior_current: dict | None,
    prior_og: dict | None,
    structural_var_fields: Iterable[str] = DEFAULT_STRUCTURAL_VAR_FIELDS,
) -> dict:
    """Return explicit portal edits and removals (current vs prior_og) for global and variable attributes."""
    if not prior_current or not prior_og:
        return {
            "global": {},
            "extra_global": {},
            "removed_extra_global": [],
            "variables": {},
            "deleted_variables": [],
        }

    structural = set(structural_var_fields)
    global_edits = {}
    og_glob = prior_og.get("global_attributes", {})
    for k, val in prior_current.get("global_attributes", {}).items():
        if k == "extra_global_attrs":
            continue
        if val not in (None, "") and val != og_glob.get(k):
            global_edits[k] = val

    extra_global_edits = {}
    og_extra_glob = og_glob.get("extra_global_attrs") or {}
    cur_extra_glob = prior_current.get("global_attributes", {}).get("extra_global_attrs") or {}
    for k, val in cur_extra_glob.items():
        if val not in (None, "") and val != og_extra_glob.get(k):
            extra_global_edits[k] = val
    removed_extra_global = [k for k in og_extra_glob if k not in cur_extra_glob]

    og_vars = {v["name"]: v for v in prior_og.get("variables", []) if v.get("name")}
    cur_vars = {v["name"]: v for v in prior_current.get("variables", []) if v.get("name")}
    deleted_variables = [vname for vname in og_vars if vname not in cur_vars]

    var_edits = {}
    for vname, var in cur_vars.items():
        og_var = og_vars.get(vname, {})
        field_deltas = {}
        for k, val in var.items():
            if k in structural or k == "extra_attrs":
                continue
            if val not in (None, "") and val != og_var.get(k):
                field_deltas[k] = val

        extra_deltas = {}
        og_extra = og_var.get("extra_attrs") or {}
        cur_extra = var.get("extra_attrs") or {}
        for k, val in cur_extra.items():
            if val not in (None, "") and val != og_extra.get(k):
                extra_deltas[k] = val
        removed_extra = [k for k in og_extra if k not in cur_extra]

        if field_deltas or extra_deltas or removed_extra:
            var_edits[vname] = {
                "fields": field_deltas,
                "extra_attrs": extra_deltas,
                "removed_extra_attrs": removed_extra,
            }

    return {
        "global": global_edits,
        "extra_global": extra_global_edits,
        "removed_extra_global": removed_extra_global,
        "variables": var_edits,
        "deleted_variables": deleted_variables,
    }


def filter_matching_edits(prior_edits: dict, new_metadata: dict) -> dict:
    """Filter prior portal edits and deletions to items applicable to the newly uploaded file."""
    new_glob = new_metadata.get("global_attributes", {})
    new_extra_glob = new_glob.get("extra_global_attrs") or {}

    matched_global = {
        k: v for k, v in prior_edits.get("global", {}).items()
        if v != new_glob.get(k)
    }
    matched_extra_global = {
        k: v for k, v in prior_edits.get("extra_global", {}).items()
        if v != new_extra_glob.get(k)
    }
    matched_removed_extra_global = [
        k for k in prior_edits.get("removed_extra_global", [])
        if k in new_extra_glob
    ]

    new_vars = {v["name"]: v for v in new_metadata.get("variables", []) if v.get("name")}
    matched_deleted_variables = [
        vname for vname in prior_edits.get("deleted_variables", [])
        if vname in new_vars
    ]

    matched_vars = {}
    for vname, edits in prior_edits.get("variables", {}).items():
        if vname not in new_vars or vname in matched_deleted_variables:
            continue
        target_var = new_vars[vname]
        target_extra = target_var.get("extra_attrs") or {}
        fields = {
            k: v for k, v in edits.get("fields", {}).items()
            if v != target_var.get(k)
        }
        extra = {
            k: v for k, v in edits.get("extra_attrs", {}).items()
            if v != target_extra.get(k)
        }
        removed_extra = [
            k for k in edits.get("removed_extra_attrs", [])
            if k in target_extra
        ]
        if fields or extra or removed_extra:
            matched_vars[vname] = {
                "fields": fields,
                "extra_attrs": extra,
                "removed_extra_attrs": removed_extra,
            }

    total_count = (
        len(matched_global)
        + len(matched_extra_global)
        + len(matched_removed_extra_global)
        + len(matched_deleted_variables)
        + sum(
            len(v["fields"]) + len(v["extra_attrs"]) + len(v["removed_extra_attrs"])
            for v in matched_vars.values()
        )
    )
    return {
        "global": matched_global,
        "extra_global": matched_extra_global,
        "removed_extra_global": matched_removed_extra_global,
        "variables": matched_vars,
        "deleted_variables": matched_deleted_variables,
        "total_count": total_count,
    }


def apply_matching_edits(base_metadata: dict, matched_edits: dict) -> dict:
    """Return a copy of base_metadata with matched_edits and deletions applied."""
    merged = copy.deepcopy(base_metadata)
    glob = merged.setdefault("global_attributes", {})
    glob.update(matched_edits.get("global", {}))
    if matched_edits.get("extra_global"):
        glob.setdefault("extra_global_attrs", {}).update(matched_edits["extra_global"])
    for k in matched_edits.get("removed_extra_global", []):
        (glob.get("extra_global_attrs") or {}).pop(k, None)

    deleted_vars = set(matched_edits.get("deleted_variables", []))
    if deleted_vars:
        merged["variables"] = [
            v for v in merged.get("variables", [])
            if v.get("name") not in deleted_vars
        ]

    vars_by_name = {v["name"]: v for v in merged.get("variables", []) if v.get("name")}
    for vname, edits in matched_edits.get("variables", {}).items():
        target = vars_by_name.get(vname)
        if not target:
            continue
        target.update(edits.get("fields", {}))
        if edits.get("extra_attrs"):
            target.setdefault("extra_attrs", {}).update(edits["extra_attrs"])
        for k in edits.get("removed_extra_attrs", []):
            (target.get("extra_attrs") or {}).pop(k, None)

    return merged