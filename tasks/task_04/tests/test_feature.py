import os
import pytest
import click
from click.decorators import pass_env_var
from click.testing import CliRunner

def test_pass_env_var_injection():
    """Verify that an existing environment variable is correctly injected."""
    os.environ["TEST_VAR"] = "hello"
    
    @click.command()
    @pass_env_var("TEST_VAR")
    def cli(test_var):
        click.echo(test_var)

    runner = CliRunner()
    result = runner.invoke(cli)
    assert result.exit_code == 0
    assert result.output.strip() == "hello"
    del os.environ["TEST_VAR"]

def test_pass_env_var_missing_raises_usage_error():
    """Verify that missing environment variable without default raises UsageError."""
    @click.command()
    @pass_env_var("MISSING_VAR")
    def cli(missing_var):
        click.echo(missing_var)

    runner = CliRunner()
    result = runner.invoke(cli)
    # CliRunner catches UsageError and exits with 2
    assert result.exit_code == 2

def test_pass_env_var_with_default():
    """Verify that default value is used when environment variable is missing."""
    @click.command()
    @pass_env_var("OPTIONAL_VAR", default="fallback")
    def cli(optional_var):
        click.echo(optional_var)

    runner = CliRunner()
    result = runner.invoke(cli)
    assert result.exit_code == 0
    assert result.output.strip() == "fallback"

def test_pass_env_var_empty_string_is_valid():
    """Verify that an empty string environment variable is treated as a valid value."""
    os.environ["EMPTY_VAR"] = ""
    
    @click.command()
    @pass_env_var("EMPTY_VAR", default="not-empty")
    def cli(empty_var):
        click.echo(f"val:{empty_var}:")

    runner = CliRunner()
    result = runner.invoke(cli)
    assert result.exit_code == 0
    assert result.output.strip() == "val::"
    del os.environ["EMPTY_VAR"]

def test_pass_env_var_show_default_in_help():
    """Verify that show_default=True includes the default in help output."""
    @click.command()
    @pass_env_var("PORT", default="8080", show_default=True)
    def cli(port):
        pass

    runner = CliRunner()
    result = runner.invoke(cli, ["--help"])
    assert result.exit_code == 0
    # The decorator should inject a hidden option or metadata to display in help
    assert "PORT" in result.output
    assert "8080" in result.output

def test_pass_env_var_precedence_over_args():
    """Verify that injected env var takes precedence if argument names collide."""
    os.environ["USER_ID"] = "env-val"
    
    @click.command()
    @click.option("--user-id")
    @pass_env_var("USER_ID")
    def cli(user_id):
        click.echo(user_id)

    runner = CliRunner()
    result = runner.invoke(cli, ["--user-id", "arg-val"])
    assert result.exit_code == 0
    assert result.output.strip() == "env-val"
    del os.environ["USER_ID"]

def test_pass_env_var_multiple_decorators():
    """Verify multiple pass_env_var decorators work together."""
    os.environ["A"] = "1"
    os.environ["B"] = "2"
    
    @click.command()
    @pass_env_var("A")
    @pass_env_var("B")
    def cli(a, b):
        click.echo(f"{a}{b}")

    runner = CliRunner()
    result = runner.invoke(cli)
    assert result.exit_code == 0
    assert result.output.strip() == "12"
    del os.environ["A"]
    del os.environ["B"]

def test_pass_env_var_with_context():
    """Verify compatibility with @click.pass_context."""
    os.environ["KEY"] = "val"
    
    @click.command()
    @click.pass_context
    @pass_env_var("KEY")
    def cli(ctx, key):
        assert isinstance(ctx, click.Context)
        click.echo(key)

    runner = CliRunner()
    result = runner.invoke(cli)
    assert result.exit_code == 0
    assert result.output.strip() == "val"
    del os.environ["KEY"]
