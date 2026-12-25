"""Opt-in daily partner gifts, driven by the pure rules in ``src.gift_rules``.

The runner only observes pages and carries out the decisions the rules return:
who is visited, how many gifts are sent, which liked gifts are bought within the
coin budget and when a shortfall leaves a charge pending manual review.
"""
from src import gift_rules, keybindings
from src.daily import ModuleResult
from src.daily_gift_reader import GiftReader, Page
from src.daily_rewards import DailyRewardsRunner, RewardsError, _is_stopped_error
from src.pending_charges import default_ledger

#: Ledger blocking group shared by partner-gift and gift-restock records.
GIFT_GROUP = "partner_gifts"

_BLOCK_TEXT = {
    "max_level": "默契已满级，跳过",
    "no_progress": "暂无默契成长，跳过",
    "no_affinity": "没有默契系统，跳过",
    "no_gift": "没有可用的授权礼物，跳过",
    "missing": "不在同谋列表中，跳过",
    "shared_exhausted": "今日全员赠礼次数已用尽",
}


class GiftRunner(DailyRewardsRunner):
    PROFILE_TIMEOUT = 20
    SEEK_DELAY = .15
    SEEK_LOCKED_LIMIT = 12
    SHOP_TIMEOUT = 15
    CLEANUP_TIMEOUT = 6
    _LEAVE_KINDS = ("world", "menu", "profile", "visitor", "bag", "selected", "gift_dialog",
                    "exchange", "listing", "shop", "offer", "locked", "office", "interact", "talk")
    _BACKABLE_PAGES = {"menu", "profile", "offer", "exchange", "shop", "listing", "locked"}

    def __init__(self, session, reader=None, ledger=None, **kwargs):
        super().__init__(session, reader=reader or GiftReader(getattr(session, "task", None)), **kwargs)
        self.ledger = ledger if ledger is not None else default_ledger()
        self.pending = ""
        self.spent = 0
        self.sent = 0
        self.shared_left = None
        self.locked_seen = set()
        self.short = False
        self.value = None
        self._read_only = True
        self._tracking = False
        self._last_page = None
        self._dirty = False

    # ------------------------------------------------------------------
    # Navigation primitives
    # ------------------------------------------------------------------
    def _click(self, x, y):
        if self._tracking:
            self._dirty = True
        super()._click(x, y)

    def _press(self, key):
        if self._tracking:
            self._dirty = True
        super()._press(key)

    def _see(self, *kinds, timeout=10, predicate=None):
        def read(image):
            if "world" in kinds and self._is_world(image):
                return Page("world")
            page = self.reader.read(image)
            if page and page.kind in kinds and (predicate is None or predicate(page)):
                return page
            return None

        page = self._stable(read, f"未能核实页面或结果（{' / '.join(kinds)}），已停止。", timeout)
        if self._tracking:
            self._last_page = page
            self._dirty = False
        return page

    def _back(self):
        self._press(keybindings.key_for("back"))

    def _menu_from_world(self):
        self._see("world")
        self._back()
        self._see("menu")

    def _leave(self, page, timeout=None):
        # Only navigation controls leave a known page. Never send a gift or
        # claim click here, including when a ledger record stays pending.
        wait = 10 if timeout is None else timeout
        for _ in range(8):
            if page.kind == "world":
                return
            if page.kind == "visitor":
                self._click(*page.button)
            elif page.kind in {"bag", "selected", "gift_dialog"}:
                if self.reader.read(self._capture()) != page:
                    raise RewardsError("关闭前赠礼页面已变化。")
                if page.kind == "gift_dialog":
                    self._click(*page.button)
                else:
                    self._click(1231, 41)
            elif page.kind in self._BACKABLE_PAGES:
                self._back()
            else:
                break
            page = self._see(*self._LEAVE_KINDS, timeout=wait,
                             predicate=lambda new: new.kind != page.kind or new.name != page.name)
        raise RewardsError("无法确认已返回主界面。")

    def _observe_current(self):
        def read(image):
            if self._is_world(image):
                return Page("world")
            return self.reader.read(image)

        return self._stable(read, "清场时未能确认当前页面。", self.CLEANUP_TIMEOUT)

    def _recover_home(self):
        """Confirm home afresh, or leave a known page with navigation only."""
        try:
            page = self._observe_current()
        except RewardsError as exc:
            safe_before = self._last_page is not None and (
                self._last_page.kind in self._BACKABLE_PAGES or self._last_page.kind == "world")
            if exc.code != "unconfirmed" or not self._dirty or not safe_before:
                raise
            # Our own input was sent after a page where back is known to be
            # navigation-only, but the result is unreadable. Send exactly one
            # back key as the conservative fallback; never guess a click, and
            # still require a fresh observation before claiming home.
            self._back()
            page = self._observe_current()
        if page.kind in {"world", "menu"}:
            return
        self._leave(page, timeout=self.CLEANUP_TIMEOUT)

    def _record_locked(self):
        try:
            detail = self.reader.locked_detail(self._capture())
        except Exception:
            detail = ""
        marker = detail or "未知位置"
        if marker not in self.locked_seen:
            self.locked_seen.add(marker)
            self._note(f"发现尚未解锁的同谋（{marker}），已跳过。")
        return marker

    def _find(self, name):
        self._menu_from_world()
        self._click(757, 382)
        page = self._see("profile", "locked", timeout=self.PROFILE_TIMEOUT)
        for _ in range(2):
            seen, locked = set(), 0
            key = "e" if _ == 0 else "q"
            while len(seen) < 60:
                if page.kind == "profile":
                    if gift_rules.alike(page.name, name):
                        return page
                    if page.name in seen:
                        break
                    seen.add(page.name)
                    locked = 0
                else:
                    self._record_locked()
                    locked += 1
                    if locked > self.SEEK_LOCKED_LIMIT:
                        break
                self._press(key)
                self._wait(self.SEEK_DELAY)
                page = self._see("profile", "locked", timeout=self.PROFILE_TIMEOUT)
        self._leave(page)
        return None

    def _enter_bag(self, profile, name):
        self._click(547, 192)
        page = self._see("office", "interact", "talk", "visitor", timeout=45)
        if page.kind == "office":
            if not gift_rules.alike(page.name, name):
                raise RewardsError("事务所提示的同谋与当前选择不一致，已停止。")
            self._click(*page.button)
            page = self._see("interact", "talk", "visitor", timeout=45)
        if page.kind == "interact":
            for _ in range(5):
                self._scroll(720, 351, -1)
                self._wait(.3)
                page = self._see("interact", "talk", "visitor", timeout=10)
                if page.kind != "interact":
                    break
            if page.kind == "interact":
                raise RewardsError("未能与同谋开始对话，已停止。")
        if page.kind == "talk":
            self._press(keybindings.key_for("interact"))
            page = self._see("visitor", timeout=30)
        if page.kind != "visitor" or not gift_rules.alike(page.name, name) or page.level != profile.level:
            raise RewardsError("访客页面与同谋档案不一致，已停止。")
        self._press(keybindings.key_for("interact"))
        bag = self._see("bag", timeout=30)
        if bag.name != name or bag.level != profile.level:
            raise RewardsError("赠礼页面与同谋档案不一致，已停止。")
        return bag

    def _open_bag(self, name):
        profile = self._find(name)
        if profile is None:
            return None
        if profile.level >= gift_rules.MAX_LEVEL:
            self._leave(profile)
            return None
        return self._enter_bag(profile, name)

    # ------------------------------------------------------------------
    # Ledger
    # ------------------------------------------------------------------
    def _dispatch(self, kind, page, detail, verify):
        self._check()
        if self.reader.read(self._capture()) != page:
            raise RewardsError("点击前页面已变化或未能核实，未执行。", "page_changed")
        try:
            record = self.ledger.begin(kind=kind, task="AutoDailyTask", detail=detail, group=GIFT_GROUP)
        except RewardsError:
            raise
        except Exception as exc:
            raise RewardsError(f"无法写入待核账本（{type(exc).__name__}），未执行。", "pending_store") from exc
        pending = record.get("id") if isinstance(record, dict) else ""
        if not pending:
            raise RewardsError("待核账本未返回记录编号，未执行。", "pending_store")
        self.pending = pending
        try:
            marked = self.ledger.mark_dispatched(pending)
        except Exception as exc:
            marked = False
            self._note(f"标记待核记录 {pending} 失败（{type(exc).__name__}）。")
        if not marked:
            # Nothing was clicked, so a still-prepared record may be withdrawn.
            try:
                withdrawn = self.ledger.withdraw(pending)
            except Exception:
                withdrawn = False
            if withdrawn:
                self.pending = ""
            raise RewardsError("待核账本无法标记为已派发，未执行。", "pending_store")
        self._click(*page.button)
        receipt = verify()
        try:
            settled = bool(self.ledger.settle(pending))
        except Exception as exc:
            raise RewardsError(f"回执已核实，但账本结算异常（{type(exc).__name__}）。", "pending_store") from exc
        if not settled:
            raise RewardsError("回执已核实，但待核账本未能结算。", "pending_store")
        self.pending = ""
        return receipt

    # ------------------------------------------------------------------
    # Roster and pre-visit survey
    # ------------------------------------------------------------------
    def _roster(self):
        """Read partner names in roster order without assuming a starting slot."""
        self._menu_from_world()
        self._click(757, 382)
        page = self._see("profile", "locked", timeout=self.PROFILE_TIMEOUT)
        forward, forward_names, wrapped = [], set(), False
        locked_run = 0
        for _ in range(40):
            if page.kind == "profile":
                if page.name in forward_names:
                    break
                forward.append(page)
                forward_names.add(page.name)
                locked_run = 0
                prev = page.name
            else:
                self._record_locked()
                locked_run += 1
                if locked_run > self.SEEK_LOCKED_LIMIT:
                    break
                prev = None
            self._press("e")
            self._wait(self.SEEK_DELAY)
            nxt = self._see("profile", "locked", timeout=self.PROFILE_TIMEOUT)
            if nxt.kind == "profile" and nxt.name in forward_names:
                if prev is not None and nxt.name == prev and nxt.name == forward[-1].name:
                    wrapped = False
                else:
                    wrapped = True
                page = nxt
                break
            page = nxt
        if wrapped:
            order = list(forward)
        else:
            back, back_names = [], set()
            locked_run = 0
            for _ in range(40):
                prev_name = page.name if page.kind == "profile" else None
                self._press("q")
                self._wait(self.SEEK_DELAY)
                nxt = self._see("profile", "locked", timeout=self.PROFILE_TIMEOUT)
                if nxt.kind == "profile" and prev_name is not None and nxt.name == prev_name:
                    page = nxt
                    break
                if nxt.kind == "profile":
                    if nxt.name not in forward_names and nxt.name not in back_names:
                        back.append(nxt)
                        back_names.add(nxt.name)
                    locked_run = 0
                else:
                    self._record_locked()
                    locked_run += 1
                    if locked_run > self.SEEK_LOCKED_LIMIT:
                        break
                page = nxt
            order = list(reversed(back)) + forward
        self._leave(page)
        return order

    def _survey(self, roster, value):
        only = {gift_rules.who(name) for name in value.only} if value.only else None
        skip = {gift_rules.who(name) for name in value.skip}
        recipients = []
        for profile in roster:
            name = profile.name
            if name in skip or (only is not None and name not in only):
                continue
            if profile.level >= gift_rules.MAX_LEVEL:
                recipients.append(gift_rules.Recipient(name=name, level=profile.level))
                continue
            found = self._find(name)
            if found is None:
                raise RewardsError("核对时找不到已列出的同谋，已停止。")
            if found.level >= gift_rules.MAX_LEVEL:
                recipients.append(gift_rules.Recipient(name=name, level=found.level))
                continue
            bag = self._enter_bag(found, name)
            if self.shared_left is None:
                self.shared_left = bag.counts.shared
            elif bag.counts.shared != self.shared_left:
                raise RewardsError("核对同谋时共享赠礼次数发生变化，已停止。")
            recipients.append(gift_rules.Recipient(
                name=name,
                level=bag.level,
                received_today=max(0, gift_rules.DAILY_LIMIT - bag.counts.left),
                liked_owned=any(tile.usable and tile.liked for tile in bag.tiles),
                other_owned=any(tile.usable and not tile.liked for tile in bag.tiles),
            ))
            self._leave(bag)
        return recipients

    # ------------------------------------------------------------------
    # Sending from the bag
    # ------------------------------------------------------------------
    def _gift_receipt(self, bag, expected):
        def matches(page):
            return (page.name == bag.name and bag.level <= page.level <= gift_rules.MAX_LEVEL
                    and (page.kind != "bag" or page.counts == expected))

        page = self._see("bag", "gift_dialog", timeout=30, predicate=matches)
        if page.kind == "gift_dialog":
            self._click(*page.button)
            page = self._see("bag", "visitor", "world", timeout=30, predicate=matches)
        if page.kind == "world":
            page = self._open_bag(bag.name)
            if page is None or not matches(page):
                raise RewardsError("离开赠礼页后未能核实回执，未重复赠送。", "pending_receipt")
        elif page.kind == "visitor":
            self._press(keybindings.key_for("interact"))
            page = self._see("bag", timeout=30, predicate=matches)
        if page.counts != expected:
            raise RewardsError("赠礼回执与预期次数不一致。", "pending_receipt")
        return page

    def _send_owned(self, bag, want, *, allow_unliked, liked_names):
        """Send up to ``want`` owned gifts, following choose_gifts per card."""
        chosen = {}
        picked = 0
        for liked_pass in ((True, False) if allow_unliked else (True,)):
            for tile in bag.tiles:
                if picked >= want:
                    break
                if not tile.usable or tile.liked != liked_pass:
                    continue
                amount, available = chosen.get(tile.x, (0, 0))
                first = amount == 0
                want_at_tile = 0
                while picked < want:
                    if first:
                        want_at_tile = want - picked
                    elif amount >= min(available, want_at_tile):
                        break
                    self._click(tile.x, 594)
                    page = self._see("selected", predicate=lambda p: dict(p.stacks) != dict(chosen))
                    if page.name != bag.name or page.level != bag.level or page.counts != bag.counts:
                        raise RewardsError("选择礼物后同谋或次数读数变化，停止赠送。")
                    current = [t for t in page.tiles if t.x == tile.x]
                    if not current or not current[0].usable or current[0].liked != tile.liked:
                        raise RewardsError("选中的礼物格与点击前不一致，停止赠送。")
                    stacks = dict(page.stacks)
                    if set(stacks) != set(chosen) | {tile.x}:
                        raise RewardsError("已选礼物清单与点击记录不一致，停止赠送。")
                    new_amount, new_available = stacks.get(tile.x, (0, 0))
                    if new_amount != amount + 1:
                        raise RewardsError("礼物件数没有按次增加，停止赠送。")
                    if not first and new_available != available:
                        raise RewardsError("礼物库存读数发生变化，停止赠送。")
                    if new_amount > new_available:
                        raise RewardsError("礼物件数超过读数中的可赠数量，停止赠送。")
                    if first:
                        label = page.item or f"格子{tile.x}"
                        picks = gift_rules.choose_gifts(
                            [gift_rules.GiftCard(label, liked=tile.liked, usable=True, owned=new_available)],
                            want - picked, allow_unliked=allow_unliked or tile.liked)
                        if not picks:
                            raise RewardsError("规则没有选中刚打开的可用礼物，停止赠送。")
                        want_at_tile = picks[0].count
                    if liked_pass and page.item and page.item not in liked_names:
                        liked_names.append(page.item)
                    amount, available = new_amount, new_available
                    chosen[tile.x] = (amount, available)
                    picked = sum(used for used, _ in chosen.values())
                    first = False
                    if amount >= new_available or picked >= want:
                        break
        if picked == 0:
            return bag, 0
        expected = type(bag.counts)(bag.counts.left - picked, bag.counts.shared - picked)
        detail = {"task": "AutoDailyTask", "gift": page.item, "partner": bag.name,
                  "count": picked, "received_today": gift_rules.DAILY_LIMIT - bag.counts.left,
                  "remaining_after": expected.left, "shared_after": expected.shared}
        receipt = self._dispatch("partner_gift", page, detail, lambda: self._gift_receipt(bag, expected))
        self.sent += picked
        self.shared_left = receipt.counts.shared
        return receipt, picked

    # ------------------------------------------------------------------
    # Shop
    # ------------------------------------------------------------------
    def _shop_from_world(self):
        self._menu_from_world()
        self._click(979, 382)
        page = self._see("exchange", "listing", timeout=self.SHOP_TIMEOUT)
        if page.kind == "exchange":
            self._click(*page.button)
            page = self._see("listing", timeout=self.SHOP_TIMEOUT)
        return page

    def _listing_after_back(self, page):
        """Back out of an offer until the listing is visible again."""
        for _ in range(2):
            self._back()
            try:
                page = self._see("listing", "exchange", timeout=10)
            except RewardsError:
                raise
            if page.kind == "listing":
                return page
            self._click(*page.button)
        return self._see("listing", timeout=self.SHOP_TIMEOUT)

    def _restock(self, name, bag, liked_names, need, value):
        """Buy up to ``need`` liked gifts; every unit is checked on its own."""
        self._leave(bag)
        self.reader.wanted = tuple(liked_names)
        current = None
        try:
            listing = self._shop_from_world()
            if not listing.tiles:
                self._note(f"{name} · 内幕交换里没有找到喜欢的礼物，未补购。")
                self._leave(listing)
                current = None
                return 0
            goods, points, coins = [], {}, None
            for listed_name, point in listing.tiles:
                self._click(*point)
                offer = self._see("offer", timeout=self.SHOP_TIMEOUT,
                                  predicate=lambda p: gift_rules.alike(p.item, listed_name))
                if coins is None:
                    coins = offer.balance
                elif offer.balance != coins:
                    raise RewardsError("查询商品时古董币余额读数不一致，停止补购。")
                goods.append(gift_rules.Good(offer.item, offer.price, None))
                points[offer.item] = point
                listing = self._listing_after_back(offer)
                current = listing
            if coins is None:
                self._leave(listing)
                return 0
            plan = gift_rules.plan_purchase_for(value, liked_names, goods, need, coins, spent=self.spent)
            if plan.short:
                self.short = True
            self._note(f"{name} · 想补购 {need} 件，计划 {plan.total} 件，预算内花费 {plan.cost} 古董币。")
            bought = 0
            stop = False
            for order in plan.orders:
                if stop:
                    break
                current = listing
                for _ in range(order.count):
                    point = points.get(order.good.name)
                    if point is None:
                        stop = True
                        break
                    self._click(*point)
                    offer = self._see("offer", timeout=self.SHOP_TIMEOUT,
                                      predicate=lambda p: (gift_rules.alike(p.item, order.good.name)
                                                           and p.price == order.good.price))
                    if gift_rules.budget(offer.balance, value.coin_reserve, value.coin_limit, self.spent) < offer.price:
                        self.short = True
                        stop = True
                        current = offer
                        break
                    detail = {"task": "AutoDailyTask", "gift": offer.item, "partner": name,
                              "price": offer.price, "coins_before": offer.balance,
                              "owned_before": offer.stock, "amount": 1, "spent_before": self.spent}
                    receipt = self._dispatch(
                        "gift_purchase", offer, detail,
                        lambda: self._see("offer", timeout=30, predicate=lambda p: (
                            gift_rules.alike(p.item, offer.item) and p.price == offer.price
                            and p.balance == offer.balance - offer.price
                            and p.stock == offer.stock + 1)))
                    self.spent += offer.price
                    bought += 1
                    current = receipt
                    listing = self._listing_after_back(receipt)
            if plan.short:
                self.short = True
            self._leave(current)
            current = None
            self._note(f"{name} · 已核实补购 {bought} 件，累计花费 {self.spent} 古董币。")
            return bought
        finally:
            self.reader.wanted = ()
            if current is not None and current.kind != "world":
                try:
                    self._leave(current)
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # Serving one partner
    # ------------------------------------------------------------------
    def _serve(self, decision, recipient, value):
        name = decision.name
        profile = self._find(name)
        if profile is None:
            raise RewardsError("结算前找不到已核对的同谋，已停止。")
        if profile.level >= gift_rules.MAX_LEVEL:
            raise RewardsError("结算前同谋默契已满级，已停止。")
        bag = self._enter_bag(profile, name)
        if self.shared_left is None:
            self.shared_left = bag.counts.shared
        if bag.counts.shared != self.shared_left:
            raise RewardsError("结算前共享赠礼次数与核对结果不一致，已停止。")
        received = max(0, gift_rules.DAILY_LIMIT - bag.counts.left)
        if received != recipient.received_today:
            raise RewardsError("结算前同谋今日已收次数与核对结果不一致，已停止。")
        want = min(decision.want, gift_rules.service_need(value, recipient), bag.counts.left, bag.counts.shared)
        if want <= 0:
            self._note(f"{name} · 已无可赠次数，跳过。")
            self._leave(bag)
            return
        liked_names = []
        buying_open = value.buy_missing and not self.short
        bag, picked = self._send_owned(
            bag, want, allow_unliked=gift_rules.allow_unliked_gifts(value, buying=buying_open),
            liked_names=liked_names)
        if picked:
            self._note(f"{name} · 已核实赠送 {picked} 份，今日累计已赠 {gift_rules.DAILY_LIMIT - bag.counts.left} 份。")
        want -= picked
        after_first = bag
        fallback_done = False
        if want > 0 and buying_open and value.buy_missing and not self.short:
            if not liked_names:
                self._note(f"{name} · 没有已拥有的爱心礼物可供辨认偏好，无法确认该买什么，未补购。")
            else:
                bought = self._restock(name, bag, liked_names, want, value)
                if bought:
                    reopened = self._open_bag(name)
                    if reopened is None:
                        raise RewardsError("补买后未能重新打开赠礼页，已停止。")
                    if reopened.counts.left != after_first.counts.left or reopened.level != after_first.level:
                        raise RewardsError("补买后同谋或剩余次数变化，已停止。")
                    if reopened.counts.shared != self.shared_left:
                        raise RewardsError("补买后共享次数读数不一致，已停止。")
                    bag, picked = self._send_owned(
                        reopened, want, allow_unliked=gift_rules.allow_unliked_gifts(value, buying=False),
                        liked_names=liked_names)
                    fallback_done = True
                    if picked:
                        self._note(f"{name} · 补购后已核实赠送 {picked} 份。")
                    want -= picked
                else:
                    # The shop walk returned to the world; the old bag page is stale.
                    bag = None
        if (want > 0 and buying_open and not fallback_done
                and gift_rules.allow_unliked_gifts(value, buying=False)):
            # The purchase attempt had its turn; only now may an unliked owned
            # gift fill the remainder (when the configuration permits it).
            if bag is None:
                reopened = self._open_bag(name)
                if reopened is None:
                    raise RewardsError("未补购后未能重新打开赠礼页，已停止。")
                if reopened.counts.left != after_first.counts.left or reopened.level != after_first.level:
                    raise RewardsError("未补购后同谋或剩余次数变化，已停止。")
                if reopened.counts.shared != self.shared_left:
                    raise RewardsError("未补购后共享次数读数不一致，已停止。")
                bag = reopened
            bag, picked = self._send_owned(
                bag, want, allow_unliked=True, liked_names=liked_names)
            if picked:
                self._note(f"{name} · 未补购后改用其他可用礼物赠送 {picked} 份。")
            want -= picked
        if want > 0:
            self._note(f"{name} · 仍有 {want} 份未赠出（预算不足、无可用礼物或不符合喜欢限制）。")
            if bag is not None:
                self._leave(bag)
            return
        if bag is not None:
            self._leave(bag)

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------
    def run(self, config):
        value = gift_rules.normalize_config(config)
        status, reason = "completed", ""
        self._tracking = False
        self._last_page = None
        self._dirty = False
        try:
            if value is None:
                raise RewardsError("同谋赠礼配置无效。")
            self.value = value
            if (config.get("Read Only (No Claim)", True) is not False or not value.enabled):
                status, reason = "not_applicable", "同谋赠礼未开启或处于只读模式。"
            else:
                state = self.ledger.snapshot()
                waiting = state.pending if state.corrupt else state.blocking_for(GIFT_GROUP)
                if state.corrupt or waiting:
                    self.pending = ", ".join(r["id"] for r in waiting)
                    raise RewardsError("待核账本存在未决记录或不可读。")
                self._read_only = False
                self._tracking = True
                roster = self._roster()
                recipients = self._survey(roster, value)
                sent_today = (gift_rules.DAILY_SHARED_LIMIT - self.shared_left
                              if self.shared_left is not None else 0)
                selection = gift_rules.select_recipients(
                    recipients, value, buying=value.buy_missing, sent_today=sent_today)
                by_name = {item.name: item for item in recipients}
                for decision in selection.decisions:
                    if decision.action == "serve":
                        self._serve(decision, by_name[decision.name], value)
                    elif decision.action == "complete":
                        self._note(f"{decision.name} · 今日已达设定次数，跳过。")
                    elif decision.action == "stop":
                        self._note("今日全员赠礼次数已用尽，结束赠礼。")
                    else:
                        self._note(f"{decision.name} · {_BLOCK_TEXT.get(decision.reason, decision.reason)}。")
                self._note(f"同谋赠礼完成 · 已核实 {self.sent} 份，花费 {self.spent} 古董币。")
        except Exception as exc:
            status = "stopped" if _is_stopped_error(exc, self.session) or (
                isinstance(exc, RewardsError) and exc.code == "foreground") else "blocked"
            reason = str(exc) if isinstance(exc, RewardsError) else f"同谋赠礼异常（{type(exc).__name__}）。"
            if self.pending:
                reason += f" 待核记录 {self.pending}，请手动核对。"
        home = False
        if self._tracking:
            try:
                self._recover_home()
                home = True
            except Exception as exc:
                detail = str(exc) if isinstance(exc, RewardsError) else f"同谋赠礼清场异常（{type(exc).__name__}）。"
                self._note(f"清场未确认返回主菜单或大世界：{detail}")
            finally:
                self._tracking = False
        summary = f"同谋赠礼 · 已核实 {self.sent} 份，已花费 {self.spent} 古董币。"
        return ModuleResult(
            module="partner_gifts", status=status, success=status == "completed",
            outcome=status, returned_home=home,
            notes=list(self.report.notes),
            report="\n".join(filter(None, [summary, *self.report.notes, reason])),
            reasons={"gifts": reason} if reason else {})
