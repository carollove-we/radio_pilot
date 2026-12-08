import argparse
import socket

import uvicorn

from .app import create_app


def main():
    parser = argparse.ArgumentParser(description="Local GNU Radio Agent WebUI")
    listener = parser.add_mutually_exclusive_group()
    listener.add_argument("--port", type=int, default=8010)
    listener.add_argument("--fd", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.fd is None:
        uvicorn.run(create_app(), host="127.0.0.1", port=args.port)
    else:
        with socket.socket(fileno=args.fd) as bound:
            bound.set_inheritable(False)
            server = uvicorn.Server(uvicorn.Config(create_app(), timeout_graceful_shutdown=1))
            server.run(sockets=[bound])


if __name__ == "__main__":
    main()
