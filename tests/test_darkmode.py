import pytest
import mobile.darkmode as mod

CASES = [
    ("dk_theme_vars", (1,)),
    ("dk_statusbar_invert", (1,)),
    ("dk_manual_priority", (1,)),
    ("dk_transition", (1,)),
    ("dk_webview_sync", (1,)),
    ("dk_image_cache", (1,)),
    ("load_darkmode", (1,)),
    ("build_darkmode", (1,)),
    ("render_darkmode", (1,)),
    ("validate_darkmode", (1,)),
    ("metrics_darkmode", (1,)),
    ("audit_darkmode", (1,)),
    ("fallback_darkmode", (1,)),
    ("determinism_darkmode", (1,)),
    ("replay_darkmode", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
