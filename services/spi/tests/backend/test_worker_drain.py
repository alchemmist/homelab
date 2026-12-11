"""Exercise the worker shutdown contract with an accepted local request."""

import multiprocessing
import os
import signal
import socket
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import MagicMock, Mock

from service import Worker
from telegram_delivery import Delivery


def _serve(pipe) -> None:
    """Run the actual worker loop with a request held open by the client."""

    class Handler(BaseHTTPRequestHandler):
        def handle(self) -> None:
            self.connection.sendall(b"accepted")
            if self.rfile.read(1) == b"x":
                self.connection.sendall(b"finished")

    server = Worker.__new__(Worker)
    ThreadingHTTPServer.__init__(server, ("127.0.0.1", 0), Handler)
    dispatcher = Mock(stopped=threading.Event())
    dispatcher.signal.side_effect = lambda: pipe.send(dispatcher.stopped.is_set())
    pipe.send(server.server_port)
    delivery = Delivery(MagicMock(), "synthetic", enabled=True)
    settled = threading.Event()
    delivery._run = lambda: (delivery.stopped.wait(), settled.wait(), pipe.send("settled"))
    delivery._discover_run = lambda: (delivery.stopped.wait(), pipe.recv(), settled.set())
    delivery.start()
    server.run_until_terminated(dispatcher, delivery)


class WorkerDrainTests(unittest.TestCase):
    """A terminating worker must finish an already accepted request."""

    def test_sigterm_drains_active_request(self) -> None:
        ctx = multiprocessing.get_context("spawn")
        parent, child = ctx.Pipe()
        worker = ctx.Process(target=_serve, args=(child,))
        worker.start()
        child.close()
        try:
            assert parent.poll(10)
            with socket.create_connection(
                ("127.0.0.1", parent.recv()), timeout=5
            ) as client:
                with client.makefile("rb") as response:
                    assert response.read(8) == b"accepted"
                    os.kill(worker.pid, signal.SIGTERM)
                    assert parent.poll(5) and parent.recv() is True
                    worker.join(1)
                    assert worker.is_alive()
                    client.sendall(b"x")
                    assert response.read(8) == b"finished"
            assert worker.is_alive()
            parent.send("finish delivery")
            assert parent.poll(5) and parent.recv() == "settled"
            worker.join(5)
            assert worker.exitcode == 0
        finally:
            parent.close()
            if worker.is_alive():
                worker.kill()
            worker.join()
