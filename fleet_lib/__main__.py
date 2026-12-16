import os

if os.environ.pop("FLEET_SET_UV_ENV", None):  # set by ./fleet for the plugin's copy; not for commands fleet runs
    os.environ.pop("UV_PROJECT_ENVIRONMENT", None)

import sys  # noqa: E402

if sys.argv[1:2] == ["status"]:  # fast path: the SessionStart hook runs this; skip importing the whole CLI
    from .status import main as status_main
    raise SystemExit(status_main(sys.argv[2:]))

from .cli import main  # noqa: E402

raise SystemExit(main())
