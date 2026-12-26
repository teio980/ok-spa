# Gacha Analysis

**Gacha Analysis** is a standalone local statistics page in the sidebar, not an ok-script automation task. It never starts the game, sends input, or changes game state. It can read the in-game Break Records of a signed-in China mainland or Global client, or import existing JSON; all figures come from the records currently available.

!!! info "Scope"
    Syncing targets the **Windows China mainland and Global clients**. The client must be installed and have been signed in on this PC. For the Global client, the server cluster (`asia` / `na` / `eu` / `hmt`) is detected from game network logs or local browser history; when both CN and Global clients are installed, the most recently signed-in client is used first (and `SILVER_PALACE_GAME` / `SILVER_PALACE_GACHA_REGION` can override discovery). The game does not need to stay on a particular screen: the page does not read game frames. Syncing may fail when the official login state expires, the client or API changes, or the network is unavailable; sign in to the game again or retry later. Importing does not require the client.

## Display

The page uses a "Starfall Retrospective" workbench layout. In the light theme, warm paper surfaces, indigo-violet star tickets, and restrained gold and violet accents set the visual tone; the dark theme pairs a deep plum-ink ground with warm white text instead of simply inverting the colors. Everything scrolls inside one page, and narrower windows rearrange the pool cards into two columns or one.

- **Top bar and display settings**: the top bar holds the account drop-down, **Refresh**, and the **Display settings** menu. While a sync is running, **Refresh** turns into **Cancel sync**. The menu offers **Hide pools…**, **Allow online character artwork**, **Reduce motion**, and then **Import JSON…**, **Export current account JSON…**, and **Delete local records…**. **Allow online character artwork** is on by default and can be turned off at any time. Hiding pools only affects the pool list; it never deletes records or changes the overview, statistics, or exports. Export is unavailable when there is nothing to export.
- **Time range**: choose all records, the last 30 / 90 / 180 days, or custom start and end dates (leave a date empty for no limit; an end before the start shows an error and keeps the previous valid range). The range recalculates the overview, pool-card figures, recent 5★, luck rating, draw trend, drop forecast, and record list; pity progress and the full-career pity text always use the complete history. The time range and hidden pools are stored in local UI preferences, separate from record files; damaged or invalid preference values are ignored safely.
- **Statistics details**: collapsed by default. **Details** expands six overview figures: total pulls, five-star, four-star, average five-star, average UP, and estimated reactor crystals (a reference value converted at 160 reactor crystals per pull, not actual spending). In narrow windows the figure captions are hidden, while tooltips and screen readers still provide them.
- **Pool overview**: ordered as Limited Feature → Limited Monologue → Permanent Feature → Permanent Monologue → Debut Feature, with any other recorded pools appended by name. A plain-language label under the card title names the pool type: Limited Feature maps to "Limited character", Permanent Feature to "Standard character", Limited Monologue to "Limited weapon", Permanent Monologue to "Standard weapon", and Debut Feature to "Beginner pool". "Weapon" is the page's plain-language name for the game's formal "Motive" banners; unknown pools show no type label. A collapsed card starts with the pool title, a pull-count pill, and an expand chevron; it shows the average five-star figure in gold side by side with either average UP (for pools with a limited UP) or the five-star count (for the other pools) in purple, followed by up to three most recent 5★ as round-avatar-and-name chips and the full pity progress text. Clicking a card expands it; only one pool is expanded at a time, and the expanded card keeps its title, type label, figures, and progress in the header while the rating tabs and the history list sit side by side. Pools with no pulls in the selected time range stay listed: the card shows 0 pulls, — for the average figures, and "No records yet", while the pity text still uses the complete career history.
- **Expand focus motion**: clicking a card immediately makes it the full-row main card. The other pools fade out and collapse vertically over about 0.1 seconds, then leave the layout once hidden; meanwhile, after a short delay, the analysis area fades in and expands into place over about 0.15 seconds. While a pool is expanded, **Switch pool** below the card lists the other pools: choosing one fades and collapses the previous card's detail while the new card's analysis appears; clicking the current pool title again collapses it, fades out the detail, and fades the other pools back into the card grid. With rapid consecutive actions, a refresh, or a time-range change, the last action wins and no half-faded or half-collapsed cards are left behind. With **Reduce motion** enabled, the focus result stays the same (only the current pool is shown), but expanding, switching, and collapsing jump straight to the final layout with no fade-out, collapse, or reveal animation; turning it on mid-transition also settles immediately. The preference is saved locally. The `OK_SPA_REDUCED_MOTION` environment variable overrides it when set to `1`/`true`/`yes`/`on` (force on) or `0`/`false`/`no`/`off` (force off); when it is unset or unrecognized, the saved UI preference applies.
- **Accessibility and focus cues**: clicking a pool with the mouse does not leave an abrupt blue focus rectangle; focusing a pool title with Tab shows a thin indigo-violet outline as the keyboard focus cue instead. Screen readers announce the pool name, pull count, and expanded / collapsed state, and the type label can be read on its own; unknown pools show no type label and never announce an empty type.
- **Analysis tabs**: an expanded pool offers three tabs: **Luck rating**, **Draw trend**, and **Drop odds**.
    - Luck rating: a hexagonal emblem and title rated from average pulls per 5★ and per UP (or "Rating pending" when records are insufficient), a primary figure (average UP, or the 5★ / 4★ split), luckiest and unluckiest 5★ intervals, recent-rhythm bars, and a rarity-makeup donut. Luckiest and unluckiest use only complete 5★ intervals; green bars mark early drops, and the rest are colored by progress toward pity.
    - Draw trend: a daily or monthly pulls line chart (with earlier / later period zoom when there is a lot of data) and a five-star interval distribution chart; a dedicated empty state appears when the selected range has nothing to chart.
    - Drop odds: see "Drop forecast" below.
- **Pull history**: below an expanded pool, switch between **5★** and **All**, or click **Zoom in** to view the same list in an overlay (Esc or **Collapse** returns). Records are grouped by month and load more as you scroll to the end; click any row to expand or collapse its details. Five-star rows show a progress capsule for pulls since the last 5★ (and, in limited pools, since the last UP), mark off-rate 5★ with an "Off" stamp, and label lower-bound intervals as a known lower bound rather than an exact interval. Only visible rows are painted, so long histories scroll smoothly.
- **Character and motive artwork**: recent 5★ on pool cards, month banners and record rows in the history display character/motive avatars and portraits when artwork is available: avatars are center-cropped into circles or rounded badges, and banner portraits are framed by the artwork's focus point and faded into the background at 65% opacity. A recent 5★ chip is a shortcut to the pool it belongs to: clicking it expands and focuses that pool card instead of opening a separate character detail image. When artwork is missing, offline, or fails to load, rarity-colored placeholder badges and text take its place; no broken image appears, and the page and its statistics are never blocked.
- **Status messages**: a status line at the bottom of the page reports sync, import, export, and delete results; an unreadable local record file gets a dedicated error state (see below).

These colors, badges, progress capsules, and charts only make existing records easier to read. They do not change the definitions in this document and are not meant to reproduce in-game rarity colors, pity presentation, or drop probabilities.

## Getting records

- **Refresh** runs only after you click the button, and turns into **Cancel sync** while a sync is running. The page reads login information saved by the installed official client, asks the matching official login and gacha services (China mainland or Global) for Break Records from the five known pools, and merges them into local storage. Login tokens stay in memory only during the sync: they are not written to record files, shown in the UI, or logged. This page does not send records to NekoGame or another third party.
- **A sync can partly succeed**: if one pool fails, results from the other successful pools are kept and the failed pools are listed. The account's local file is not replaced until the sync result is ready. Cancelling on the page discards the in-progress result and leaves the previous records unchanged.
- **Import JSON** lives in **Display settings** and accepts files exported by this page, NekoGame-style packages, silverpalace UIGF-style packages, and a bare row list when the currently selected account can supply a fallback UID. The file must be UTF-8 JSON of at most 20 MiB. Invalid structure, conflicting fields, or a missing account identifier reject the whole import without changing existing records. Import merges by record ID.
- **Export JSON** also lives in **Display settings** and saves the current account's records wherever you choose, with `silver_palace_gacha.json` as the default file name. Exported files contain personal play data such as the UID, pull times, pools, and results; check them before sharing.

Synced or imported records are stored per account in `reports/gacha/records_<uid>.json`. **Delete local records…** in **Display settings** asks for confirmation and then removes the current account's local file. It does not delete the game account or exported copies saved elsewhere.

## How figures are calculated

Apart from **Drop forecast**, which is an estimate for reference, the page reports only statistical conclusions that available records support.

| Figure | Definition |
| --- | --- |
| Total pulls | All recorded pulls for the account, including the current pity after the last 5★ |
| 5★ / 4★ | Count of records at that rarity |
| Average five-star (avg pulls / 5★) | Sum of each pool's in-pool position of its last 5★ divided by the total number of 5★; equivalently, sum over pools of `last 5★ position ÷ that pool's 5★ count`. Does not include pity after the last 5★. Shows — when there are no 5★ records |
| Average UP (avg pulls / UP 5★) | Limited-UP pools only: sum of each pool's in-pool position of its last UP 5★ divided by the number of limited UP 5★ records. Off-rate standard 5★ records and pity after the last UP are excluded. Shows — when there are no limited UP 5★ records |
| Estimated reactor crystals | Total pulls in the selected range × 160. Converted at 160 reactor crystals per pull (1.0 basis), ignoring actual payment methods such as pull tickets; for reference only, not actual spending |
| Current pity | Resets on an UP 5★ in limited UP pools, and on any 5★ in the other pools; accumulated separately for each of the five pools |
| Pulls since last 5★ (5★ history) | The pull's cumulative in-pool position since the previous 5★; any 5★ resets it |
| Pulls since last UP (5★ history) | In a limited pool, pulls since the previous UP 5★; an off-rate standard 5★ does not reset it. Shows — for non-limited pools |

### Pools and validation thresholds

This page distinguishes pools using the definitions below. These thresholds check whether records are self-consistent; they are **not published official probabilities or a guarantee**. If rules or APIs change, the game's official wording takes precedence.

| Pool ID | Name | 5★ reset basis | Validation ceiling | Notes |
| --- | --- | --- | --- | --- |
| `2001` | Limited Feature (限时剧目) | UP 5★ | 100 | UI label "Limited character"; an off-rate standard 5★ does not reset UP pity |
| `1001` | Permanent Feature (固定剧目) | Any 5★ | 80 | UI label "Standard character" |
| `3001` | Limited Monologue (限时独白) | UP 5★ | 80 | UI label "Limited weapon"; called "Motive" in the game |
| `1002` | Permanent Monologue (固定独白) | Any 5★ | 80 | UI label "Standard weapon"; called "Motive" in the game |
| `4001` | Debut Feature (首演剧目) | Any 5★ | 50 | UI label "Beginner pool"; after 50 cumulative pulls the page reports the debut limit reached and stops accumulating |

Average five-star and Average UP are statistical means based on the available records and the definitions above. They are not the mathematical expectation of a complete cycle, the official combined 5★ rate, or the expected pulls per UP.

### Drop forecast

The drop forecast is an **estimate for reference, not official probability**, and it never writes to records or changes any statistics.

- The model is a community estimate. Official announcements give the base rate, consolidated rate, soft-pity start, and hard pity; per-pull rates in between are not published, so the curve is fitted to the consolidated rate with a monotonic power curve. Pools without a confirmed pity rule show no forecast.
- Each pool forecasts a single target at a time: pools with a limited UP target the UP (an off-rate standard 5★ does not reset UP pity), and the other pools target any 5★.
- Pity defaults to the current pity in the pool's complete career history, and can also be entered manually for a trial calculation; a manual value is never written to records, and **Use records** restores the automatic value. When history is only a lower bound, the forecast uses that bound and notes that real pity may be higher; when records exceed the pity ceiling or are otherwise inconsistent, the page asks you to check the records instead of showing figures.
- A pool with more than 600 pulls in its complete career history and enough complete intervals offers **Fit to my records**, which fits per-pull rates from that pool's full history (UP pools use only complete UP intervals, the others use 5★ intervals, and hard pity is always kept). The chart then shows the original model alongside the fitted one.
- The panel shows the chance on the next pull and within the next 10 pulls, the expected pulls to the target, the latest pull for the target or the pulls left to hard pity, plus a "next drop" donut, a probability range bar, and a future per-pull probability curve.

## Missing history and invalid records

- **Lower bound**: when the page shows "≥n (earlier history may be missing)", the available records contain no reset anchor for that pool. Real pity may be higher, so the number must not be treated as exact progress.
- **Invalid records**: if records exceed the validation ceiling or a pull reaches a reset boundary without a valid reset, the page shows "Invalid records" and does not produce a pity conclusion. Check the record source or sync result; do not treat it as usable pity.
- **Debut limit**: pool `4001` is checked against cumulative pulls. Even if pull 50 was a 5★, the page still reports the debut limit reached once 50 pulls have been recorded. An invalid boundary takes priority over the debut-limit display.
- **Read failure**: when the local record file cannot be read because of permissions or a lock, the page shows a dedicated error state and marks the overview figures with — rather than presenting a zero-pull empty account or overwriting the file. Export and hiding pools are unavailable in this state; importing, deleting, or syncing again still works. Check whether the file is in use, or back it up and fix its permissions; refreshing after the problem file is removed restores the normal view.

These conclusions apply only to the records currently available on this PC. Missing history is never treated as zero pity, and estimates are never presented as official probabilities or as a whole-account true average.

## Artwork and offline caching

- Character and motive avatars and portraits are display artwork and **fetch online by default**: the page requests the avatars and portraits it needs on demand. To stay offline, untick **Allow online character artwork** in **Display settings**; the page then reads only the local cache and falls back to placeholder badges for misses. Like hidden pools, this preference is stored in local UI preferences, and an explicit off choice is remembered so the next launch stays offline.
- When online, it requests only the artwork catalog and the single avatar or portrait currently being displayed, with no bulk pre-download. Requests go only to the public artwork sources in the built-in allowlist and carry no UID, pull records, login token, or cookie. Downloaded artwork is cached under the local `cache/gacha-art` directory and read from cache first; existing cache remains usable offline.
- Downloads are checked for size and image format and written atomically; the catalog and individual images have cache lifetimes and failure backoff, and the same asset is never requested concurrently.
- When loading fails, artwork is missing, or the page is offline without a cached copy, the avatar or portrait slot shows a rarity-colored placeholder badge or stays empty. Text, statistics, and records always remain fully readable; artwork loads on background threads and never blocks the page. After the page closes or the account, time range, pool, tab, or hidden pools change, stale results are discarded instead of being applied to the current view.
- **Reduce motion** is also saved in local UI preferences and can be overridden by the `OK_SPA_REDUCED_MOTION` environment variable (values are listed under "Expand focus motion" above). It only controls the expanding, switching, and collapsing transitions for pools; it does not change statistics, chart data, or artwork loading.

## Privacy and limitations

- Syncing starts only when you click; there is no scheduled background sync and local records are not uploaded to a third party. Artwork network access is on by default and can be turned off at any time; it requests public artwork files only and sends no account or record information.
- Local files and exports contain personal play data such as the UID, character/motive names, and pull times. Keep them private, back them up before deleting records, and do not commit or share unmasked files publicly.
- There is no automatic pulling, resource spending, or cloud sync between devices; the drop forecast is only a reference estimate based on public information or your own records, not an official prediction.
- Data comes from the official client's login state and official services. When those services change, the account login expires, or the client is absent, use export/import instead. Do not bypass login or security checks.
