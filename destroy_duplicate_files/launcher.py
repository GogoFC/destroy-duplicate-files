"""Select the desktop or browser interface without importing Qt on a server."""

import sys


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if arguments[:1] == ["--web"]:
        from .web import main as web_main

        return web_main(arguments[1:])

    from .desktop import main as desktop_main

    return desktop_main(arguments)
