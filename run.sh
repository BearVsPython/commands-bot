#!/bin/sh
cd "$(dirname "$0")"

if [ ! -d "venv" ]; then
    python -m venv venv
    python -m pip install twitchio python-dotenv websockets
fi

exec ./venv/bin/python main.py