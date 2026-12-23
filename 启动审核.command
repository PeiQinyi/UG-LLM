#!/bin/sh
set -eu
cd "$(dirname "$0")"
url=http://127.0.0.1:8765
ready() {
    curl -fs --max-time 1 "$url/api/health" | grep -q 'ug-video-review'
}
if ready; then
    open "$url/"
    exit
fi
(
    for try in 1 2 3 4 5 6 7 8; do
        if ready; then open "$url/"; exit; fi
        sleep 1
    done
) &
exec ./ug serve
