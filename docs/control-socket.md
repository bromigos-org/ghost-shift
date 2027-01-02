# The local control socket

A Unix socket on this machine that answers `PING` with `PONG`, and nothing else yet. It is the
first piece of a local way to talk to the engine; other commands come later, each on its own
ticket. Recovering a socket a crashed run left behind is deliberately not part of it (see below).

## Use it

```sh
python3 scripts/control_socket.py serve      # listens until Ctrl+C or SIGTERM
python3 scripts/control_socket.py ping       # prints PONG, exit 0
```

Both take `--dir DIR` (default: `$XDG_RUNTIME_DIR`) and `--name NAME` (default:
`ghost-shift.sock`). Exit 0 on success, 2 for an unsafe path or a path that already exists,
1 for anything else (for `ping`: no server there, or an answer other than `PONG`).

## What it checks before it starts

The directory must be private to you, or `serve` and `ping` refuse it and make nothing:

- an absolute path to a real directory that exists;
- no symbolic link at that path or at any folder above it;
- owned by the user running the command;
- no permission bits for group or others (mode `0700` or tighter). `$XDG_RUNTIME_DIR`
  (`/run/user/<uid>` on systemd machines) already is.

The socket's name must be a plain file name (letters, digits, `-`, `_`, `.`; no `/`, no leading
`.`, at most 64 characters), and the whole path at most 103 bytes, the longest a Unix socket
address takes on Linux, macOS and the BSDs.

## An existing path is never touched

If anything is already at the socket's path (a file, a symbolic link, a live socket or one a
run left behind), `serve` refuses to start and leaves it exactly as it was: nothing is removed,
renamed, opened or followed. To start again after a crash, look at what is there and remove it
yourself. `bind()` itself never replaces a path either, so a file that appears between the
check and the bind is refused the same way.

The socket is made with mode `0600`. On a clean stop `serve` removes the socket only if the
path still names the socket it made (same device and inode); anything put there meanwhile
stays.

## The protocol

One line each way over a stream socket: `PING\n` is answered `PONG\n`; any other line is
answered `ERR unknown command\n`. One request per connection.

## Where it lives

`scripts/agentlib/controlsocket.py` (`runtime_dir`, `socket_path`, `ControlSocket`, `ping`),
`scripts/control_socket.py` (the command line), `tests/test_control_socket.py` (run by CI with
the rest of `tests/`: `bash tests/run_suite.sh tests`).
