#!/bin/zsh
cd "$(dirname "$0")"
source .venv/bin/activate
uvicorn web_app:app --host 127.0.0.1 --port 8000 &
web_server_pid=$!
sleep 1
open "http://127.0.0.1:8000"
wait "$web_server_pid"
