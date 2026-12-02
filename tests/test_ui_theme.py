from pathlib import Path
import re
import tomllib

from src.qa_analyst.ui.navigation import _THEME_CSS


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _theme_variables() -> dict[str, str]:
    root = _THEME_CSS.split(":root {", 1)[1].split("}", 1)[0]
    return dict(re.findall(r"(--[\w-]+):\s*(#[0-9a-fA-F]{6})", root))


def _luminance(color: str) -> float:
    channels = [int(color[index:index + 2], 16) / 255 for index in (1, 3, 5)]
    linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4 for value in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(first: str, second: str) -> float:
    lighter, darker = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def test_streamlit_theme_forces_light_base_and_readable_text_palette():
    config = tomllib.loads((PROJECT_ROOT / ".streamlit" / "config.toml").read_text())
    assert config["theme"]["base"] == "light"
    assert config["theme"]["backgroundColor"] == "#f4f7fa"
    variables = _theme_variables()

    pairs = (
        (variables["--qa-ink"], variables["--qa-canvas"]),
        (variables["--qa-muted"], variables["--qa-surface"]),
        ("#ffffff", variables["--qa-navy"]),
        ("#ffffff", variables["--qa-accent"]),
        (variables["--qa-info-ink"], variables["--qa-info-bg"]),
        (variables["--qa-warning-ink"], variables["--qa-warning-bg"]),
        (variables["--qa-error-ink"], variables["--qa-error-bg"]),
        (variables["--qa-success-ink"], variables["--qa-success-bg"]),
        ("#ffffff", variables["--qa-navy-hover"]),
        ("#ffffff", variables["--qa-accent-hover"]),
        ("#526579", "#e4e9ef"),
        (variables["--qa-navy"], "#eaf1f6"),
        ("#dbe7f1", variables["--qa-navy"]),
    )
    assert all(_contrast(foreground, background) >= 4.5 for foreground, background in pairs)


def test_shared_styles_cover_alerts_expanders_uploaders_widgets_and_interaction_states():
    for kind in ("Info", "Warning", "Error", "Success"):
        assert f'[data-testid="stAlertContent{kind}"]' in _THEME_CSS
    assert '[data-testid="stExpanderDetails"]' in _THEME_CSS
    assert '[data-testid="stFileUploaderDropzone"]' in _THEME_CSS
    assert '[data-testid="stDataFrame"]' in _THEME_CSS
    assert '[data-testid="stSelectbox"]' in _THEME_CSS
    assert 'button[kind="secondary"]:hover' in _THEME_CSS
    assert 'button:disabled' in _THEME_CSS
    assert '[aria-current="page"]' in _THEME_CSS
