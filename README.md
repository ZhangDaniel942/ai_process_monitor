# Daniel AI Process Monitor v0.4.0

macOS desktop monitor for AI-related processes, process trees, resource usage, launchd services, and durable AI Agent sessions.

## Features

- Explicit process identity rules to reduce false positives.
- AI tool overview grouped by category, with process count, CPU, memory, state, and root PID.
- Process tree with parent/child relationships and process-group resource totals.
- Double-click a process to inspect executable path, working directory, user, ports, and full command line.
- SQLite resource history sampled every 15 seconds; keeps the most recent 7 days.
- Resource history chart with 1-hour, 6-hour, and 24-hour ranges and per-tool filtering.
- **Agent sessions:** one durable session per AI root process identity (PID + OS start time).
- Session records include start/end observation time, elapsed duration, peak CPU, peak memory, last observed CPU/memory, and peak child-process count.
- Sessions persist across app restarts. If the Agent is still running when the monitor restarts, the existing session continues instead of being duplicated.
- Existing process START/STOP events and resource history database are retained.
- launchd user/system service listing.

## Agent session semantics

- A session begins at the AI root process's OS start time when first observed.
- CPU, memory, and process-count peaks are based on the monitor's 2.5-second refresh observations; brief spikes between refreshes can be missed.
- A process is considered ended when a later scan no longer finds the same root PID + start-time identity.
- If an Agent exits while the monitor is closed, its end time is recorded when the monitor next observes that it is gone. This is an observation time, not an exact kernel exit timestamp.
- PID reuse is handled by pairing PID with process start time.
- Sessions are not deleted by the 7-day resource-history cleanup; session history is retained.

## Install / upgrade

From the project root:

```bash
uv sync
uv run daniel-ai-monitor
```

The history database is retained at:

`~/Library/Application Support/DanielAIProcessMonitor/history.sqlite3`

The v0.4.0 schema adds `agent_sessions` using `CREATE TABLE IF NOT EXISTS`; it does not delete or replace existing tables.

## Standalone macOS app

Build a double-clickable `.app` bundle (includes Python, PySide6 and psutil; no terminal or virtualenv needed at runtime):

```bash
./packaging/build_app.sh
cp -R "dist/Daniel AI Process Monitor.app" /Applications/
```

- The app icon is rendered from the in-app brand mark by `packaging/make_icon.py` and cached in `build/AppIcon.icns`.
- Rebuild and re-copy after code changes; the app bundle does not track the source tree.
- The bundle is ad-hoc signed, which is fine for personal use on the same Mac. Distributing it to other Macs would require Developer ID signing and notarization.
- The app uses the same database path, so history and sessions survive rebuilds.
- Quit any `uv run daniel-ai-monitor` instance before launching the app so only one monitor writes samples.

## Notes

- CPU percentages are based on sampling; the first sample may be zero.
- Historical resource snapshots are stored every 15 seconds and old samples are pruned after 7 days.
- macOS privacy controls may prevent reading executable paths, working directories, usernames, or listening ports for some processes.
- The chart independently scales CPU and memory to show their trends; it is not a shared physical axis.
- The app is read-only: it does not terminate processes, modify launchd services, or send network requests.

## Development

```bash
uv sync
uv run python -m ai_monitor.app
```
