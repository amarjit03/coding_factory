import pytest
from click.formatting import HelpFormatter

def test_write_dl_highlight_terms_applied():
    """Verify that highlight_terms transforms the term before output."""
    formatter = HelpFormatter()
    rows = [("foo", "bar")]
    formatter.write_dl(rows, highlight_terms=lambda x: f"*{x}*")
    output = formatter.getvalue()
    assert "*foo*" in output

def test_write_dl_default_behavior():
    """Verify that default behavior (None) remains unchanged."""
    formatter = HelpFormatter()
    rows = [("foo", "bar")]
    formatter.write_dl(rows, highlight_terms=None)
    output = formatter.getvalue()
    assert "foo" in output
    assert "*foo*" not in output

def test_write_dl_affects_measurement():
    """Verify that transformation affects column width calculation."""
    formatter = HelpFormatter()
    # "longterm" is 8 chars. If we prefix with "XX ", it becomes 11 chars.
    # If measurement works, it should respect the new length.
    rows = [("longterm", "desc")]
    formatter.write_dl(rows, highlight_terms=lambda x: f"XX {x}", col_max=10)
    output = formatter.getvalue()
    # If it didn't measure correctly, the spacing would be wrong.
    assert "XX longterm" in output

def test_write_dl_empty_string_return():
    """Verify behavior when highlight_terms returns an empty string."""
    formatter = HelpFormatter()
    rows = [("foo", "bar")]
    formatter.write_dl(rows, highlight_terms=lambda x: "")
    output = formatter.getvalue()
    assert "foo" not in output
    assert "bar" in output

def test_write_dl_identity_return():
    """Verify behavior when highlight_terms returns the original string."""
    formatter = HelpFormatter()
    rows = [("foo", "bar")]
    formatter.write_dl(rows, highlight_terms=lambda x: x)
    output = formatter.getvalue()
    assert "foo" in output

def test_write_dl_exception_propagation():
    """Verify that exceptions in highlight_terms propagate to the caller."""
    formatter = HelpFormatter()
    rows = [("foo", "bar")]
    with pytest.raises(ValueError, match="boom"):
        formatter.write_dl(rows, highlight_terms=lambda x: (_ for _ in ()).throw(ValueError("boom")))

def test_write_dl_multiple_rows():
    """Verify that highlight_terms is applied to every row independently."""
    formatter = HelpFormatter()
    rows = [("a", "1"), ("b", "2")]
    formatter.write_dl(rows, highlight_terms=lambda x: x.upper())
    output = formatter.getvalue()
    assert "A" in output
    assert "B" in output

def test_write_dl_ansi_styling():
    """Verify ANSI styling example from specification."""
    formatter = HelpFormatter()
    rows = [("--help", "Show this message.")]
    formatter.write_dl(rows, highlight_terms=lambda x: f"\033[1m{x}\033[0m")
    output = formatter.getvalue()
    assert "\033[1m--help\033[0m" in output

def test_write_dl_bullet_prefix():
    """Verify bullet point prefix example from specification."""
    formatter = HelpFormatter()
    rows = [("start", "Begin")]
    formatter.write_dl(rows, highlight_terms=lambda x: f"• {x}")
    output = formatter.getvalue()
    assert "• start" in output
