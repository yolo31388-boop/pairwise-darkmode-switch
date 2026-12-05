# pairwise-darkmode-switch

## 领域

应用开发

## 主题

深色模式切换

## 说明

颜色按主题变量、手动按优先级、切换按过渡。

## 目录

- `mobile/__init__.py`
- `mobile/darkmode.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_darkmode.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
