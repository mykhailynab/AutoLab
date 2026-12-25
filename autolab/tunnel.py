"""Open a port of a running podman or docker container on this machine, without restarting the container or publishing a port.

    python3 autolab/tunnel.py CONTAINER [--port 8765]        # run on the host; then open http://localhost:8765

Only needed when the container does not publish the port itself. Every connection runs ``podman exec -i CONTAINER python3 ...`` once and passes the bytes through it. Answers on this machine only."""
import argparse
import os
import socket
import subprocess
import sys
import threading

INSIDE = """
import os, socket, sys, threading
s = socket.create_connection(("127.0.0.1", int(sys.argv[1])))
def up():
    while (b := os.read(0, 65536)):
        s.sendall(b)
    s.shutdown(socket.SHUT_WR)
threading.Thread(target=up, daemon=True).start()
while (b := s.recv(65536)):
    while b:
        b = b[os.write(1, b):]
os._exit(0)
"""


def serve(conn, cmd):
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)

    def up():
        try:
            while (b := conn.recv(65536)):
                p.stdin.write(b)
        except OSError:
            pass
        try:
            p.stdin.close()
        except OSError:
            pass
    threading.Thread(target=up, daemon=True).start()
    try:
        while (b := os.read(p.stdout.fileno(), 65536)):
            conn.sendall(b)
    except OSError:
        pass
    p.kill()
    p.wait()
    try:
        conn.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    conn.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("container", help="name or id, see `podman ps` or `docker ps`")
    ap.add_argument("--engine", default="podman", choices=["podman", "docker"])
    ap.add_argument("--port", type=int, default=8765, help="port on this machine")
    ap.add_argument("--site-port", type=int, default=8765, help="the website's port inside the container")
    ap.add_argument("--no-container", action="store_true", help="connect on this machine instead (to test the tunnel)")
    a = ap.parse_args()
    port, run = a.port, [] if a.no_container else [a.engine, "exec", "-i", a.container]
    check = subprocess.run(run + ["python3", "-c", f"import socket; socket.create_connection(('127.0.0.1', {a.site_port}), 5)"], capture_output=True, text=True)
    if check.returncode:
        sys.exit(f"The website was not reached on port {a.site_port} of {a.container}:\n{check.stderr.strip()[-600:]}")
    with socket.create_server(("127.0.0.1", port)) as srv:
        print(f"http://localhost:{port}   (Ctrl+C ends the tunnel, not the website)", flush=True)
        try:
            while True:
                c, _ = srv.accept()
                threading.Thread(target=serve, args=(c, run + ["python3", "-c", INSIDE, str(a.site_port)]), daemon=True).start()
        except KeyboardInterrupt:
            pass
