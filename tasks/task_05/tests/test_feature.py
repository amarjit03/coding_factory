import pytest
import click
from click.testing import CliRunner

@click.command()
def hello():
    click.echo("Hello World")

@click.command()
def error_cmd():
    click.echo("Error occurred", err=True)

def test_assert_output_contains_success():
    runner = CliRunner()
    result = runner.invoke(hello)
    result.assert_output_contains("Hello World")

def test_assert_output_contains_case_insensitive():
    runner = CliRunner()
    result = runner.invoke(hello)
    result.assert_output_contains("hello world", case_sensitive=False)

def test_assert_output_contains_stderr():
    runner = CliRunner()
    result = runner.invoke(error_cmd)
    result.assert_output_contains("Error occurred")

def test_assert_output_contains_failure_raises_assertion_error():
    runner = CliRunner()
    result = runner.invoke(hello)
    with pytest.raises(AssertionError):
        result.assert_output_contains("Missing")

def test_assert_output_contains_unicode():
    @click.command()
    def unicode_cmd():
        click.echo("Héllö")
    
    runner = CliRunner()
    result = runner.invoke(unicode_cmd)
    result.assert_output_contains("Héllö")

def test_assert_output_contains_empty_string_always_true():
    runner = CliRunner()
    result = runner.invoke(hello)
    result.assert_output_contains("")

def test_assert_output_contains_empty_output_failure():
    @click.command()
    def empty():
        pass
    
    runner = CliRunner()
    result = runner.invoke(empty)
    with pytest.raises(AssertionError):
        result.assert_output_contains("something")

def test_assert_output_contains_case_sensitive_failure():
    runner = CliRunner()
    result = runner.invoke(hello)
    with pytest.raises(AssertionError):
        result.assert_output_contains("hello", case_sensitive=True)

def test_assert_output_contains_error_message_content():
    runner = CliRunner()
    result = runner.invoke(hello)
    with pytest.raises(AssertionError) as excinfo:
        result.assert_output_contains("Missing")
    
    msg = str(excinfo.value)
    assert "Missing" in msg
    assert "Hello World" in msg

def test_assert_output_contains_default_case_sensitive_behavior():
    """
    Verifies that the default value for case_sensitive is True.
    If the default were False, this test would pass on the broken mutant.
    """
    runner = CliRunner()
    result = runner.invoke(hello)
    # "hello" should NOT be found if case_sensitive defaults to True
    with pytest.raises(AssertionError):
        result.assert_output_contains("hello")

def test_assert_output_contains_explicit_case_sensitive_true():
    """
    Verifies that explicitly passing case_sensitive=True works correctly.
    """
    runner = CliRunner()
    result = runner.invoke(hello)
    # Should raise AssertionError because "hello" != "Hello"
    with pytest.raises(AssertionError):
        result.assert_output_contains("hello", case_sensitive=True)
