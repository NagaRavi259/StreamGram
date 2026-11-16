#!/usr/bin/env python3
"""Stop a pm2 app that writes too much log, even when pm2-logrotate keeps the files small.

Rotation caps what is on disk, so file size can't reveal a runaway. This samples each app's
error/out log once a minute (run from cron), records how many bytes were written since the last
sample (a rotation is detected by an inode change or a shrinking file), and stops the app when the
total written inside the rolling window exceeds the limit.

Usage: pm2_log_guard.py [app ...]      default app: StreamGram
Env:   LIMIT_GB (default 5)   WINDOW_HOURS (default 24)
"""
import json, os, subprocess, sys, time, syslog

LIMIT = float(os.environ.get("LIMIT_GB", "5")) * 1024 ** 3
WINDOW = float(os.environ.get("WINDOW_HOURS", "24")) * 3600
LOGDIR = os.path.join(os.environ.get("PM2_HOME", os.path.expanduser("~/.pm2")), "logs")
STATE = os.path.join(LOGDIR, ".pm2_log_guard_state.json")


def main(apps):
    now = time.time()
    try:
        state = json.load(open(STATE))
    except (OSError, ValueError):
        state = {}
    status = None
    for app in apps:
        for kind in ("error", "out"):
            path = os.path.join(LOGDIR, f"{app}-{kind}.log")
            try:
                st = os.stat(path)
            except OSError:
                continue
            s = state.setdefault(path, {"ino": st.st_ino, "size": st.st_size, "events": []})
            if st.st_ino != s["ino"] or st.st_size < s["size"]:
                delta = st.st_size                      # rotated / truncated: the new file is all new bytes
            else:
                delta = st.st_size - s["size"]
            s["ino"], s["size"] = st.st_ino, st.st_size
            if delta:
                s["events"].append([now, delta])
            s["events"] = [e for e in s["events"] if now - e[0] <= WINDOW]
            written = sum(e[1] for e in s["events"])
            if written > LIMIT:
                if status is None:
                    out = subprocess.run(["pm2", "jlist"], capture_output=True, text=True).stdout
                    status = {p["name"]: p["pm2_env"]["status"] for p in json.loads(out or "[]")}
                if status.get(app) == "online":
                    msg = (f"{time.strftime('%F %T')} {path}: {written/1024**3:.2f} GiB written in the last "
                           f"{WINDOW/3600:.0f}h (limit {LIMIT/1024**3:.2f}); stopping {app}")
                    syslog.syslog(msg)
                    open(os.path.join(LOGDIR, "pm2_log_guard.log"), "a").write(msg + "\n")
                    subprocess.run(["pm2", "stop", app], capture_output=True)
                    s["events"] = []                     # don't re-trigger once it has been restarted by hand
    tmp = STATE + ".tmp"
    json.dump(state, open(tmp, "w"))
    os.replace(tmp, STATE)


if __name__ == "__main__":
    main(sys.argv[1:] or ["StreamGram"])
