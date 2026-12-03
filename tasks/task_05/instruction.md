# Feature: `Result.assert_output_contains`

The `Result` class in `click.testing` is extended to include a helper method for verifying command output. This method simplifies test assertions by providing a fluent interface to check for the presence of substrings within the combined output (stdout and stderr) of a command invocation.

## API Specification

### `click.testing.Result.assert_output_contains`

```python
def assert_output_contains(self, substring: str, case_sensitive: bool = True) -> None:
```

*   **`substring`** (`str`): The string to search for within the combined output of the command.
*   **`case_sensitive`** (`bool`, default `True`): If `True`, performs a case-sensitive search. If `False`, performs a case-insensitive search.
*   **Returns**: `None`.
*   **Raises**: `AssertionError` if the `substring` is not found in the combined output.

### Behavior and Constraints

1.  **Combined Output**: The search is performed against the combined output of the command (equivalent to `self.output()`), which includes both `stdout` and `stderr`.
2.  **Error Message**: If the assertion fails, the raised `AssertionError` must contain a descriptive message stating that the substring was not found, the expected substring, and the full content of the actual output.
3.  **Empty Output**: If the command produced no output, the method raises `AssertionError` unless the `substring` is an empty string (which is always considered "contained").
4.  **Unicode**: The method must correctly handle Unicode characters in both the `substring` and the `Result` output.
5.  **Backward Compatibility**: This is a non-breaking addition. Existing `Result` objects and their existing methods (`output()`, `stdout()`, `stderr()`) remain unchanged.

---

## Usage Examples

### 1. Basic Usage
Verifying that a success message appears in the output.

```python
from click.testing import CliRunner
from my_app import cli

runner = CliRunner()
result = runner.invoke(cli, ["--version"])

# Asserts that "v1.0.0" is present in the output
result.assert_output_contains("v1.0.0")
```

### 2. Case-Insensitive Search
Verifying output regardless of casing.

```python
result = runner.invoke(cli, ["--help"])

# Asserts that "usage" is present, ignoring case (e.g., matches "Usage:")
result.assert_output_contains("usage", case_sensitive=False)
```

### 3. Handling Errors
If the assertion fails, the error message provides context.

```python
result = runner.invoke(cli, ["invalid-command"])

# This will raise AssertionError: 
# "Expected 'Success' not found in output: 'Error: Unknown command'"
result.assert_output_contains("Success")
```
