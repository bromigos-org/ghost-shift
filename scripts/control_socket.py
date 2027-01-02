#!/usr/bin/env python3
"""The local control socket from the command line (docs/control-socket.md).

    python3 scripts/control_socket.py serve [--dir DIR] [--name NAME]
    python3 scripts/control_socket.py ping  [--dir DIR] [--name NAME]

`serve` answers PING on `<dir>/<name>` until interrupted (DIR defaults to
$XDG_RUNTIME_DIR, NAME to ghost-shift.sock). It refuses a directory that is
not private to you, and refuses to start if anything is already at the
socket's path, leaving it untouched. When it stops, its socket file stays
(nothing is ever removed by name); remove it yourself before the next
`serve`. `ping` prints the answer (PONG).
Exit 0 on success, 2 for an unsafe path or an existing one, 1 otherwise.
"""

from __future__ import annotations

import argparse
import os
import signal
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agentlib import controlsocket  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="The local control socket (PING only).")
    parser.add_argument("command", choices=("serve", "ping"))
    parser.add_argument("--dir", default="", help="private runtime directory (default: $XDG_RUNTIME_DIR)")
    parser.add_argument("--name", default=controlsocket.DEFAULT_NAME, help="the socket's file name")
    args = parser.parse_args(argv)
    try:
        path = controlsocket.socket_path(controlsocket.runtime_dir(args.dir or None), args.name)
        if args.command == "ping":
            answer = controlsocket.ping(path)
            print(answer)
            return 0 if answer == "PONG" else 1
        server = controlsocket.ControlSocket(path).start()
    except (controlsocket.UnsafePath, controlsocket.SocketExists) as error:
        print(f"control socket: {error}", file=sys.stderr)
        return 2
    except OSError as error:
        print(f"control socket: {error}", file=sys.stderr)
        return 1
    signal.signal(signal.SIGTERM, lambda *_: server.stop())
    print(f"control socket: listening on {path}", file=sys.stderr, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
