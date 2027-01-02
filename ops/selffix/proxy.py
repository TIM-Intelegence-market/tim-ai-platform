"""The only way out for one role: tunnels to port 443 of exactly the hosts named on the command line. Runs as `nobody`.

Ends by itself when its standard input closes, so it never outlives launch.py.
"""
from __future__ import annotations

import ipaddress
import os
import re
import select
import socket
import socketserver
import sys
import threading

IDLE = 900
REQUEST = re.compile(rb"CONNECT ([a-z0-9.-]{1,200}):443 HTTP/1\.[01]\r\n", re.I)


def dial(host: str) -> socket.socket:
    """Connect only to public addresses, so that no name can lead back into this Mac or the home network."""
    for family, kind, protocol, _, address in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM):
        if not ipaddress.ip_address(address[0]).is_global:
            continue
        peer = socket.socket(family, kind, protocol)
        peer.settimeout(20)
        try:
            peer.connect(address)
            return peer
        except OSError:
            peer.close()
    raise OSError("no connection")


class Tunnel(socketserver.BaseRequestHandler):
    hosts: frozenset[str] = frozenset()

    def handle(self) -> None:
        client = self.request
        client.settimeout(20)
        head = b""
        try:
            while b"\r\n\r\n" not in head:
                part = client.recv(4096)
                head += part
                if not part or len(head) > 16_384:
                    return
            request, _, rest = head.partition(b"\r\n\r\n")
            asked = REQUEST.match(request + b"\r\n")
            host = asked[1].decode().lower() if asked else ""
            if host not in self.hosts:
                client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return
            try:
                peer = dial(host)
            except OSError:
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                return
            with peer:
                client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                peer.sendall(rest)
                while True:
                    ready = select.select([client, peer], [], [], IDLE)[0]
                    if not ready:
                        return
                    for source in ready:
                        data = source.recv(65536)
                        if not data:
                            return
                        (peer if source is client else client).sendall(data)
        except OSError:
            return


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64


def end_with_the_starter() -> None:
    os.read(0, 1)
    os._exit(0)


def main(argv: list[str]) -> int:
    Tunnel.hosts = frozenset(argv[1:])
    with Server(("127.0.0.1", int(argv[0])), Tunnel) as server:
        threading.Thread(target=end_with_the_starter, daemon=True).start()
        print("ready", flush=True)
        server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
