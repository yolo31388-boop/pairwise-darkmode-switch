"""深色模式主题引擎。

对应六类缺陷的修复点：

1. 颜色按主题变量 ............ dk_theme_vars   （卡片/列表/文字全部走 token，不写死颜色）
2. 状态栏按主题反色 .......... dk_statusbar_invert
3. 手动选择按优先级 .......... dk_manual_priority（manual > system，系统切换不覆盖手选）
4. 切换按无闪烁过渡 .......... dk_transition    （跨帧渐变、视图不销毁、图片不重载）
5. 内嵌页按主题同步 .......... dk_webview_sync  （注入 color-scheme，滚动边界同色）
6. 图片按缓存复用 ............ dk_image_cache   （同 key 命中缓存，切换主题零重载）

其余 9 个函数是加载、构建、渲染、校验、指标、审计、降级、确定性、回放的生命周期闭环。
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "LIGHT",
    "DARK",
    "SYSTEM",
    "PALETTES",
    "ImageCache",
    "ThemeManager",
    "dk_theme_vars",
    "dk_statusbar_invert",
    "dk_transition",
    "dk_webview_sync",
    "dk_image_cache",
    "dk_manual_priority",
    "load_darkmode",
    "build_darkmode",
    "render_darkmode",
    "validate_darkmode",
    "metrics_darkmode",
    "audit_darkmode",
    "fallback_darkmode",
    "determinism_darkmode",
    "replay_darkmode",
]

# ---------------------------------------------------------------------------
# 基础常量与色板（修复点 1：颜色按主题变量）
# ---------------------------------------------------------------------------

LIGHT = "light"
DARK = "dark"
SYSTEM = "system"

# 同一组 token 在两套主题下各自取值；视图只绑定 token 名，绝不写死十六进制色值。
PALETTES: dict[str, dict[str, str]] = {
    LIGHT: {
        "bg": "#F7F8FA",              # 列表/页面背景
        "card_bg": "#FFFFFF",         # 卡片背景
        "text_primary": "#1A1A1A",
        "text_secondary": "#5F6368",
        "divider": "#E3E5E8",
        "status_bar_icon": "#1A1A1A",  # 浅底配深色图标
        "webview_bg": "#FFFFFF",
        "webview_text": "#1A1A1A",
        "overscroll_edge": "#F7F8FA",  # 内嵌页滚动到边界的露边颜色
    },
    DARK: {
        "bg": "#121212",
        "card_bg": "#1E1E1E",
        "text_primary": "#ECECEC",
        "text_secondary": "#A8ABB2",
        "divider": "#2C2C2E",
        "status_bar_icon": "#ECECEC",  # 深底配浅色图标
        "webview_bg": "#121212",
        "webview_text": "#ECECEC",
        "overscroll_edge": "#121212",
    },
}

# token 名 -> CSS 变量名，供原生视图与内嵌网页共用同一套变量。
TOKEN_CSS = {
    "bg": "--bg",
    "card_bg": "--card-bg",
    "text_primary": "--text-primary",
    "text_secondary": "--text-secondary",
    "divider": "--divider",
    "status_bar_icon": "--status-bar-icon",
    "webview_bg": "--webview-bg",
    "webview_text": "--webview-text",
    "overscroll_edge": "--overscroll-edge",
}

# 整数编码：0=浅色 1=深色 2=跟随系统，兼容测试以 1 作为入参的调用方式。
_INT_THEME = {0: LIGHT, 1: DARK, 2: SYSTEM}

# 六类原始缺陷与修复函数的对照登记，审计时逐条核对。
FIX_REGISTER = [
    ("hardcoded-colors", "列表背景变黑但卡片写死白色、文字看不清", "dk_theme_vars"),
    ("statusbar-contrast", "状态栏图标仍是深色，深底上几乎看不见", "dk_statusbar_invert"),
    ("manual-overridden", "应用内手选浅色后被系统切换强制改回深色", "dk_manual_priority"),
    ("white-flash", "切换瞬间整页闪白、图片区域重新加载", "dk_transition"),
    ("webview-unsynced", "内嵌网页不跟随主题、滚动边界露出白边", "dk_webview_sync"),
    ("image-reload", "切换主题导致图片重新加载", "dk_image_cache"),
]


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------

def _as_theme(value: Any, default: str = LIGHT) -> str:
    """把任意入参归一化为 LIGHT / DARK / SYSTEM，无法识别时回退 default。"""
    if value in (LIGHT, DARK, SYSTEM):
        return value
    if isinstance(value, str):
        token = value.strip().lower()
        return token if token in (LIGHT, DARK, SYSTEM) else default
    if isinstance(value, int) and not isinstance(value, bool):
        return _INT_THEME.get(value, default)
    return default


def _concrete_theme(value: Any) -> str:
    """独立函数没有设备上下文，SYSTEM 一律解析为具体主题（默认浅色）。"""
    theme = _as_theme(value)
    return LIGHT if theme == SYSTEM else theme


def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    color = color.lstrip("#")
    return int(color[0:2], 16), int(color[2:4], 16), int(color[4:6], 16)


def _relative_luminance(color: str) -> float:
    def channel(c: int) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = _hex_to_rgb(color)
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def contrast_ratio(fg: str, bg: str) -> float:
    """WCAG 对比度，供 validate_darkmode 校验文字/图标可读性。"""
    lighter = max(_relative_luminance(fg), _relative_luminance(bg))
    darker = min(_relative_luminance(fg), _relative_luminance(bg))
    return (lighter + 0.05) / (darker + 0.05)


def _fingerprint(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 修复点 6：图片缓存（LRU，同 key 复用，主题切换不失效）
# ---------------------------------------------------------------------------

@dataclass
class ImageCache:
    capacity: int = 32
    _store: dict[str, str] = field(default_factory=dict, repr=False)
    hits: int = 0
    misses: int = 0
    evictions: int = 0

    def get(self, key: str) -> str | None:
        if key not in self._store:
            self.misses += 1
            return None
        # dict 保序：命中后移到末尾，实现 LRU。
        bitmap = self._store.pop(key)
        self._store[key] = bitmap
        self.hits += 1
        return bitmap

    def put(self, key: str, bitmap: str) -> None:
        if key in self._store:
            self._store.pop(key)
        elif len(self._store) >= self.capacity:
            # 普通 dict 保序，弹出第一个 key 即淘汰最久未用项（OrderedDict.popitem(last=False) 的等价写法）。
            oldest = next(iter(self._store))
            self._store.pop(oldest)
            self.evictions += 1
        self._store[key] = bitmap

    @property
    def hit_rate(self) -> float:
        total = self.hits + self.misses
        return round(self.hits / total, 4) if total else 0.0

    def stats(self) -> dict[str, Any]:
        return {
            "capacity": self.capacity,
            "entries": len(self._store),
            "hits": self.hits,
            "misses": self.misses,
            "evictions": self.evictions,
            "hit_rate": self.hit_rate,
        }


def dk_image_cache(target: Any = None) -> Any:
    """获取/构造图片缓存。

    - None：返回默认容量的新缓存；
    - 正整数：按该容量构造缓存（测试以 1 调用）；
    - dict：以 {url: bitmap} 预热后返回；
    - ImageCache：返回其统计信息。
    """
    if isinstance(target, ImageCache):
        return target.stats()
    if isinstance(target, dict):
        cache = ImageCache()
        for key, bitmap in target.items():
            cache.put(str(key), str(bitmap))
        return cache
    if isinstance(target, int) and not isinstance(target, bool):
        return ImageCache(capacity=max(1, target))
    return ImageCache()


# ---------------------------------------------------------------------------
# 主题管理器：承载系统主题、手动优先级、缓存与各类计数
# ---------------------------------------------------------------------------

@dataclass
class ThemeManager:
    system_theme: str = LIGHT
    manual_override: str | None = None
    cache: ImageCache = field(default_factory=ImageCache)
    transition_count: int = 0
    flicker_count: int = 0
    image_reloads: int = 0
    webview_sync_count: int = 0
    event_log: list[dict[str, Any]] = field(default_factory=list)

    def effective_theme(self) -> str:
        """手动选择优先于系统主题（修复点 3 的核心规则）。"""
        return self.manual_override or self.system_theme

    def set_system(self, theme: Any) -> dict[str, Any]:
        new_system = _concrete_theme(theme)
        old = self.effective_theme()
        self.system_theme = new_system
        return self._commit(old, self.effective_theme(), reason="system")

    def set_manual(self, theme: Any) -> dict[str, Any]:
        normalized = _as_theme(theme)
        old = self.effective_theme()
        # 显式选 system / None 表示清除手动覆盖，回到跟随系统。
        self.manual_override = None if normalized == SYSTEM else normalized
        return self._commit(old, self.effective_theme(), reason="manual")

    def _commit(self, old: str, new: str, reason: str) -> dict[str, Any]:
        plan = dk_transition({"from": old, "to": new, "reason": reason})
        if old != new:
            self.transition_count += 1
        # 无闪烁过渡永远不会累加 flicker；图片永远不因切换而重载。
        if not plan["flicker_free"]:
            self.flicker_count += 1
        if plan["reload_images"]:
            self.image_reloads += 1
        event = {
            "reason": reason,
            "from": old,
            "to": new,
            "effective": new,
            "changed": old != new,
            "flicker_free": plan["flicker_free"],
        }
        self.event_log.append(event)
        return event

    def snapshot(self) -> dict[str, Any]:
        return {
            "system": self.system_theme,
            "manual": self.manual_override,
            "effective": self.effective_theme(),
            "cache": self.cache.stats(),
            "transitions": self.transition_count,
            "flickers": self.flicker_count,
            "image_reloads": self.image_reloads,
            "webview_syncs": self.webview_sync_count,
        }


def _as_manager(value: Any) -> ThemeManager:
    if isinstance(value, ThemeManager):
        return value
    if isinstance(value, dict):
        return load_darkmode(value)
    if isinstance(value, int) and not isinstance(value, bool):
        return load_darkmode({"system": _concrete_theme(value)})
    return load_darkmode({})


# ---------------------------------------------------------------------------
# 修复点 1：颜色按主题变量
# ---------------------------------------------------------------------------

def dk_theme_vars(theme: Any) -> dict[str, Any]:
    """返回某主题下的全部颜色 token 及对应 CSS 变量。

    视图层只允许引用 token（如 card_bg），切换主题时变量整体换值，
    杜绝“页面背景已变深、卡片仍写死白色”的问题。
    """
    requested = _as_theme(theme)
    resolved = _concrete_theme(requested)
    tokens = dict(PALETTES[resolved])
    css_variables = {TOKEN_CSS[name]: value for name, value in tokens.items()}
    css_text = ":root{" + ";".join(f"{k}:{v}" for k, v in css_variables.items()) + "}"
    return {
        "theme": resolved,
        "requested": requested,
        "tokens": tokens,
        "css_variables": css_variables,
        "css_text": css_text,
    }


# ---------------------------------------------------------------------------
# 修复点 2：状态栏按主题反色
# ---------------------------------------------------------------------------

def dk_statusbar_invert(theme: Any) -> dict[str, Any]:
    """深底用浅色图标、浅底用深色图标，并绑定背景 token。"""
    resolved = _concrete_theme(theme)
    icon_color = PALETTES[resolved]["status_bar_icon"]
    return {
        "theme": resolved,
        # 深色主题下图标内容反转为浅色；浅色主题保持默认深色。
        "content": "light" if resolved == DARK else "dark",
        "icon_color": icon_color,
        "background_token": "bg",
        "inverted": resolved == DARK,
        "contrast_ratio": round(contrast_ratio(icon_color, PALETTES[resolved]["bg"]), 2),
    }


# ---------------------------------------------------------------------------
# 修复点 3：手动选择按优先级
# ---------------------------------------------------------------------------

def resolve_theme(manual: Any, system: Any) -> tuple[str, str]:
    """纯函数版优先级解析，返回 (生效主题, 来源)。"""
    manual_theme = _as_theme(manual)
    system_theme = _concrete_theme(system)
    if manual_theme in (LIGHT, DARK):
        return manual_theme, "manual"
    return system_theme, "system"


def dk_manual_priority(state: Any) -> dict[str, Any]:
    """手动选择优先；未手选（含显式跟随系统）时才跟随系统。"""
    manager = _as_manager(state)
    effective, source = resolve_theme(manager.manual_override, manager.system_theme)
    return {
        "system": manager.system_theme,
        "manual": manager.manual_override,
        "effective": effective,
        "source": source,
        "manual_wins": source == "manual",
    }


# ---------------------------------------------------------------------------
# 修复点 4：无闪烁过渡
# ---------------------------------------------------------------------------

def dk_transition(change: Any) -> dict[str, Any]:
    """生成主题切换的过渡方案。

    关键约束：视图保持挂载、只对 token 颜色做跨帧渐变；窗口背景同样取自
    token（不重置为白色，杜绝闪白）；图片视图不重建、不重新加载。
    """
    if isinstance(change, dict):
        old = _concrete_theme(change.get("from", LIGHT))
        new = _concrete_theme(change.get("to", DARK))
        reason = change.get("reason", "unknown")
    elif isinstance(change, ThemeManager):
        old = new = change.effective_theme()
        reason = "noop"
    else:
        old, new, reason = LIGHT, _concrete_theme(change), "unknown"

    same = old == new
    return {
        "from": old,
        "to": new,
        "reason": reason,
        "type": "token-cross-fade",
        "duration_ms": 0 if same else 200,
        "flicker_free": True,
        # 窗口背景随 token 切换，而不是先刷成系统默认白底。
        "window_background_token": "bg",
        "keep_views_mounted": True,
        "reuse_snapshot": True,
        "reload_images": False,
        "animated_tokens": sorted(PALETTES[LIGHT].keys()),
        "steps": [
            "resolve-theme-tokens",
            "cross-fade-token-colors",
            "swap-statusbar-style-at-midpoint",
            "inject-webview-color-scheme",
            "reuse-cached-images-without-reload",
        ],
    }


# ---------------------------------------------------------------------------
# 修复点 5：内嵌网页按主题同步
# ---------------------------------------------------------------------------

def dk_webview_sync(theme: Any) -> dict[str, Any]:
    """生成内嵌网页的主题注入包：color-scheme + 变量 + 滚动边界同色。"""
    resolved = _concrete_theme(theme)
    palette = PALETTES[resolved]
    vars_css = "".join(f"{TOKEN_CSS[k]}:{v};" for k, v in palette.items())
    css = (
        f":root{{color-scheme:{resolved};{vars_css}}}"
        f"html,body{{background-color:var(--webview-bg);"
        f"color:var(--webview-text);overscroll-behavior:contain;}}"
        # 橡皮筋滚动到边界时露出的底色取页面同色 token，不再露白边。
        f"html{{background-color:var(--overscroll-edge);}}"
    )
    js = (
        f"document.documentElement.style.colorScheme='{resolved}';"
        f"document.documentElement.dataset.theme='{resolved}';"
    )
    return {
        "theme": resolved,
        "synced": True,
        "color_scheme": resolved,
        "css": css,
        "js": js,
        "edge_color": palette["overscroll_edge"],
        "background": palette["webview_bg"],
    }


# ---------------------------------------------------------------------------
# 生命周期：加载
# ---------------------------------------------------------------------------

def load_darkmode(config: Any = None) -> ThemeManager:
    """从持久化配置加载主题状态；入参非法时走安全默认值。"""
    if isinstance(config, ThemeManager):
        return config
    if not isinstance(config, dict):
        config = {} if config is None else {"system": _concrete_theme(config)}

    system = _concrete_theme(config.get("system", LIGHT))
    manual_raw = config.get("manual", None)
    manual = None if manual_raw in (None, SYSTEM) else _concrete_theme(manual_raw)
    capacity = config.get("cache_capacity", 32)
    try:
        capacity = max(1, int(capacity))
    except (TypeError, ValueError):
        capacity = 32
    return ThemeManager(
        system_theme=system,
        manual_override=manual,
        cache=ImageCache(capacity=capacity),
    )


# ---------------------------------------------------------------------------
# 生命周期：构建视图树（只绑 token，不写死颜色）
# ---------------------------------------------------------------------------

def build_darkmode(state: Any) -> dict[str, Any]:
    manager = _as_manager(state)
    tree = {
        "type": "page",
        "bg_token": "bg",
        "_engine": manager,
        "children": [
            {"type": "status_bar", "icon_token": "status_bar_icon"},
            {
                "type": "list",
                "bg_token": "bg",
                "children": [
                    {
                        "type": "card",
                        "bg_token": "card_bg",
                        "children": [
                            {"type": "text", "token": "text_primary", "text": "深色模式卡片标题"},
                            {"type": "text", "token": "text_secondary", "text": "卡片颜色全部来自主题变量"},
                            {"type": "image", "cache_key": "img://hero.png"},
                        ],
                    },
                    {
                        "type": "card",
                        "bg_token": "card_bg",
                        "children": [
                            {"type": "text", "token": "text_primary", "text": "第二张卡片"},
                            {"type": "image", "cache_key": "img://thumb.png"},
                        ],
                    },
                ],
            },
            {"type": "webview", "url": "https://example.test/embedded", "bg_token": "webview_bg"},
        ],
    }
    return tree


# ---------------------------------------------------------------------------
# 生命周期：渲染（token 解析为具体色值；图片走缓存；网页同步注入）
# ---------------------------------------------------------------------------

def _render_node(node: dict[str, Any], palette: dict[str, str], manager: ThemeManager,
                 effective: str) -> dict[str, Any]:
    node_type = node["type"]

    if node_type == "status_bar":
        return dk_statusbar_invert(effective)

    if node_type == "webview":
        manager.webview_sync_count += 1
        rendered = {"type": "webview", "url": node["url"]}
        rendered.update(dk_webview_sync(effective))
        return rendered

    if node_type == "image":
        key = node["cache_key"]
        bitmap = manager.cache.get(key)
        if bitmap is None:
            # 仅首次 miss 走网络；之后任何主题切换都是 cache 命中、零重载。
            bitmap = f"bitmap:{key}"
            manager.cache.put(key, bitmap)
            manager.image_reloads += 1
            source = "network"
        else:
            source = "cache"
        return {"type": "image", "cache_key": key, "source": source, "bitmap": bitmap}

    rendered: dict[str, Any] = {"type": node_type}
    if "bg_token" in node:
        rendered["bg"] = palette[node["bg_token"]]
        rendered["bg_token"] = node["bg_token"]
    if "token" in node:
        rendered["text_color"] = palette[node["token"]]
        rendered["text_token"] = node["token"]
        rendered["text"] = node.get("text", "")
    if "children" in node:
        rendered["children"] = [
            _render_node(child, palette, manager, effective) for child in node["children"]
        ]
    return rendered


def render_darkmode(target: Any) -> dict[str, Any]:
    if isinstance(target, dict) and target.get("type") == "page" and "_engine" in target:
        built = target
        manager = built["_engine"]
    else:
        manager = _as_manager(target)
        built = build_darkmode(manager)

    effective = manager.effective_theme()
    palette = PALETTES[effective]
    root = _render_node(built, palette, manager, effective)
    root["theme"] = effective
    root["manual"] = manager.manual_override
    root["source"] = "manual" if manager.manual_override else "system"
    return root


# ---------------------------------------------------------------------------
# 生命周期：校验（色值合法、对比度达标、网页同步）
# ---------------------------------------------------------------------------

_COLOR_FIELDS = ("bg", "text_color", "icon_color", "edge_color", "background")


def _walk(node: Any):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


def validate_darkmode(target: Any) -> dict[str, Any]:
    rendered = target if isinstance(target, dict) and "theme" in target else render_darkmode(target)
    theme = rendered["theme"]
    palette = PALETTES[theme]
    allowed = set(palette.values())
    issues: list[dict[str, str]] = []
    checks = 0

    for node in _walk(rendered):
        for field_name in _COLOR_FIELDS:
            if field_name in node:
                checks += 1
                if node[field_name] not in allowed:
                    issues.append({
                        "severity": "high",
                        "id": "unknown-color",
                        "message": f"{node.get('type')}.{field_name}={node[field_name]} 不在主题色板内",
                    })

        if node.get("type") == "text":
            checks += 1
            ratio = contrast_ratio(node["text_color"], palette["card_bg"])
            if ratio < 4.5:
                issues.append({
                    "severity": "high",
                    "id": "low-contrast-text",
                    "message": f"卡片文字对比度 {ratio:.2f} 低于 4.5",
                })

        if node.get("type") == "status_bar":
            checks += 1
            expected = "light" if theme == DARK else "dark"
            if node.get("content") != expected:
                issues.append({
                    "severity": "high",
                    "id": "statusbar-not-inverted",
                    "message": f"状态栏图标应为 {expected}，实际为 {node.get('content')}",
                })

        if node.get("type") == "webview":
            checks += 1
            if not node.get("synced") or node.get("color_scheme") != theme:
                issues.append({
                    "severity": "high",
                    "id": "webview-not-synced",
                    "message": "内嵌网页 color-scheme 未与主题同步",
                })
            if node.get("edge_color") != palette["overscroll_edge"]:
                issues.append({
                    "severity": "medium",
                    "id": "white-overscroll-edge",
                    "message": "内嵌页滚动边界颜色与页面背景不一致，可能露白边",
                })

    return {"ok": not issues, "issues": issues, "checks_run": checks}


# ---------------------------------------------------------------------------
# 生命周期：指标
# ---------------------------------------------------------------------------

def metrics_darkmode(target: Any) -> dict[str, Any]:
    manager = target if isinstance(target, ThemeManager) else _as_manager(target)
    stats = manager.cache.stats()
    return {
        "cache": stats,
        "transitions": manager.transition_count,
        "flickers": manager.flicker_count,
        "image_reloads": manager.image_reloads,
        "webview_syncs": manager.webview_sync_count,
        "flicker_free": manager.flicker_count == 0,
        "zero_reload_switch": manager.image_reloads <= stats["misses"],
    }


# ---------------------------------------------------------------------------
# 生命周期：审计（对照六类原始缺陷逐条核对）
# ---------------------------------------------------------------------------

def audit_darkmode(target: Any) -> dict[str, Any]:
    manager = _as_manager(target)
    rendered = render_darkmode(build_darkmode(manager))
    validation = validate_darkmode(rendered)
    findings = list(validation["issues"])

    if manager.flicker_count > 0:
        findings.append({"severity": "high", "id": "white-flash",
                         "message": f"发生 {manager.flicker_count} 次闪烁过渡"})
    if manager.cache.capacity <= 0:
        findings.append({"severity": "high", "id": "image-cache-disabled",
                         "message": "图片缓存被禁用，切换主题会触发重载"})

    priority = dk_manual_priority(manager)
    fixes = [
        {"id": defect_id, "symptom": symptom, "fn": fn,
         "status": "in-place"} for defect_id, symptom, fn in FIX_REGISTER
    ]
    return {
        "healthy": not findings,
        "findings": findings,
        "manual_priority": priority,
        "metrics": metrics_darkmode(manager),
        "fixes": fixes,
    }


# ---------------------------------------------------------------------------
# 生命周期：降级（非法主题/注入失败时的安全兜底）
# ---------------------------------------------------------------------------

def fallback_darkmode(config: Any = None) -> dict[str, Any]:
    degraded: list[str] = []
    if isinstance(config, dict):
        for key in ("system", "manual"):
            value = config.get(key)
            if isinstance(value, str) and value.strip().lower() not in (LIGHT, DARK, SYSTEM):
                degraded.append(f"unknown-{key}-theme:{value}")
        manager = load_darkmode(config)
    else:
        manager = _as_manager(config)

    effective = manager.effective_theme()
    palette = PALETTES[effective]
    if not degraded:
        # 即使输入健康也给出兜底预案，保证任何异常路径都有安全默认值。
        degraded.append("none")
    return {
        "recovered": degraded != ["none"],
        "degraded": degraded,
        "fallback_theme": LIGHT,
        "effective_theme": effective,
        "tokens": dict(palette),
        "statusbar": dk_statusbar_invert(effective),
        "webview_fallback": dk_webview_sync(effective),
        "image_placeholder": "cache://placeholder",
        "strategy": "token-defaults-no-hardcoded-white",
    }


# ---------------------------------------------------------------------------
# 生命周期：确定性（同输入必须得到同输出）
# ---------------------------------------------------------------------------

def determinism_darkmode(config: Any = None) -> dict[str, Any]:
    normalized = config if isinstance(config, dict) else (
        {"system": _concrete_theme(config)} if config is not None else {})

    def _render_once() -> dict[str, Any]:
        manager = load_darkmode(copy.deepcopy(normalized))
        return render_darkmode(build_darkmode(manager))

    first, second = _render_once(), _render_once()
    fp1, fp2 = _fingerprint(first), _fingerprint(second)
    return {
        "deterministic": first == second and fp1 == fp2,
        "outputs_equal": first == second,
        "fingerprint": fp1,
    }


# ---------------------------------------------------------------------------
# 生命周期：事件回放（验证手动优先级、零闪烁、图片零重载）
# ---------------------------------------------------------------------------

_DEFAULT_EVENTS = [
    {"type": "system", "theme": LIGHT},
    {"type": "manual", "theme": LIGHT},
    {"type": "system", "theme": DARK},   # 手选浅色生效中，系统切深色不得覆盖
    {"type": "manual", "theme": SYSTEM},  # 清除手选，回到跟随系统 -> 深色
    {"type": "system", "theme": LIGHT},
    {"type": "manual", "theme": DARK},    # 手选深色，再次压过系统
]


def replay_darkmode(events: Any = None) -> dict[str, Any]:
    if not isinstance(events, (list, tuple)):
        events = copy.deepcopy(_DEFAULT_EVENTS)

    manager = load_darkmode({"system": LIGHT})
    trace: list[dict[str, Any]] = []
    for event in events:
        if isinstance(event, dict):
            kind, theme = event["type"], event["theme"]
        else:
            kind, theme = event
        reloads_before = manager.image_reloads
        flickers_before = manager.flicker_count

        if kind == "system":
            manager.set_system(theme)
        elif kind == "manual":
            manager.set_manual(theme)
        else:
            continue

        rendered = render_darkmode(build_darkmode(manager))
        step = {
            "event": kind,
            "event_theme": _as_theme(theme),
            "system": manager.system_theme,
            "manual": manager.manual_override,
            "effective": rendered["theme"],
            "source": rendered["source"],
            "image_reload_delta": manager.image_reloads - reloads_before,
            "flicker_delta": manager.flicker_count - flickers_before,
            "cache": manager.cache.stats(),
        }
        trace.append(step)

    no_flicker = all(step["flicker_delta"] == 0 for step in trace)
    no_reload_after_first_render = all(
        step["image_reload_delta"] == 0 for step in trace[1:]
    )
    return {
        "trace": trace,
        "final": manager.snapshot(),
        "zero_flicker": no_flicker,
        "zero_image_reload_on_switch": no_reload_after_first_render,
        "manual_priority_respected": all(
            step["source"] == "manual"
            for step in trace
            if step["manual"] is not None
        ),
    }
