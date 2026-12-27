"""stdio <-> unix socket pipe. Claude Code launches this as its MCP server."""
import os
import socket
import sys
import threading

s = socket.socket(socket.AF_UNIX)
s.connect(sys.argv[1])


def to_stdout():
    while data := s.recv(65536):
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    os._exit(0)


threading.Thread(target=to_stdout, daemon=True).start()
while data := os.read(0, 65536):
    s.sendall(data)
