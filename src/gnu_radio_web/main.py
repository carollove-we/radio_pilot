import argparse

import uvicorn

from .app import create_app


def main():
    parser = argparse.ArgumentParser(description="Local GNU Radio Agent WebUI")
    parser.add_argument("--port", type=int, default=8010)
    args = parser.parse_args()
    uvicorn.run(create_app(), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
