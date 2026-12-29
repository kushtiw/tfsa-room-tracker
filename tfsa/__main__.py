"""Starts the app for this computer only: python -m tfsa"""

import argparse

import uvicorn

from .api.app import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the TFSA tracker on this computer.")
    parser.add_argument("--port", type=int, default=8000)
    port = parser.parse_args().port
    print(f"Open http://127.0.0.1:{port} in your browser. Press Ctrl+C to stop.")
    uvicorn.run(create_app(), host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
