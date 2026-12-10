#!/data/data/com.termux/files/usr/bin/bash

cd "$HOME/kevin_pr_social"

export PYTHONPATH="$HOME/kevin_pr_social/backend"

python "$HOME/kevin_pr_social/backend/server.py"
