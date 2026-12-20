#!/usr/bin/env python3
"""Network helpers for the offline local Xray matrix playbook."""

import argparse
import contextlib
import errno
import json
import socket
import sys


def allocate_ports(tcp_names: list[str], udp_names: list[str]) -> int:
    """Allocate distinct ephemeral loopback TCP and UDP ports and print them as JSON."""
    sockets: list[socket.socket] = []
    ports: dict[str, int] = {}
    try:
        for name in tcp_names:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.bind(("127.0.0.1", 0))
            sock.listen(1)
            ports[name] = sock.getsockname()[1]
            sockets.append(sock)
        for name in udp_names:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.bind(("127.0.0.1", 0))
            ports[name] = sock.getsockname()[1]
            sockets.append(sock)
        print(json.dumps(ports, sort_keys=True))
    finally:
        for sock in sockets:
            with contextlib.suppress(Exception):
                sock.close()
    return 0


def assert_udp_bound(port: int) -> int:
    """Exit 0 if UDP 127.0.0.1:<port> is already bound, else exit 1."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(("127.0.0.1", port))
    except OSError as exc:
        return 0 if exc.errno == errno.EADDRINUSE else 1
    finally:
        sock.close()
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    alloc = subparsers.add_parser("allocate-ports", help="Allocate ephemeral loopback ports")
    alloc.add_argument("--tcp", nargs="*", default=[], help="Named TCP ports to allocate")
    alloc.add_argument("--udp", nargs="*", default=[], help="Named UDP ports to allocate")

    udp_check = subparsers.add_parser("assert-udp-bound", help="Verify a loopback UDP port is bound")
    udp_check.add_argument("port", type=int, help="Loopback UDP port number")

    args = parser.parse_args(argv)
    if args.command == "allocate-ports":
        return allocate_ports(args.tcp, args.udp)
    if args.command == "assert-udp-bound":
        return assert_udp_bound(args.port)
    return 2


if __name__ == "__main__":
    sys.exit(main())
