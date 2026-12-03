import re
import pytest
import click
from click.types import RegexMatch
from click.testing import CliRunner

def test_regex_match_basic_success():
    """Test that RegexMatch validates correctly with a simple pattern."""
    validator = RegexMatch(r'[a-z]{3}')
    assert validator.convert("abc", None, None) == "abc"

def test_regex_match_basic_failure():
    """Test that RegexMatch raises BadParameter on mismatch."""
    validator = RegexMatch(r'[a-z]{3}')
    with pytest.raises(click.BadParameter):
        validator.convert("abcd", None, None)

def test_regex_match_custom_message():
    """Test that custom error message with {value} placeholder is used."""
    validator = RegexMatch(r'\d{3}', message="Value '{value}' is invalid.")
    with pytest.raises(click.BadParameter) as exc:
        validator.convert("12", None, None)
    assert "Value '12' is invalid." in str(exc.value)

def test_regex_match_case_insensitive():
    """Test case_insensitive flag works."""
    validator = RegexMatch(r'abc', case_sensitive=False)
    assert validator.convert("ABC", None, None) == "ABC"
    with pytest.raises(click.BadParameter):
        validator.convert("DEF", None, None)

def test_regex_match_precompiled_pattern():
    """Test that RegexMatch accepts a pre-compiled re.Pattern."""
    pattern = re.compile(r'\d+')
    validator = RegexMatch(pattern)
    assert validator.convert("123", None, None) == "123"

def test_regex_match_fullmatch_enforcement():
    """Test that RegexMatch enforces fullmatch (partial match should fail)."""
    validator = RegexMatch(r'\d{3}')
    # '1234' is not a full match for '\d{3}'
    with pytest.raises(click.BadParameter):
        validator.convert("1234", None, None)

def test_regex_match_empty_input():
    """Test that empty input fails if not allowed by pattern."""
    validator = RegexMatch(r'\d+')
    with pytest.raises(click.BadParameter):
        validator.convert("", None, None)

def test_regex_match_cli_integration():
    """Test RegexMatch integration within a Click command."""
    @click.command()
    @click.option('--code', type=RegexMatch(r'A\d'))
    def cli(code):
        click.echo(f"Success: {code}")

    runner = CliRunner()
    result = runner.invoke(cli, ['--code', 'A1'])
    assert result.exit_code == 0
    assert "Success: A1" in result.output

    result_fail = runner.invoke(cli, ['--code', 'B2'])
    assert result_fail.exit_code == 2
    assert "Invalid format" in result_fail.output
