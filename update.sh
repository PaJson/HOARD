#!/bin/bash

# Usage: ./update.sh [-f]
# Without -f, compose recreates only the containers whose image or config changed.
# With -f, both containers are recreated every time, so a changed .env applies too. Each forced update costs one rescan.
# up (unlike restart) starts the agent only once the server is healthy.
if [ "$1" == "-f" ]; then
    sudo docker compose up -d --build --force-recreate
else
    sudo docker compose up -d --build
fi
sudo docker image prune -f
