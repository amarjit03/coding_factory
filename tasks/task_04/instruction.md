# Feature Specification: `@pass_env_var`

The `@pass_env_var` decorator provides a mechanism to inject environment variables directly into a Click command callback. This reduces boilerplate code for commands that rely on external environment configuration.

## API Contract

```python
def pass_env_var(
    var_name: str, 
    *, 
    default: t.Any = None, 
    show_default: bool = False
) -> t.Callable[[t.Callable[..., R]], t.Callable[..., R]]:
```

### Parameters
*   **`var_name`**: The name of the environment variable to retrieve (e.g., `"API_KEY"`).
*   **`default`**: The value to inject if the environment variable is not set. Defaults to `None`.
*   **`show_default`**: If `True`, the default value is included in the command's help text.

### Behavior and Error Handling
1.  **Injection**: The retrieved value is passed as a keyword argument to the decorated function. The argument name in the function signature must match the `var_name` provided to the decorator.
2.  **Missing Values**: 
    *   If the environment variable is missing and `default` is `None`, the decorator raises `click.UsageError`.
    *   If the environment variable is missing and a `default` is provided, the `default` value is injected.
3.  **Empty Strings**: An environment variable set to an empty string (`""`) is treated as a valid value and is injected as such; it is not considered "missing."
4.  **Collisions**: If the decorated function already defines a parameter with the same name as `var_name`, the value injected by `@pass_env_var` will take precedence.

## Usage Examples

### 1. Required Environment Variable
If `API_KEY` is not set in the environment, this command will raise a `click.UsageError`.

```python
import click
import os

@click.command()
@click.pass_env_var("API_KEY")
def connect(api_key):
    click.echo(f"Connecting with key: {api_key}")

# Usage:
# $ API_KEY=secret123 python app.py  -> Output: Connecting with key: secret123
# $ python app.py                    -> Raises click.UsageError
```

### 2. Environment Variable with Default
If `DEBUG` is not set, the function receives `False`.

```python
@click.command()
@click.pass_env_var("DEBUG", default=False)
def run(debug):
    if debug:
        click.echo("Debug mode enabled")
```

### 3. Using `show_default`
The default value will appear in the generated help output for the command.

```python
@click.command()
@click.pass_env_var("PORT", default="8080", show_default=True)
def start(port):
    click.echo(f"Starting on port {port}")

# Usage:
# $ python app.py --help
# Output includes: --port [default: 8080]
```

## Backward Compatibility
This feature is additive. Existing decorators (`@pass_context`, `@pass_obj`, etc.) remain fully functional and unchanged. The implementation of `@pass_env_var` must not interfere with the standard argument parsing or context passing mechanisms of Click.
