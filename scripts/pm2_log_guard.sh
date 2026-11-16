#!/usr/bin/env bash
# Stops a pm2 app if its error or out log grows past a size limit (default 5 GiB).
# Safety net behind pm2-logrotate: a runaway loop can't fill the disk while nobody is watching.
# Usage: pm2_log_guard.sh [app-name ...]   (default: StreamGram)   LIMIT_GB overrides the limit.
export PATH="$PATH:/usr/local/bin:/usr/bin:/root/.nvm/versions/node/*/bin"
LIMIT=$(( ${LIMIT_GB:-5} * 1024 * 1024 * 1024 ))
LOGDIR="${PM2_HOME:-$HOME/.pm2}/logs"
apps=("$@"); [ ${#apps[@]} -eq 0 ] && apps=(StreamGram)
for app in "${apps[@]}"; do
  for kind in error out; do
    f="$LOGDIR/$app-$kind.log"
    [ -f "$f" ] || continue
    size=$(stat -c %s "$f")
    if [ "$size" -gt "$LIMIT" ]; then
      status=$(pm2 jlist 2>/dev/null | python3 -c "import sys,json;print(next((p['pm2_env']['status'] for p in json.load(sys.stdin) if p['name']=='$app'),''))")
      [ "$status" = "online" ] || continue
      logger -t pm2_log_guard "$f is $((size/1048576)) MiB > limit; stopping $app"
      echo "$(date '+%F %T') $f is $((size/1048576)) MiB > limit; stopping $app" >> "$LOGDIR/pm2_log_guard.log"
      pm2 stop "$app" >/dev/null 2>&1
    fi
  done
done
