from dash import Input, Output, ALL, ctx
from dash.exceptions import PreventUpdate
    
def register_metadata_modal_callbacks(app):

    # callback to toggle metadata modal (clientside so it opens in the same frame loading overlay hides)
    app.clientside_callback(
        """
        function(openClicks, closeClicks, cancelClicks, metadataReady) {
            const noUpd = window.dash_clientside.no_update;
            const ctx = window.dash_clientside.callback_context;
            if (!ctx || !ctx.triggered || !ctx.triggered.length) {
                return [noUpd, noUpd];
            }
            const trig = ctx.triggered[0].prop_id.split('.')[0];
            if (trig === 'metadata-ready-store' && (metadataReady === null || metadataReady === undefined)) {
                return [noUpd, noUpd];
            }
            if (trig === 'btn-open-metadata-modal' || trig === 'metadata-ready-store') {
                return [{
                    display: 'flex',
                    position: 'fixed',
                    top: 0, left: 0, right: 0, bottom: 0,
                    backgroundColor: 'rgba(0, 0, 0, 0.65)',
                    zIndex: 1000,
                    justifyContent: 'center',
                    alignItems: 'center',
                }, []];
            }
            return [{display: 'none'}, []];
        }
        """,
        Output('metadata-modal-overlay', 'style'),
        Output('metadata-save-status', 'children', allow_duplicate=True),
        Input('btn-open-metadata-modal', 'n_clicks'),
        Input('btn-close-metadata-modal', 'n_clicks'),
        Input('btn-cancel-metadata-modal', 'n_clicks'),
        Input('metadata-ready-store', 'data'),
        prevent_initial_call=True,
    )

   
    # Switch tabs on metadata modal
    @app.callback(
        Output({'type': 'tab-panel', 'index': ALL}, 'style'),
        Output({'type': 'sidebar-tab', 'index': ALL}, 'style'),
        Input({'type': 'sidebar-tab', 'index': ALL}, 'n_clicks'),
        prevent_initial_call=True
    )
    def switch_metadata_tab(n_clicks):
        if not ctx.triggered_id:
            raise PreventUpdate

        active_id = ctx.triggered_id['index']

        panel_ids = [m['id']['index'] for m in ctx.outputs_list[0]]
        sidebar_ids = [m['id']['index'] for m in ctx.outputs_list[1]]

        panel_styles = [
            {'display': 'block' if tid == active_id else 'none'}
            for tid in panel_ids
        ]

        sidebar_styles = [
            {
                'padding': '10px 16px',
                'fontSize': '13px',
                'cursor': 'pointer',
                'display': 'flex',
                'alignItems': 'center',
                'gap': '10px',
                'userSelect': 'none',
                'color': '#e0e0e0' if tid == active_id else '#666',
                'borderLeft': '2px solid #4f8ef7' if tid == active_id else '2px solid transparent',
                'background': 'rgba(79,142,247,0.07)' if tid == active_id else 'transparent',
            }
            for tid in sidebar_ids
        ]

        return panel_styles, sidebar_styles

    # Show loading overlay immediately on Edit -> Metadata click (zero server round-trip)
    app.clientside_callback(
        """
        function(editRow, closeClicks, metadataReady) {
            const hidden = {display: 'none'};
            const ctx = window.dash_clientside.callback_context;
            if (!ctx || !ctx.triggered || !ctx.triggered.length) {
                return window.dash_clientside.no_update;
            }
            const triggeredProps = ctx.triggered.map(function(t) { return t.prop_id; });
            if (triggeredProps.indexOf('btn-close-metadata-loading.n_clicks') !== -1) {
                return hidden;
            }
            if (
                triggeredProps.indexOf('metadata-ready-store.data') !== -1
                && metadataReady !== null
                && metadataReady !== undefined
            ) {
                return hidden;
            }
            if (triggeredProps.indexOf('edit-click-store.data') !== -1) {
                if (editRow && editRow.db_id && editRow.target === 'metadata') {
                    return {
                        display: 'flex',
                        position: 'fixed',
                        top: 0, left: 0, right: 0, bottom: 0,
                        backgroundColor: 'rgba(0, 0, 0, 0.65)',
                        zIndex: 1001,
                        justifyContent: 'center',
                        alignItems: 'center',
                    };
                }
                return hidden;
            }
            return window.dash_clientside.no_update;
        }
        """,
        Output('metadata-loading-overlay', 'style'),
        Input('edit-click-store', 'data'),
        Input('btn-close-metadata-loading', 'n_clicks'),
        Input('metadata-ready-store', 'data'),
        prevent_initial_call=True,
    )