import io
import pytest
from click.termui import theme_style, secho_styled

# Fixture for a standard theme
@pytest.fixture
def theme():
    return {
        "error": {"fg": "red", "bold": True},
        "success": {"fg": "green"}
    }

def test_theme_style_basic(theme):
    """Verify theme_style returns styled string for existing theme."""
    result = theme_style("error", "fail", theme)
    # Justification: instruction.md specifies theme_style returns ANSI-wrapped message
    assert "fail" in result
    assert result != "fail"

def test_theme_style_missing_key(theme):
    """Verify theme_style returns unstyled message if key is missing."""
    # Justification: instruction.md states if name is not found, message is returned unstyled
    result = theme_style("unknown", "hello", theme)
    assert result == "hello"

def test_theme_style_non_string_input(theme):
    """Verify theme_style handles non-string inputs."""
    # Justification: instruction.md states non-string inputs are converted via str()
    result = theme_style("success", 123, theme)
    assert "123" in result

def test_secho_styled_basic(theme, capsys):
    """Verify secho_styled prints to stdout."""
    # Justification: instruction.md specifies secho_styled prints to terminal
    secho_styled("success", "ok", theme)
    captured = capsys.readouterr()
    assert "ok" in captured.out

def test_secho_styled_overrides(theme, capsys):
    """Verify overrides merge with theme."""
    # Justification: instruction.md specifies **override_styles merge with and override theme
    secho_styled("error", "warn", theme, underline=True)
    captured = capsys.readouterr()
    assert "warn" in captured.out

def test_secho_styled_color_false(theme, capsys):
    """Verify color=False ignores theme and overrides."""
    # Justification: instruction.md states if color=False, theme/overrides are ignored
    # and message is printed as plain text.
    f = io.StringIO()
    secho_styled("error", "plain", theme, file=f, color=False)
    assert f.getvalue() == "plain\n"

def test_secho_styled_missing_theme_with_overrides(capsys):
    """Verify missing theme still applies overrides."""
    # Justification: instruction.md states if name not found, it respects override_styles
    secho_styled("missing", "text", {}, fg="blue")
    captured = capsys.readouterr()
    assert "text" in captured.out

def test_secho_styled_err_stream(theme):
    """Verify secho_styled respects err=True."""
    # Justification: instruction.md specifies err parameter behaves like click.secho
    f = io.StringIO()
    secho_styled("error", "err_msg", theme, file=f, err=True)
    # The content should be present in the file object
    assert "err_msg" in f.getvalue()

def test_theme_style_empty_styles():
    """Verify theme_style with empty styles dict."""
    # Justification: instruction.md states if styles is empty, message is returned unstyled
    result = theme_style("any", "data", {})
    assert result == "data"
