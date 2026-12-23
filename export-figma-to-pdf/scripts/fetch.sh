#!/bin/sh
# Download Figma page exports in parallel.
# usage: fetch.sh DIR < list
# Each line of the list: "NNN NODE_ID URL", where NNN is the page number in
# plan.json order and NODE_ID is export.nodeId from the download_assets answer.
# Saves DIR/NNN.pdf, records "NNN NODE_ID" in DIR/index.txt (verify.py checks
# it against the plan), retries twice, and prints "FAIL NNN" for each page that
# could not be fetched or is not a PDF. The URLs from download_assets live only
# a few minutes, so run this right after getting them.
dir=$1
mkdir -p "$dir"
while read -r n id url; do
  [ -z "$n" ] && continue
  (
    if curl -sfL --retry 2 -o "$dir/$n.pdf" "$url" && head -c 4 "$dir/$n.pdf" | grep -q '%PDF'; then
      echo "$n $id" >> "$dir/index.txt"
    else
      rm -f "$dir/$n.pdf"; echo "FAIL $n"
    fi
  ) &
done
wait
echo "files: $(ls "$dir" | grep -c '\.pdf$')"
