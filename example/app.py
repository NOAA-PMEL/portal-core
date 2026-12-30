from pathlib import Path
from portal_core.app_factory import create_app
from portal_core.engine import NetcdfPortalEngine

app = create_app(NetcdfPortalEngine(), Path(__file__).parent / "config.yaml")
server = app.server

if __name__ == "__main__":
    app.run(
        debug=True,
    )