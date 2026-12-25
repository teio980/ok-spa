"""Project-owned copy for ok-script's built-in settings views.

Task names and descriptions already have their own catalog.  The application
shell around them - Settings, Basic Options, Game Launch, App Launcher and the
Notification page - is owned by ok-script, so its English strings cannot be
edited in this repository's PO files.  This focused translator fills that gap
without changing config keys or stored values.

The interaction picker in the connection popover is the one exception that is
translated for every language: ok-script has no catalog entry for the
project-owned ``CursorSyncBackground`` backend, so its card would show only
the class name.  Those labels are project copy, Chinese for the Simplified
Chinese UI and English for all other languages (ok-script falls back to
English as well).
"""

from __future__ import annotations

from PySide6.QtCore import QCoreApplication, QTranslator

from src.ui_text import uses_simplified_chinese_ui

# Static controls on settings_page.py.  The first block is its own QTranslator
# context; the remaining entries use ok-script's ``app`` context.
_SETTING_TAB_ZH = {
    "Use system setting": "跟随系统",
    "Light": "浅色",
    "Dark": "深色",
    "Application Theme": "应用主题",
    "Change the appearance of the application": "调整应用的外观",
    "Mica": "云母",
    "Acrylic": "亚克力",
    "None": "无",
    "Window Material": "窗口材质",
    "Mica tints the window with your wallpaper, Acrylic blurs what is behind it": (
        "云母会用壁纸为窗口着色，亚克力会模糊窗口后方的画面"
    ),
    "Language": "界面语言",
    "Set your preferred language": "选择你偏好的界面语言",
    "App Config": "应用设置",
}

_CONFIG_CARD_ZH = {
    "Reset Config": "恢复默认",
}

_LINKS_BAR_ZH = {
    "Download": "下载",
    "FAQ": "常见问题",
    "Share": "分享链接",
    "Sponsor": "赞助",
    "Share Link copied to clipboard": "分享链接已复制到剪贴板",
}

_APP_ZH = {
    # Option names, group headings and descriptions.
    "App Config": "应用设置",
    "Basic Options": "基础选项",
    "Notification": "通知",
    "Game Launch": "游戏启动",
    "App Launcher": "应用启动器",
    "Configure the app launcher": "配置应用启动器",
    "Game": "游戏",
    "Tasks": "任务",
    "Daily Tasks": "日常任务",
    "Application": "应用",
    "Shortcuts": "快捷方式",
    "Developer": "开发者",
    "Blur": "模糊",
    "Other": "其他",
    # Notification provider headings added by src.ui_polish.
    "System Tray": "系统托盘",
    "Bark": "Bark 推送",
    "Discord": "Discord 推送",
    "Telegram": "Telegram 推送",
    "WeCom": "企业微信",
    "QQ Bot": "QQ 机器人",
    "PushPlus": "PushPlus 推送",
    "ntfy": "ntfy 推送",
    "SMTP Email": "SMTP 邮件",
    "Desktop Clients (Unstable)": "桌面客户端（不稳定）",
    "Choose where notifications are delivered. Notifications always appear in the app; enable any additional providers you want to receive them.": (
        "选择通知的接收方式。应用内始终会显示通知；可按需开启其他接收渠道。"
    ),
    "Game Path": "游戏路径",
    "Auto Start When Game Window Is Ready": "游戏窗口就绪时自动启动",
    "Auto Start {app_name}": "随 {app_name} 自动启动",
    "Auto Update": "自动更新",
    "Launcher": "启动器",
    "Open Launcher": "打开启动器",
    "Start the launcher automatically when you sign in": "登录系统时自动启动启动器",
    "Choose how the launcher installs updates": "选择启动器安装更新的方式",
    "Open the app launcher to manage updates": "打开启动器以管理更新",
    "Manual Update": "手动更新",
    "Automatic Update(Release Only)": "自动更新（仅正式版）",
    "Automatic Update (Pre-release)": "自动更新（含预发布版）",
    # Screenshot privacy: project-owned option shown inside ok-script's page.
    "Screenshot Privacy": "截图隐私",
    "When enabled, the UID in auto-saved, click, manual, and MCP screenshots and in images sent by notifications is covered with solid black. Game recognition still uses the original image. Only a confirmed 16:9 view without dark edge bands uses the fixed UID box; other layouts are replaced with a blank placeholder so a shifted UID cannot leak. Template captures, logs, and reports are not masked; do not share unmasked template-capture images.": (
        "开启后，自动截图、点击截图、手动截图、MCP 截图以及通知外发的图片中的 UID 会用黑色纯色遮挡；游戏识别仍使用原始画面。仅当画面确认为 16:9 且四边没有暗色留边时，才按固定 UID 区域遮挡；其他布局会保存为空白占位图，避免 UID 偏移后漏遮。模板采集、日志和报告不会打码，请勿公开未打码的模板采集图片。"
    ),
    "Mask Private Info in Screenshots": "在截图中遮挡隐私信息",
    # Optional read-only task log overlay.
    "Log Overlay": "日志小窗",
    "Show Read-only Task Log Overlay (F8)": "显示只读任务日志小窗（F8）",
    "Off by default. When enabled, a read-only panel shows recent user-facing task log messages in a floating window over the game and ok-spa, so logs stay visible during one-click daily runs. It ignores mouse input and never takes focus. Press F8 to toggle it; while it is on, F8 is reserved by ok-spa. The panel hides when the game window is minimized or unavailable.": (
        "默认关闭。开启后在游戏与 ok-spa 窗口上方显示只读浮窗，展示最近的任务日志，一键日常运行时也能看到；鼠标点击会穿透，不会抢占焦点。按 F8 可切换，开启期间 F8 由 ok-spa 占用；游戏窗口最小化或不可用时自动隐藏。"
    ),
    # Basic options: groups and fields.
    "Auto Start Game When App Starts": "启动应用时自动启动游戏",
    "Exit App when Game Exits": "游戏退出时同时退出应用",
    "Auto Resize Game Window": "自动调整游戏窗口大小",
    "Mute Game while in Background": "游戏切到后台时静音",
    "Launch with DX11": "使用 DX11 启动游戏",
    "Start/Stop": "启动/停止",
    "HotKey": "快捷键",
    "Trigger Interval": "触发间隔",
    "Increase Delay between Trigger Tasks to Reduce CPU/GPU Usage(Milliseconds)": (
        "增加触发任务之间的间隔，以降低 CPU/GPU 占用（毫秒）"
    ),
    "Minimize Window to System Tray when Closing": "关闭窗口时最小化到系统托盘",
    "Kill Launcher After Start": "启动游戏后关闭启动器",
    "Create Start Menu Shortcut": "创建开始菜单快捷方式",
    "Create or update the Start Menu shortcut when the app starts": "应用启动时创建或更新开始菜单快捷方式",
    "Create Desktop Shortcut": "创建桌面快捷方式",
    "Create or update the Desktop shortcut when the app starts": "应用启动时创建或更新桌面快捷方式",
    "Enable MCP Server": "启用 MCP 服务器",
    "Allow local coding agents to control this app and run Python code": "允许本机编码代理控制此应用并运行 Python 代码",
    "Enable Blur": "启用模糊",
    "Blur Algorithm": "模糊算法",
    "Blur Interval": "模糊间隔",
    "Resize Game Window To": "调整游戏窗口为",
    "Only When Unsupported": "仅在不受支持时",
    "Size the game window is resized to and kept at after the game starts. The --resize command line argument overrides it": (
        "游戏启动后将窗口调整为并保持为该尺寸；--resize 命令行参数会覆盖此设置"
    ),
    "Blur Game UID etc to enhance OLED life": "模糊游戏 UID 等内容，延长 OLED 屏幕寿命",
    "Method used to obscure configured areas": "遮挡已配置区域的方式",
    "Seconds between processed overlay updates": "遮罩处理更新的间隔秒数",
    "None": "无",
    "Inpaint": "图像修复",
    # Notification providers and fields.
    "System Notification": "系统通知",
    "Show notifications using the Windows system tray": "通过 Windows 系统托盘显示通知",
    "Bark Notification": "Bark 通知",
    "Send notifications through the Bark iOS app": "通过 Bark iOS 应用发送通知",
    "Bark Server URL": "Bark 服务器地址",
    "Bark server URL; do not change unless needed": "Bark 服务器地址；非必要请勿修改",
    "Bark Device Key": "Bark 设备密钥",
    "Device key registered in the Bark app": "在 Bark 应用中注册的设备密钥",
    "Bark Group": "Bark 分组",
    "Notification group; leave empty to send without a group": "通知分组；留空则不分组发送",
    "Bark Icon": "Bark 图标",
    "Notification icon URL; leave empty to use the app default icon": "通知图标地址；留空则使用应用默认图标",
    "Bark Sound": "Bark 提示音",
    "Ringtone name; leave empty to use the app default": "提示音名称；留空则使用应用默认提示音",
    "Bark Level": "Bark 通知级别",
    "Normal: display immediately and wake the screen\nPassive: notification list only\nTime Sensitive: show during Focus\nCritical: sound even in silent mode": (
        "正常：立即显示并点亮屏幕\n被动：仅显示在通知列表中\n时效性：专注模式下仍显示\n紧急：静音模式下也会响铃"
    ),
    "Bark URL": "Bark 跳转链接",
    "Link to open when the notification is tapped": "点击通知时打开的链接",
    "Bark Archive": "Bark 历史记录",
    "Whether to save notifications in Bark history": "是否将通知保存到 Bark 历史记录",
    "Discord Notification": "Discord 通知",
    "Send notifications to a Discord webhook": "通过 Discord Webhook 发送通知",
    "Discord Webhook": "Discord Webhook 地址",
    "Discord channel webhook URL": "Discord 频道 Webhook 地址",
    "Telegram Notification": "Telegram 通知",
    "Send notifications through the Telegram Bot API": "通过 Telegram Bot API 发送通知",
    "Telegram Bot Token": "Telegram 机器人令牌",
    "Telegram bot token from BotFather": "从 BotFather 获取的 Telegram 机器人令牌",
    "Telegram Chat ID": "Telegram 会话 ID",
    "Telegram user, group, or channel chat ID": "Telegram 用户、群组或频道的会话 ID",
    "Enterprise WeChat Webhook Notification": "企业微信 Webhook 通知",
    "Send notifications through an Enterprise WeChat group bot": "通过企业微信群机器人发送通知",
    "Enterprise WeChat Webhook URL": "企业微信 Webhook 地址",
    "Enterprise WeChat group bot webhook URL": "企业微信群机器人 Webhook 地址",
    "QQ Bot API Notification": "QQ 机器人通知",
    "Send notifications through the QQ Guild Bot API": "通过 QQ 频道 Bot API 发送通知",
    "QQ Bot API App ID": "QQ 机器人 App ID",
    "QQ Bot application ID": "QQ 机器人应用 ID",
    "QQ Bot API Token": "QQ 机器人令牌",
    "QQ Bot application token": "QQ 机器人应用令牌",
    "QQ Bot API Channel ID": "QQ 频道 ID",
    "QQ channel ID to receive notifications": "接收通知的 QQ 频道 ID",
    "PushPlus Notification": "PushPlus 通知",
    "Send notifications through PushPlus (pushplus.plus)": "通过 PushPlus（pushplus.plus）发送通知",
    "PushPlus Token": "PushPlus 令牌",
    "User or message token from pushplus.plus": "pushplus.plus 的用户令牌或消息令牌",
    "PushPlus Topic": "PushPlus 群组编码",
    "Optional group code; leave empty to send only to yourself": "可选群组编码；留空则仅发送给自己",
    "ntfy Notification": "ntfy 通知",
    "Send notifications through ntfy (ntfy.sh or a self-hosted server)": "通过 ntfy（ntfy.sh 或自建服务器）发送通知",
    "ntfy Topic URL": "ntfy 主题地址",
    "Full topic URL, e.g. https://ntfy.sh/your-topic": "完整主题地址，例如 https://ntfy.sh/your-topic",
    "ntfy Access Token": "ntfy 访问令牌",
    "Optional access token; leave empty for public topics": "可选访问令牌；公开主题请留空",
    "SMTP Notification": "SMTP 邮件通知",
    "Send notifications through an SMTP email server": "通过 SMTP 邮件服务器发送通知",
    "SMTP Host": "SMTP 服务器",
    "SMTP server address (e.g. smtp.qq.com)": "SMTP 服务器地址（例如 smtp.qq.com）",
    "SMTP Port": "SMTP 端口",
    "SMTP server port (587 or 465)": "SMTP 服务器端口（587 或 465）",
    "SMTP Username": "SMTP 用户名",
    "Username for SMTP authentication (your own email address)": "用于 SMTP 验证的用户名（填写自己的邮箱地址）",
    "SMTP Password": "SMTP 密码",
    "Get an authorization code from your email settings": "在邮箱设置中获取的授权码",
    "SMTP Use TLS": "启用 SMTP TLS",
    "Enable TLS encryption (STARTTLS for 587, SMTPS for 465)": (
        "启用 TLS 加密（587 使用 STARTTLS，465 使用 SMTPS）"
    ),
    "SMTP Default Sender": "默认发件人",
    "Sender email address": "发件人邮箱地址",
    "SMTP Default Recipient": "默认收件人",
    "Recipient email address(es), comma-separated": "收件人邮箱地址（多个地址用逗号分隔）",
    "QQ Desktop Notification (Not Reliable)": "QQ 桌面通知（不稳定）",
    "Requires the local QQ client window to be open and running": "需要本地 QQ 客户端窗口已打开并运行",
    "QQ Desktop Nickname": "QQ 接收人昵称",
    "Exact QQ contact nickname": "QQ 联系人的完整昵称",
    "WeChat Desktop Notification (Not Reliable)": "微信桌面通知（不稳定）",
    "Requires the local WeChat client window to be open and running": "需要本地微信客户端窗口已打开并运行",
    "WeChat Desktop Nickname": "微信接收人昵称",
    "Exact WeChat contact nickname": "微信联系人的完整昵称",
    # Stored enum values and choice labels shown in dropdowns.
    "App Default": "应用默认",
    "Save": "保存",
    "Do Not Save": "不保存",
    "active": "正常",
    "passive": "被动",
    "timeSensitive": "时效性",
    "critical": "紧急",
}

_TEXT_BY_CONTEXT = {
    "SettingTab": _SETTING_TAB_ZH,
    "ConfigCard": _CONFIG_CARD_ZH,
    "LinksBar": _LINKS_BAR_ZH,
    "app": _APP_ZH,
}

#: ok-script's connection popover renders every interaction method as a card:
#: ``_t("SelectInteractionListView", name)`` is split on " - " into a title and
#: a description.  Project-owned backends are not in ok-script's catalog, so
#: their short label lives here.
_INTERACTION_LABELS = {
    "CursorSyncBackground": (
        "CursorSyncBackground - 后台，实验性，兼容性待确认",
        "CursorSyncBackground - Background, experimental, compatibility unconfirmed",
    ),
}


def _interaction_label(source_text):
    """Return the ``title - description`` card label for a project interaction."""
    label = _INTERACTION_LABELS.get(source_text)
    if label is None:
        return None
    return label[0] if uses_simplified_chinese_ui() else label[1]


class _AppUiTranslator(QTranslator):
    """Translate ok-script shell strings and the project interaction cards."""

    def translate(self, context, sourceText, disambiguation=None, n=-1):
        if context == "SelectInteractionListView":
            return _interaction_label(sourceText)
        if not uses_simplified_chinese_ui():
            return None
        text = _TEXT_BY_CONTEXT.get(context, {}).get(sourceText)
        return text if text and text != sourceText else None

    def isEmpty(self) -> bool:
        return False


_ui_translator: _AppUiTranslator | None = None
_ui_translator_app = None


def install_app_ui_i18n():
    """Install the settings translator once for the current QApplication."""
    global _ui_translator, _ui_translator_app
    app = QCoreApplication.instance()
    if app is None:
        return None
    if _ui_translator is not None and _ui_translator_app is app:
        return _ui_translator
    translator = _AppUiTranslator(app)
    app.installTranslator(translator)
    _ui_translator = translator
    _ui_translator_app = app
    return translator
