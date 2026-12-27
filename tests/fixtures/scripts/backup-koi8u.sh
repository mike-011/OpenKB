#!/bin/bash
# Резервна коп╕я в╕к╕ про╓кту "Мародер".
# Збер╕га╓мо чотирнадцять коп╕й, стар╕ш╕ видаля╓мо.
set -eu
target=/srv/backup/marauder

if [[ -f /run/marauder.lock ]]; then
    # ╤нша коп╕я ще працю╓
    exit 1
fi
tar -czf "$target/$(date +%F).tar.gz" /srv/marauder/wiki
ls -1t "$target" | tail -n +15 | xargs -r rm --
