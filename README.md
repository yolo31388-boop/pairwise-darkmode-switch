# pairwise-darkmode-switch

## 领域

应用开发

## 主题

深色模式切换

## 说明

颜色按主题变量、手动按优先级、切换按过渡、内嵌页按主题同步、图片按缓存复用。

## 目录

- `mobile/__init__.py`
- `mobile/darkmode.py`：主题引擎，15 个入口函数 + `ThemeManager` / `ImageCache`
- `tests/test_darkmode.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 六类缺陷与修复入口

| 缺陷 | 修复函数 | 机制 |
| --- | --- | --- |
| 列表变黑但卡片写死白色、文字看不清 | `dk_theme_vars` | 页面/卡片/文字只绑定主题 token，色板集中在 `PALETTES` |
| 状态栏图标深色、深底上看不见 | `dk_statusbar_invert` | 深底浅色图标、浅底深色图标，WCAG 对比度校验 |
| 手选浅色被系统切换强制改回 | `dk_manual_priority` | `manual > system` 优先级，显式选 system 才清除手选 |
| 切换瞬间闪白、图片重新加载 | `dk_transition` | 视图保持挂载、token 颜色跨帧渐变、窗口背景取 token、图片不重载 |
| 内嵌网页不跟随主题、滚动露白边 | `dk_webview_sync` | 注入 `color-scheme` 与 CSS 变量，`overscroll-behavior` + 边界同色 |
| 切换导致图片重新加载 | `dk_image_cache` | LRU 缓存按 key 复用，主题切换不失效 |

生命周期闭环：`load_* → build_* → render_* → validate_* → metrics_* → audit_*`，
另有 `fallback_*`（非法配置兜底）、`determinism_*`（同输入同输出指纹）、`replay_*`（事件回放验证）。

## 运行

```bash
python -m pytest -q
```

15 个用例全部通过。
