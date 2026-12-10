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

**How to see agents talk.** In Live, a light in the sender’s model color travels toward the recipient when Codex records a delivered message. Parent and child messages follow their existing branch. Siblings get a temporary curved line. Both stars must be visible in the focused diagram, with Motion on. Opening or reconnecting the wall starts from the current snapshot so old conversations do not play back. The regular running pulse still shows turn activity.

Starbranch checks the ends of recent local Codex session files for delivery records. It sends the viewer only an event ID, the two node IDs and the delivery time. The IDs are aliases local to the running Starbranch server. Missing records, ambiguous agent paths and messages outside the recent window can leave a conversation unseen.

**How to follow work.** The main view follows the running chat with the newest qualifying activity on its root or any visible descendant. If nothing is running, it shows the chat with the most recent recorded activity in the current view. Selecting a chat or agent keeps that chat in focus through refreshes. If your selection drops out of the snapshot, the wall tells you and restores it when it returns. Choose **Follow latest** to resume automatic focus.

The chat list and cards group running chats first, followed by unconfirmed chats, then the rest. Within each group the initial order uses recorded activity, newest first. Chats that stay in the same group keep their relative order on refresh.

The collector uses each visible member’s latest turn start, recorded outcome or qualifying execution timestamp on an open turn. Before applying the 12-chat and 64-node limits, it checks every member along the paths linking discovered chats and helpers to their roots. It gives priority to paths with the most recent running work, then fills the selected trees within the limits. Work on an undiscovered branch can fall outside the wall.
