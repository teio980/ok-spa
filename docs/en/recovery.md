# Shared Page Recovery and Safe Exit {#recovery}

Some daily failures are not missed clicks but uncertainty about where the task stopped: the estate assist report did not settle its button in time, another panel was left in front of the training entrance, or a gift or coffee flow ended partway through. Before continuing, two questions must be answered: **can we reliably tell which page this is, and can navigation alone leave it safely?** This page describes the shared capability built for that and its limits.

## Principles

- **Navigation only, never business actions.** Recovery sends only the configured back key (the key binding for back) or dismisses a confirmed reward-received overlay by clicking empty space. It never clicks claim, one-key assist, confirm, buy, exchange, give, or play again, and never opens a new page.
- **Actions follow recognized pages, not guesses.** Only a page explicitly recognized as safe to leave gets an action. Unknown pages, pages still waiting for confirmation, busy states, and result pages get none. The action table cannot assign an action to `world`, `menu`, or `unknown`.
- **Success requires a fresh frame.** After every action the driver captures and classifies again. It reports `returned_home=true` only after actually observing the world HUD or main menu. A dispatched action, a timeout, or an earlier glimpse of a similar page is not success.
- **Bounded and stoppable.** Recovery has a real-clock deadline that is not extended by loading or a foreground pause; it stops immediately when the task is stopped, the window loses foreground, or the input guard refuses input.

## How the shared driver works

The public entry point is `src.daily_navigation.return_home`. Each module supplies only its own page classifier and/or action table where it has better evidence; frame capture, waiting, guards, sending keys, and rereading belong to this driver. It does not start a background poller or a parallel scheduler, and input goes through the existing task/foreground click wrappers and the standard timing in `src/click_timing.py`.

1. Capture and classify one frame first. If it is already the world HUD or main menu, succeed with no input.
2. Before every action, check the deadline using the real clock, the task's stopped state, and the input guard. A foreground pause only waits for resume; it neither extends the recovery window nor permits input while paused.
3. When the current page has no declared action: if it is unrecognized (`unknown`), keep rereading without input during a short grace period so a loading screen, cutscene, or transition can settle; stop without input if it is still unknown after the grace. If it is a known page not authorized to leave, stop immediately as unsupported rather than trying another action.
4. Repeated actions on the same page that remains readable exhaust a per-page no-progress limit; total actions across pages are bounded too. A new known page after an action may get its own action, until the resting page is reached or the budget is exhausted.
5. Capture or normalization failure, classifier errors, and input failures return unconfirmed with a stable reason code and never masquerade as success. Framework cancellation propagates unchanged and is never turned into a retry.

The defaults are 18 seconds, polling/capture every 0.25 seconds, an unrecognized-page grace of 1.5 seconds, at most 2 consecutive actions for the same unchanged page, and at most 12 actions in total. `NavigationResult` records `returned_home`, `start_page`, `end_page`, ordered `steps` (action, page, target or page observed afterward), `reason`, and diagnostic `detail`. Common unconfirmed reasons include `timeout`, `unrecognized_page`, `unsupported_page`, `no_progress`, `capture_error`, `classifier_error`, `input_error`, `guard_error`, `guard`, `foreground`, and `stopped`. The unknown grace is not a prelude to blind input: nothing is sent while waiting.

## Default pages and actions

The default classifier reads training page state first, then confirms the world HUD or main menu with grayscale templates; when available it uses the estate and gift readers to add the assist report and partner profile, otherwise the page stays `unknown`. It does not treat a superficially similar menu as a page that can be backed out of.

| Known page | Action | Meaning |
| --- | --- | --- |
| World HUD (`world`), main menu (`menu`) | none | Safe endpoints, confirmed from a fresh frame only |
| Reward-received overlay (`got`) | click empty space | Only closes a confirmed reward arrival overlay; its buttons are not clicked |
| Roam, to-do, stage plan, pass pages, main training page | back key | Navigation pages already accepted by existing built-in flows |
| Estate assist report | back key | Only leaves the report; never clicks one-key assist |
| Partner profile (`gift_profile`) | back key | Only goes back; never clicks give, leave, buy, or similar business controls |
| Estate city page, ordinary-income page | back key | Additional known pages declared by the estate task |
| Coffee menu, coffee settlement page | back key | Declared only by the coffee adapter, and only after its busy-state exclusions pass |

Nothing outside the action table has a default. The `dismiss` empty point comes from the 1280×720 reference and is mapped through the actual window geometry; back uses the configured binding, and a missing binding or input channel is reported as failure.

## Module-specific evidence

### Auto Training and the training entrance

The training module's own classifier speaks first. If a run still cannot confirm home, it reuses the shared driver to return to the world HUD or main menu, handing over only pages that its classifier or the shared confirmed set accepts; other unknown screens are not assumed to be its list or settlement page.

When entering training from the main menu or open world, if the entrance is preceded by an estate report/estate page or a confirmed gift profile, the training flow recognizes it as a known leftover from the previous item and asks the shared driver to clean up with navigation once. Recovery must end at `world` or `menu`, after which the bounded entrance wait restarts on fresh frames. The estate assist report is accepted only from the full estate reader, not guessed from generic templates. Other pages, including frames that still look like training itself, are not backed out as leftovers; failed cleanup reports an unconfirmed entrance and sends no further clicks. Standalone training benefits as well because the change lives in the shared training flow, not just the daily queue.

### City Estate income

The estate module still verifies claims and cooldown as before; shared recovery does not participate in claiming. Only when the flow has not confirmed home and the task is not stopped does the estate step run one shared recovery at the end. The reader's `estate_city`, `estate`, and `estate_report` map to back-key-only pages, and anything else goes to the generic classifier. Thus a stop on the assist report only presses back and never clicks one-key assist. The recovery result is appended to the original report notes without replacing its failure reason; an original success without a real home confirmation is not treated as home. The standalone estate task and a manually added estate row report `returned_home` from this; a built-in estate row keeps the built-in aggregation and does not let shared recovery change how other built-in steps continue.

### Partner gifts

After sending its own input, the gift flow cleans up. It first stably rereads the world, main menu, or a known gift page; known bag/gallery/selected pages, gift dialog, exchange, shop, listing, locked prompt, and profile are left only with back or a confirmed dismiss navigation control, while interaction prompts are not treated as backable. If its own input was dispatched from a definitely backable page and the following reading is only "unconfirmed", the flow may conservatively send exactly one extra back key, then still requires a fresh observation to claim home; it never guesses clicks.

The gift result now binds `returned_home` to what cleanup actually confirmed instead of equating it with "the flow reported complete". Cleanup failure is noted in the report and an unconfirmed departure is never reported as success. Header identity check only rejects a header that plainly names a different partner; small corner text can confuse look-alike characters (for example 瞪/噔), so when the large character name agrees with the level and gift context, that name remains the identity anchor. See [Partner Gifts](daily.md#partner-gifts).

### Coffee Workshop

The manual coffee engine keeps its existing behavior of stopping at settlement after the claim limit. The generic classifier does not know coffee settlement or menu screens. Coffee therefore has its own adapter, `src.coffee.navigation`. It classifies a fresh frame only as a backable coffee menu, a backable settlement page, world/main menu, or unknown. A settlement page must satisfy the engine's own receipt predicate and show no other busy/result marker; menus count only on confirmed daily or peak entrance screens. Service in progress, pending claims, heat/foam minigames, bean refill, continue/play again, paused, rating, or failure states use calibrated engine markers and are never treated as backable. The adapter supplies only page evidence and the action table; the shared driver still sends and rereads. The manual coffee task's own code, pathing, and engine flow are not rewritten.

## Meaning inside the queue

Manually added Coffee Workshop, Auto Training, and City Estate rows run one borrowed pass serially. Whether that pass reports success or failure, if it was not stopped, the queue invokes this shared safe exit exactly once after it (coffee uses its adapter, the others the default entry). On confirmed exit the row keeps its own original success or failure and later rows may start; on a failed exit the row is failed (a pure success without confirmed home has outcome `return_unconfirmed`) and all later enabled rows are blocked. Stopped takes precedence over exit success.

Built-in steps keep their existing per-module continuation rules; putting them in the same queue does not silently give them "failure blocks later steps". Full queue order, report fields, and run outcomes are in [Free Queue and Safe Exit](daily.md#queue-recovery).

## Limits and verification status

- This is a bounded return to the open world or main menu, not a universal popup remover. It does not recover disconnects, login, purchase confirmations, unknown event pages, or finish a pending claim or purchase.
- Recovery reads only the current frame, never sends from a cached previous classification, never bypasses stop, foreground, or input guards, and adds no cross-run lock or persistent pending-charge record; those remain owned by the business modules.
- Related cases cover the shared driver's page actions, zero input on unknown pages, budgets and guards, stopping, each adapter, and queue integration. No new live end-to-end game verification was performed. Before using a multi-row queue in the real game, observe the ending of each manual flow on its own first.
