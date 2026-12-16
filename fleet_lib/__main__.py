import os

if os.environ.pop("FLEET_SET_UV_ENV", None):  # set by ./fleet for the plugin's copy; not for commands fleet runs
    os.environ.pop("UV_PROJECT_ENVIRONMENT", None)

from .cli import main  # noqa: E402

raise SystemExit(main())
