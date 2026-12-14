# Starbranch

Starbranch shows your local Codex chats as a wall of constellations. Each star is a chat or agent. Follow a branch to see who spawned whom, watch a grandchild work while its parent waits, or catch a light traveling between two agents when they exchange a message.

**[Play demo](https://shanaou11.github.io/starbranch/)** · Open the sample chat wall in your browser.

In the demo, select **Terra-01** in **Release review** and open **Inspect**. Terra sleeps from **0:05** to **0:16** while **Sol-01** keeps working. The expected wake time clears when Terra resumes. Press **Play** to see the full sequence.

![Starbranch’s offline demo showing a gold message light traveling from Sol to its sibling Terra in the Release review chat.](docs/demo.png)

## Try the demo

1. Open the demo above and press **Play**. On a smaller screen, scroll down to keep the **Release review** stars in view. Use **Replay** if you miss a light.
2. Watch **Release review**. About three seconds in, Sol sends a light back to Astra. Around five seconds, a light crosses to Sol’s sibling Terra. Around ten seconds, a violet light crosses from **Release review** to **Catalog review** when Catalog review records the delivery. Later, Luna-01 finishes and takes another assignment on the same star. Luna-02 appears on a new branch.
3. Select **Import validation** to explore a crowded chat. Its card shows 120 direct agents and five grandchildren, with 63 of the 125 agents in the snapshot. Use **Fit** to see all running branches or **Inspect** for the model-and-effort breakdown across all 125 agents.

The demo uses synthetic chats. To play offline, download [`index.html`](./index.html) with GitHub’s **Download raw file** button and open the saved file in your browser.

## Watch your own Codex chats

Live has been tested on Windows with Python 3.13 and Codex running under the same Windows account. It uses the Python standard library. Download the repository and keep `index.html` and `starbranch.py` together.

1. Open PowerShell in the extracted repository folder.
2. Start the local viewer.

   ```powershell
   python -B starbranch.py
   ```

3. Open the address printed in the terminal, normally [127.0.0.1:8765](http://127.0.0.1:8765/). The local viewer opens in **Live**. Select **Demo** whenever you want to replay the example.

Keep the terminal open while viewing. Press **Ctrl+C** there to stop the server. If the port is already busy, run `python -B starbranch.py --port 8766` and use the printed address.

## Read the wall

| What you see | What it means |
| --- | --- |
| Violet, gold, teal or rose star | The model family is Astra, Sol, Terra or Luna, respectively. The legend stays at the top of the wall. |
| Branch between stars | The parent spawned the child. Following another branch takes you to a grandchild. A reused agent keeps its star. |
| Repeating pulse | Codex recorded a turn start or execution activity on that open turn within the last 90 seconds. |
| A light within a card | The receiving agent recorded a delivery. The light takes the sender’s color. Parent and child use their branch. Siblings get a temporary arc. Both endpoints need to be visible in the focused diagram with motion enabled. |
| A light between cards | A separate chat recorded delivery of a message. The light travels from the sender’s card to the receiving card. |
| **Sleep requested** | Codex recorded a pending sleep on the current turn. The node stays quiet and **Inspect** shows the expected wake time. The chat can still show **Running** if another agent is working. |
| **In progress · unconfirmed** | The turn is still open, but recent activity could not be confirmed. The agent may be waiting for a tool or still working. |
| **Completed**, **Interrupted** or **Failed** | Codex recorded that outcome for the latest turn. **Unknown** means the collector could not identify a turn status. |

**Busy** opens by default and shows up to 13 chats. **Focused** shows the large chat and up to two others. The count beside the project filter includes all matching chats in the current snapshot. Your browser remembers your layout separately for Live and Demo.

The large diagram follows the most recently active running chat, including work by a descendant. Select a chat or agent to keep that chat in focus. **Follow latest** resumes automatic selection. Use the project filter to narrow the wall or **Inspect** for agent details.

In Live, hover over, focus, or select a star to highlight its ancestors and descendants. With Motion on, a newly observed branch draws in before the child blooms, a confirmed delivery rings at the receiver, and a turn seen completing flashes once. Starbranch only animates new branches when consecutive snapshots and the recorded agent totals support that conclusion. When several new generations appear together, the interior paths show immediately and eligible leaf branches grow from them.

In Live, open **Inspect** and select an agent to see up to five recent turns, newest first. Each row shows the turn’s status and available start and finish times. A second turn on the same agent can continue its earlier work. **New assignment from parent** appears when Starbranch can verify a delivery from that agent’s parent and tie it to the specific turn. A row without that label leaves the trigger unspecified. Parent-assignment evidence can be partial or unavailable even when the turn dates and statuses are available.

### Messages between chats

Open **Inspect** to see recent cross-chat messages for the selected chat. **Sent · receipt unconfirmed** means the sending chat recorded a successful send and Starbranch has yet to find a matching delivery. **Recipient confirmed** means the receiving chat recorded the delivery. That row can appear without a send timestamp if attribution to a specific send is uncertain. With Motion on and both cards on screen, a newly observed delivery sends a light in the sender’s model color across to the receiving card. If only one card is on screen, it briefly names the other chat. The receiver’s running status still depends on its own turn activity.

Both chats must be in the current snapshot. The collector checks up to 1,024 recent items per main chat and shows up to 128 events from the last 24 hours. It skips items larger than 64 KiB. To join a send and receipt, it checks the route, compares text locally, and requires a unique match within five minutes. If a full item page or unreadable record leaves a possible match unknown, Starbranch reports partial coverage and keeps the verified send and receipt separate. The browser receives only event and participant aliases and timestamps for each message.

## Local data and coverage

Live reads committed metadata from the current account’s `~/.codex` state and turn-history SQLite databases in read-only mode. It also reads bounded portions of eligible local session files. The browser receives labels for chats, projects, models and reasoning effort, along with IDs expressed as aliases, statuses, timestamps and a parent-assignment flag. Message bodies stay local. The server listens on the numeric loopback address it prints and restricts browser requests to the same origin. Programs on the same computer can still request the viewer’s metadata.

For Recent turns, Starbranch checks a bounded portion of the session file from each verified turn start for parent-assignment evidence. A split session log can supply newer turn evidence while the indexed history catches up. Starbranch ties the continuation to indexed history and looks ahead up to 512 KiB per eligible file per fresh collection. When a record spans reads, it rereads that completed record up to a 2 MiB limit. A larger or invalid record interrupts verification. A later indexed turn can restore it once Starbranch verifies that exact start in the file. Split-log delivery lights require a contiguous verified range within the recent 256 KiB message scan or a previously verified continuation that covers that range.

For an indexed current turn in an ordinary log, Starbranch checks up to 256 KiB at the end of the file for a native clock request, a recorded end to the turn, or signs that a newer turn started. A confirmed end can update the displayed status before SQLite catches up. If a newer turn conflicts with the indexed state, the older in-progress turn appears unconfirmed. A matching clock completion or new recorded execution can end **Sleep requested**. If the expected wake time passes without further activity or a confirmed completion, the status becomes **In progress · unconfirmed**.

Each snapshot covers up to 13 recent unarchived chats and 64 diagram nodes per chat, including the main node. Discovery starts from the latest 96 turn entries, 96 thread updates and 13 eligible interactive chats. It follows up to 32 parent edges per seed and prioritizes recently active branches. The chat summaries and the main chat’s **Delegation** field count all recorded direct agents and grandchildren. The **Subagents by model and effort** breakdown covers all recorded descendants, including agents outside the snapshot. The large card and Inspect show how many of those agents are in the snapshot when some are outside it. Running counts and other agents’ delegation counts cover the snapshot.

## Missing or older data

**No cross-chat messages observed** means the collector checked its available sources and found none for the selected chat within the scan limits. **Limited history** means a scan reached its usual limit. **Verification issue** means the collector could not verify some records. Select a coverage button next to the connection status to see which sources are affected. The viewer also reports gaps whose cause is unknown and sources that are unavailable. Verified rows and statuses can still appear with partial evidence. Older collectors can provide rows without reporting coverage. Starbranch shows the rows and marks coverage as unreported.

If the viewer shows **Disconnected**, check that Codex has run under the same account and its state and turn-history databases and active SQLite sidecar files are available. The wall labels the last observation while it retries. Inspect can keep the last observed turns for the selected agent while a refresh is unavailable. The collector can reuse a successful snapshot for two seconds from the end of collection. Opening or reconnecting the wall, or recovering a message feed, establishes a fresh baseline for future lights. The demo works independently of these files.

## Run the regression tests

Run `python -B -m unittest test_starbranch` from the repository with Python 3.13. With Node.js 24, run `node --test test_viewer.js` to exercise the standalone page against a simulated browser and synthetic Live responses. The checks use standard libraries and synthetic data.

## License

You can use and modify Starbranch in your own projects, including paid apps. Keep the copyright and permission notices with any copies or substantial portions of Starbranch. [MIT License](./LICENSE)
