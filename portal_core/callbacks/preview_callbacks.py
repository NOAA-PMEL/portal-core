"""
Callbacks for preview functionality.
"""
import os
from dash import Input, Output

from portal_core.constants import (
    HIDDEN_BLOCK,
    UPLOAD_DIRECTORY,
    VISIBLE_BLOCK,
)
from portal_core.utils import (
    app_logger as log,
    make_preview,
)


def register_preview_callbacks(app, portal=None):
    """Register preview-related callbacks."""

    @app.callback(
        [
            Output("preview-card", "style", allow_duplicate=True),
            Output("past-submissions", "style", allow_duplicate=True),
            Output("preview-plots", "children", allow_duplicate=True),
            Output("files", "value", allow_duplicate=True),
            Output("files", "options", allow_duplicate=True),
            Output("file-click-store", "data", allow_duplicate=True),
        ],
        [
            Input("done-preview", "n_clicks"),
        ],
        prevent_initial_call=True,
    )
    def toggle_preivew(click):
        """Hide preview card, reset preview state, and show submissions when done."""
        return [HIDDEN_BLOCK, VISIBLE_BLOCK, [], None, [], None]

    @app.callback(
        [
            Output("preview-plots", "children", allow_duplicate=True),
            Output("preview-loader", "children"),
        ],
        [
            Input("files", "value"),
        ],
        prevent_initial_call=True,
        background=True,
    )
    def preview_plot(filename):
        """Generate preview plots for selected file."""
        log.debug(f"[preview_plot] Entering preview callback with {filename}")
        if filename is not None and len(filename) > 0:
            upload_root = os.path.realpath(UPLOAD_DIRECTORY)
            resolved_path = os.path.realpath(filename)
            if not resolved_path.startswith(upload_root + os.sep):
                log.warning(f"[preview_plot] Blocked path outside UPLOAD_DIRECTORY: {filename}")
                return [[], "done"]

            var_colors = (
                portal.preview_var_colors(resolved_path)
                if portal is not None
                else {}
            )
            cards = make_preview(resolved_path, var_colors=var_colors)
            return [cards, "done"]

        log.debug("[preview_plot] Preview plot had an empty file name.")
        return [[], "done"]