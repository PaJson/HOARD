#!/bin/bash
# Check the library folders against HOARD's folder rules and save the report (default: folder_report.txt).
# Reads folder names only, never changes a file. Run it from this folder: ./check-folders.sh [report-file]
# ./check-folders.sh --rules prints instead what each @ name and release word means (defaults plus the config).

# Use plain docker if this user may, else sudo.
docker=(docker)
docker info >/dev/null 2>&1 || docker=(sudo docker)

# The check runs from the same image as the folder agent; the build is quick when nothing changed.
"${docker[@]}" compose build -q folder-agent

if [ "$1" = "--rules" ]; then
    exec "${docker[@]}" compose run --rm --no-deps -T folder-agent         python -m agents.folder_agent --config /config/folder-agent.toml --show-rules
fi

report="${1:-folder_report.txt}"

"${docker[@]}" compose run --rm --no-deps -T folder-agent \
    python -m agents.folder_agent --config /config/folder-agent.toml --check > "$report"
status=$?

# The headline numbers on screen, the details in the file.
grep -E '^== |^[0-9]+ problems' "$report"
echo "Full report: $report"
exit $status
