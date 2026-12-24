# Auto Bounty

**Auto Bounty** is a manually started, foreground-only task that works from the in-game bounty case file to track and complete bounties from the bounty board. It does not consume the daily training allowance or change training or battle settings. It requires the Simplified Chinese UI and a normally displayed 16:9 game window (vision uses a 1920×1080 reference frame; other 16:9 sizes are normalized from the client area). Keep the game in the foreground and unobstructed while it runs.

## Where to start

Start it manually from any screen. The task first presses `Esc` to return to the recognizable open world, then opens the bounty case file from 待办事项.

## Flow

1. If the case file already has a tracked target, it uses that target. Otherwise it opens the board, chooses a poster whose name does not contain a skip word, and clicks 「接取悬赏令」.
2. For each tracking node it chooses the tracking action. A combat node is tracked through the map and fast travel, then the character walks to the target and starts simplified combat. An investigation node completes the lead-in dialogue, observes and clicks clues in order, then clicks 「结束观察」 once the puzzle is complete.
3. It continues to the next node of the same bounty until the settlement confirms completion, such as 「悬赏目标已达成」. It then returns to the case file and continues with a held target or picks another bounty.
4. When the board has no acceptable poster, it waits for refresh or ends according to the setting. It also ends after reaching the configured bounty limit.

## Settings

| Setting | Default | Meaning |
| --- | --- | --- |
| Max Bounties | 0 | Maximum bounties completed in this run; 0 keeps going until the board has no acceptable poster |
| Wait for Board Refresh | On | With no held bounty and an empty board (or only skipped posters), wait up to 360 seconds for a refresh; turn off to end immediately |
| Skip Bounties | Empty | Name substrings to skip when choosing; separate words with commas, semicolons or spaces. Empty accepts any bounty |
| Combat Timeout (seconds) | 600 | Maximum time for one simplified combat, 10–900 seconds; on expiry attack keys are released and the run reports failure |

## Limits and current verification

- Supports only the Simplified Chinese UI. It uses templates, OCR and client-area normalization rather than general pathfinding; near a target it approaches using the in-game objective marker and camera steering.
- Combat uses the game's Simplified Combat and Offensive Assist only: middle-click lock, hold left click for combos, and react to resolve/dodge prompts. It never changes the party, buys stamina or casts active skills.
- If a battle result shows 「复苏」, it clicks revive, waits for the open world, and reports failure instead of automatically retrying that bounty.
- Dialogue is skipped and advanced according to the configured policy. Observation clicks at most 30 clues and 15 view steps within 180 seconds. It does not click 「结束观察」 by default until observation completion or the end prompt is confirmed.
- Rule, observation, and orchestration regression tests pass offline (116 tests), and vision states were calibrated against real 1920×1080 captures. The complete live end-to-end flow still needs further verification; make sure the current screen is recognizable before a live run.
- Pause, focus loss, or stop releases held keys and stops clicks. On an error the task records the reason, but does not guarantee cleanup of already-open bounty pages.
