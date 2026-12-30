from pathlib import Path
import json, os
import flask 
from dash import Dash, DiskcacheManager, CeleryManager
from celery import Celery

from portal_core.config_loader import init_config
from portal_core.extensions import init_extensions
from portal_core.callbacks import register_callbacks
from portal_core.layouts import get_layout
from portal_core.constants import connection_string
from portal_core.utils import (
    app_logger as log,
    sha256sum, 
    save_file, 
    archive_file,
    PORTAL_ASSETS_SEGMENT, 
    portal_asset_url
)
from portal_core.tasks import register_portal_core_tasks

# Create an instance of Celery
celery_app = Celery(
    broker=os.environ.get("REDIS_URL", "redis://127.0.0.1:6379"),
    backend=os.environ.get("REDIS_URL", "redis://127.0.0.1:6379"),
)
celery_app.conf.task_default_queue = os.environ.get(
    "CELERY_DEFAULT_QUEUE",
    "workspace" if os.environ.get("DASH_ENTERPRISE_ENV") == "WORKSPACE" else "celery",
)
scan_uploaded_file_task = register_portal_core_tasks(celery_app)

def create_app(portal, config_path):
    config = init_config(config_path) # BEFORE layouts/callbacks run

    # Designed to make dash app not whether it is running on local computer (for development) 
    # or on a professional server (for production)
    if os.environ.get("DASH_ENTERPRISE_ENV") == "WORKSPACE":
        # For testing...
        import diskcache
        cache = diskcache.Cache("./cache")
        background_callback_manager = DiskcacheManager(cache)
    else:
        # For production...
        background_callback_manager = CeleryManager(celery_app)

    # Create Flask server
    server = flask.Flask(__name__)

    server.config['SQLALCHEMY_DATABASE_URI'] = connection_string

    log.info("Engine: %s", portal.describe())

    # Combine portal-specific assets with base's assets
    ROUTES_PREFIX = os.getenv("DASH_ROUTES_PATHNAME_PREFIX", "/")
    extra_css, extra_js = [], []
    portal_assets = portal.asset_path()
    config_assets = config.path.parent / "assets"
    core_assets = Path(__file__).parent / "assets"

    asset_search_dirs = []
    for candidate in (portal_assets, config_assets, core_assets):
        if candidate is not None and candidate.is_dir():
            resolved = candidate.resolve()
            if resolved not in asset_search_dirs:
                asset_search_dirs.append(resolved)

    @server.route(f"{ROUTES_PREFIX}{PORTAL_ASSETS_SEGMENT}/<path:filename>")
    def portal_asset(filename):
        for asset_dir in asset_search_dirs:
            target = (asset_dir / filename).resolve()
            if target.is_relative_to(asset_dir) and target.is_file():
                rel_name = target.relative_to(asset_dir).as_posix()
                return flask.send_from_directory(str(asset_dir), rel_name)
        flask.abort(404)

    if portal_assets is not None:
        for f in sorted(p for p in portal_assets.iterdir() if p.is_file()):
            url = f"{portal_asset_url(f.name)}?m={int(f.stat().st_mtime)}"
            if f.suffix == ".css":
                extra_css.append(url)
            elif f.suffix == ".js":
                extra_js.append(url)

    app = Dash(
        __name__, 
        server=server,
        assets_folder=str(Path(__file__).parent / "assets"),
        background_callback_manager=background_callback_manager,
        suppress_callback_exceptions=True, # Tells Dash that the layout ids will exist when they are needed
        external_stylesheets=extra_css, # injects portal specific css files to be served (since will be outside of base's assets/ dir)
        external_scripts=extra_js, # injects portal specific js files to be served (since will be outside of base's assets/ dir)
    ) # when writing a callback that takes a long time, can just add background=True
    
    # get submission archives (to put in agGrid.js file)
    @server.route(os.getenv("DASH_ROUTES_PATHNAME_PREFIX", "/") + "archives-config")
    def archives_config():
        return flask.Response(
            json.dumps(config.SUBMISSION_ARCHIVES),
            mimetype="application/json"
    )

    _INLINE_SAFE_EXTS = {
        ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp",
        ".txt", ".csv", ".json", ".md", ".log",
    }

    @server.route(f"{ROUTES_PREFIX}supplemental-file/<submission_id>/<filename>")
    def serve_supplemental_file(submission_id, filename):
        from sqlalchemy.orm import Session
        from portal_core.constants import UPLOAD_DIRECTORY, postgres_engine
        from portal_core.utils.auth_utils import (
            AuthenticationError,
            SubmissionAccessError,
            get_or_create_current_user,
            require_submission_access,
        )
        from portal_core.utils.submission_db_utils import get_data_files

        safe_sub_id = os.path.basename(str(submission_id))
        safe_name = os.path.basename(str(filename))
        if not safe_sub_id or not safe_name or safe_name != filename:
            flask.abort(400)

        try:
            with Session(postgres_engine) as session:
                user = get_or_create_current_user(session)
                require_submission_access(session, safe_sub_id, user, require_editable=False)
        except AuthenticationError:
            flask.abort(401)
        except SubmissionAccessError:
            flask.abort(403)
        except LookupError:
            flask.abort(404)

        supp_df = get_data_files(safe_sub_id, "supplemental")
        if supp_df.empty:
            flask.abort(404)

        matched = supp_df[supp_df["filename"] == safe_name]
        if matched.empty:
            flask.abort(404)

        scan_status = str(matched.iloc[-1].get("scan_status") or "clean").strip().lower()
        if scan_status != "clean":
            flask.abort(403)

        if not UPLOAD_DIRECTORY:
            flask.abort(404)

        clean_root = Path(UPLOAD_DIRECTORY).resolve()
        target = (clean_root / safe_sub_id / safe_name).resolve()
        if not target.is_relative_to(clean_root) or not target.is_file():
            flask.abort(404)

        as_attachment = target.suffix.lower() not in _INLINE_SAFE_EXTS
        resp = flask.send_file(
            target,
            as_attachment=as_attachment,
            download_name=safe_name,
        )
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    # Initialize extensions (database, CSRF, roles, etc)
    init_extensions(server, portal)

    # Set the application layout
    app.layout = get_layout(app, portal)

    # register callbacks
    register_callbacks(app, save_file, archive_file, sha256sum, portal)
    portal.register_callbacks(app)

    log.debug('Application started...')

    return app
