#!/bin/bash

# Rebuild and recreate both containers every time, not only when the image changed: the server and the folder
# agent read config/folder-agent.toml only when they start, so a config-only change needs a fresh start too.
# up (unlike restart) starts the agent only once the server is healthy. Each update costs one rescan.
sudo docker compose up -d --build --force-recreate
sudo docker image prune -f
