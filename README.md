# Starbranch

From this folder on the Windows PC running Codex, start the viewer in PowerShell.

```powershell
python -B starbranch.py
```

Open the address printed in that terminal, normally `http://127.0.0.1:8765/`, and select Live. Keep the terminal open while using the viewer. Press Ctrl+C there to stop it. If the port is in use, run `python -B starbranch.py --port 8766`. Opening `index.html` directly supports the offline demo.

The local server reads committed Codex metadata on request. It needs Python 3 with its standard SQLite module and the current Codex state and turn-history databases with their active WAL sidecars. Unavailable or incompatible sources put the Live view offline. The server binds only to the Windows loopback address. Local programs running on the PC can request the same metadata as the viewer.

**What the wall covers.** Each snapshot starts with the latest 96 turn entries, 96 thread updates, and 12 eligible interactive chats across local projects. Codex’s user, handoff and agent-created chat classes can be roots. For legacy rows without a class, Starbranch recognizes the interactive client source. It follows recorded parent edges to show up to 12 recent unarchived root chats and 64 nodes per chat. Recent descendant paths take priority. Discovery follows at most 32 parent edges per seed. Older activity can fall outside these windows. A workspace folder name can supply the project label when Codex has no assigned project. Explicit chat names and agent nicknames appear when available. Other names use session-local aliases, which stay stable when a helper takes another turn.

**How to read activity.** A Running pulse means Codex recorded the start of the latest open turn, or execution activity for that turn, within the last 90 seconds. Opening the wall late or returning after a break uses the same source timestamps. Each new recorded activity can renew the pulse during a long turn. A quiet turn, including one waiting for a tool, becomes unconfirmed and can still be working. Disconnected, stale and paused views stop animating. Terminal badges show the recorded outcome on the next refresh. A node with no recognized turn shows Unknown. A chat takes its root status unless a visible member is running or has an unconfirmed open turn.

The collector checks up to 32 recently updated items for the same thread and turn using an index. It uses recorded starts and completions for reasoning, agent messages, commands, tool calls, file changes, searches and image views. User messages and notifications about another agent are excluded. Item contents stay in Codex. When the optional item timestamps or index are unavailable, a recent turn start can still produce a pulse. State and turn history are separate read-only snapshots, so a newly recorded change may appear on the following refresh.
