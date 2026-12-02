#!/bin/bash
# Double click this file (or run it in Terminal) to push the website live.
# If git or GitHub asks for a login, you type it in. Nothing is saved by this script.
cd "$HOME/FLIP-OPS" || { echo "Can't find ~/FLIP-OPS"; read -p "Press Enter to close"; exit 1; }

echo "Pushing Dahlgren's Real Estate website..."
git add -A
git commit -m "Public website: luxury redesign" || echo "(nothing new to commit)"
git push || { echo; echo "Push failed. Check the GitHub sign in and try again."; read -p "Press Enter to close"; exit 1; }

echo
echo "Done. Railway will redeploy on its own in a couple minutes."
echo "Last step (once): in Railway > Variables, add"
echo "  PUBLIC_HOSTS = dahlgrensrealestate.com,www.dahlgrensrealestate.com"
read -p "Press Enter to close"
