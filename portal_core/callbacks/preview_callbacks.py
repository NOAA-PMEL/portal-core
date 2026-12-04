"""
Callbacks for preview functionality.
"""
from dash import Input, Output
import dash_design_kit as ddk

from portal_core.constants import (
    VISIBLE_BLOCK,
    HIDDEN_BLOCK
)
from portal_core.utils import (
    app_logger as log,
    make_preview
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
        prevent_initial_call=True
    )
    def toggle_preivew(click):
        """Hide preview card, reset preview state, and show submissions when done."""
        return [HIDDEN_BLOCK, VISIBLE_BLOCK, [], None, [], None]

    @app.callback(
        [
            Output("preview-plots", "children", allow_duplicate=True),
            Output("preview-loader", "children")
        ],
        [
            Input("files", "value")
        ],
        prevent_initial_call=True,
        background=True,
    )
    def preview_plot(filename):
        """Generate preview plots for selected file"""
        log.debug(f'[preview_plot] Entering preview call back with {filename}')
        if filename is not None and len(filename) > 0:
            log.debug(f'Calling preview with {filename}')
            var_colors = portal.preview_var_colors(filename) if portal is not None else {}
            cards = make_preview(filename, var_colors=var_colors)
            return [cards, "done"]
        else:
            log.debug('[preview_plot] Preview plot had an empty file name.')
            return [[], "done"]