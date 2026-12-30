"""
Instance-specifc settings, loaded from a portal's config.yaml file.
"""
import os
from pathlib import Path
import yaml

DEFAULT_LOGO_FILENAME = "logo-PMEL-lockup-light_noaaPMEL_horizontal_rgb_2024.png"

class Config:
    def __init__(self, path):
        self.path = Path(path)
        with self.path.open("r") as f:
            data = yaml.safe_load(f)

        branding = data["branding"]
        self.ORGANIZATION_NAME = branding["organization_name"]
        self.ORGANIZATION_SHORT_NAME = branding["organization_short_name"]
        self.PAGE_TITLE = branding["page_title"]
        self.VERSION = branding["version"]
        self.HEADER_LOGO = branding.get("header_logo") or DEFAULT_LOGO_FILENAME
        self.FOOTER_LOGO = branding.get("footer_logo") or DEFAULT_LOGO_FILENAME
        
        contact = data["contact"]
        links = contact["footer_links"]
        self.CONTACT_EMAIL = contact["email"]
        self.FOOTER_ORG_NAME = links["organization"]["text"]
        self.FOOTER_ORG_URL = links["organization"]["url"]
        self.FOOTER_PARENT_ORG_NAME = links["parent_org"]["text"]
        self.FOOTER_PARENT_ORG_URL = links["parent_org"]["url"]
        self.LEGAL_LINKS = links["legal_links"]

        self.ALLOW_MULTIPLE_DATA_FILES = str(data["allow_multiple_data_files_to_submit"]).strip().lower() in ['true', '1', 'yes']

        # submission archives: sanitize UI list for /archives-config while keeping server configs private
        raw_archives = data.get("submission_archives", []) or []
        self.SUBMISSION_ARCHIVES = [
            {
                "key": item["key"],
                "icon": item.get("icon", ""),
                "label": item.get("label", str(item["key"]).upper()),
                "enabled": bool(item.get("enabled", True)),
            }
            for item in raw_archives
            if isinstance(item, dict) and item.get("key")
        ]
        self.ARCHIVE_CONFIGS = {
            str(item["key"]).strip().lower(): dict(item)
            for item in raw_archives
            if isinstance(item, dict) and item.get("key")
        }
        self.SHOW_VALIDATION_COUNTS = (
            str(data.get("show_validation_counts", False)).strip().lower()
            in ["true", "1", "yes"]
        )

        scan_cfg = data.get("malware_scanning") or {}
        default_backend = (
            "workspace"
            if os.environ.get("DASH_ENTERPRISE_ENV") == "WORKSPACE"
            else "clamav"
        )
        self.SCANNER_BACKEND = (
            os.environ.get("SCANNER_BACKEND")
            or scan_cfg.get("backend")
            or default_backend
        ).strip().lower()
        self.SCANNER_SETTINGS = scan_cfg

        raw_vocabs = data.get("vocabularies") or []
        self.VOCABULARIES = [
            dict(item)
            for item in raw_vocabs
            if isinstance(item, dict) and item.get("url") and item.get("filename")
        ]
        self.VOCABULARY_REFRESH_HOURS = float(
            data.get("vocabulary_refresh_hours", 168)  # default: weekly (7 days)
        )

        # Declarative OAuth/OIDC login providers (secrets & URLs live in env vars)
        raw_auth_providers = data.get("auth_providers") or []
        self.AUTH_PROVIDERS = [
            {
                "id": str(item["id"]).strip(),
                "label": str(item.get("label") or item["id"]).strip(),
                "type": str(item.get("type", "oidc")).strip().lower(),
                "enabled": bool(item.get("enabled", True)),
                "client_id_env": item.get("client_id_env"),
                "client_secret_env": item.get("client_secret_env"),
                "metadata_url_env": item.get("metadata_url_env"),
                "scope": item.get("scope"),
                "acr_values": item.get("acr_values"),
                "authorize_params": dict(item.get("authorize_params") or {}),
            }
            for item in raw_auth_providers
            if isinstance(item, dict) and item.get("id")
        ]

        # NetCDF edited-file download (enabled by default for NetCDF portals)
        # plus optional declarative hook for future additional download items
        self.ENABLE_NETCDF_EXPORT = (
            str(data.get("enable_netcdf_export", True)).strip().lower()
            in ["true", "1", "yes"]
        )
        raw_extra_downloads = data.get("extra_downloads") or []
        self.EXTRA_DOWNLOADS = [
            dict(item)
            for item in raw_extra_downloads
            if isinstance(item, dict) and item.get("key") and item.get("label")
        ]

    def get_archive_config(self, archive_key: str) -> dict:
        return dict(self.ARCHIVE_CONFIGS.get(str(archive_key or "").strip().lower(), {}))

_config = None

def init_config(path):
    """Called once by create_app(), before any layout or callback runs."""
    global _config
    _config = Config(path)
    return _config

def get_config():
    if _config is None:
        raise RuntimeError(
            "Config not initialized. Base must be entered through create_app(), "
            "which calls init_config() first."
        )
    return _config
                