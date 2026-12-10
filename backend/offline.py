"""Network guard for replay evaluation and Python tests, including local inference."""

import socket
from contextlib import contextmanager
from unittest.mock import patch


def deny_network(*args, **kwargs):
    """Fail before DNS or a connection can reach a model or another service."""
    raise RuntimeError("OFFLINE_NETWORK_BLOCKED")


@contextmanager
def block_network():
    """Keep in-memory HTTP mocks available while blocking real network sockets."""
    with (
        patch.object(socket, "getaddrinfo", deny_network),
        patch.object(socket.socket, "connect", deny_network),
        patch.object(socket.socket, "connect_ex", deny_network),
    ):
        yield
