#!/bin/bash

# Rebuild and recreate both containers every time, not only when the image changed, so a changed .env applies too.
# up (unlike restart) starts the agent only once the server is healthy. Each update costs one rescan.
sudo docker compose up -d --build --force-recreate
sudo docker image prune -f
