"""Domain-agnostic metadata edit carry-over helpers for replacement file uploads."""
import copy
from typing import Iterable

DEFAULT_STRUCTURAL_VAR_FIELDS = frozenset({"name", "dimensions", "data_type", "_FillValue", "var_type"})


def extract_prior_portal_edits(
    prior_current: dict | None,
    prior_og: dict | None,
    structural_var_fields: Iterable[str] = DEFAULT_STRUCTURAL_VAR_FIELDS,
) -> dict:
    """Return explicit portal edits (current != prior_og) for global and variable attributes."""
    if not prior_current or not prior_og:
        return {"global": {}, "extra_global": {}, "variables": {}}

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
    for k, val in (prior_current.get("global_attributes", {}).get("extra_global_attrs") or {}).items():
        if val not in (None, "") and val != og_extra_glob.get(k):
            extra_global_edits[k] = val

    og_vars = {v["name"]: v for v in prior_og.get("variables", []) if v.get("name")}
    var_edits = {}
    for var in prior_current.get("variables", []):
        vname = var.get("name")
        if not vname:
            continue
        og_var = og_vars.get(vname, {})
        field_deltas = {}
        for k, val in var.items():
            if k in structural or k == "extra_attrs":
                continue
            if val not in (None, "") and val != og_var.get(k):
                field_deltas[k] = val

        extra_deltas = {}
        og_extra = og_var.get("extra_attrs") or {}
        for k, val in (var.get("extra_attrs") or {}).items():
            if val not in (None, "") and val != og_extra.get(k):
                extra_deltas[k] = val

        if field_deltas or extra_deltas:
            var_edits[vname] = {"fields": field_deltas, "extra_attrs": extra_deltas}

    return {
        "global": global_edits,
        "extra_global": extra_global_edits,
        "variables": var_edits,
    }


def filter_matching_edits(prior_edits: dict, new_metadata: dict) -> dict:
    """Filter prior portal edits to fields/variables present in the newly uploaded file."""
    new_glob = new_metadata.get("global_attributes", {})
    matched_global = {
        k: v for k, v in prior_edits.get("global", {}).items()
        if k in new_glob and v != new_glob.get(k)
    }
    matched_extra_global = {
        k: v for k, v in prior_edits.get("extra_global", {}).items()
        if v != (new_glob.get("extra_global_attrs") or {}).get(k)
    }

    new_vars = {v["name"]: v for v in new_metadata.get("variables", []) if v.get("name")}
    matched_vars = {}
    for vname, edits in prior_edits.get("variables", {}).items():
        if vname not in new_vars:
            continue
        target_var = new_vars[vname]
        fields = {
            k: v for k, v in edits.get("fields", {}).items()
            if k in target_var and v != target_var.get(k)
        }
        extra = {
            k: v for k, v in edits.get("extra_attrs", {}).items()
            if v != (target_var.get("extra_attrs") or {}).get(k)
        }
        if fields or extra:
            matched_vars[vname] = {"fields": fields, "extra_attrs": extra}

    total_count = (
        len(matched_global)
        + len(matched_extra_global)
        + sum(len(v["fields"]) + len(v["extra_attrs"]) for v in matched_vars.values())
    )
    return {
        "global": matched_global,
        "extra_global": matched_extra_global,
        "variables": matched_vars,
        "total_count": total_count,
    }


def apply_matching_edits(base_metadata: dict, matched_edits: dict) -> dict:
    """Return a copy of base_metadata with matched_edits applied."""
    merged = copy.deepcopy(base_metadata)
    glob = merged.setdefault("global_attributes", {})
    glob.update(matched_edits.get("global", {}))
    if matched_edits.get("extra_global"):
        glob.setdefault("extra_global_attrs", {}).update(matched_edits["extra_global"])

    vars_by_name = {v["name"]: v for v in merged.get("variables", []) if v.get("name")}
    for vname, edits in matched_edits.get("variables", {}).items():
        target = vars_by_name.get(vname)
        if not target:
            continue
        target.update(edits.get("fields", {}))
        if edits.get("extra_attrs"):
            target.setdefault("extra_attrs", {}).update(edits["extra_attrs"])

    return merged