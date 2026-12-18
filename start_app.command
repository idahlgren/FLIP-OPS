#!/bin/bash
# Double click this file to start the app. Leave the window open while you use it.
# After this, edits Claude makes show up on their own. No restarting needed.
cd "$HOME/FLIP-OPS" || { echo "Can't find ~/FLIP-OPS"; read -p "Press Enter to close"; exit 1; }
# stop an older copy of the app if one is still running on port 5001
OLD=$(lsof -ti tcp:5001 2>/dev/null)
[ -n "$OLD" ] && kill $OLD 2>/dev/null && sleep 1
source .venv/bin/activate
echo "Starting Dahlgren's Real Estate app at http://127.0.0.1:5001"
LOCAL_RELOAD=1 PORT=5001 python3.11 app.py
read -p "App stopped. Press Enter to close"
