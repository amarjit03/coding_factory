# Feature Specification: `RegexMatch` ParamType

The `RegexMatch` class is a new `ParamType` implementation for `click` that validates input strings against a regular expression. It ensures that inputs conform to specific patterns, providing a robust mechanism for strict input validation.

## Public API

### `class RegexMatch(StringParamType)`

#### Constructor
```python
def __init__(
    self, 
    pattern: str | re.Pattern[str], 
    message: str | None = None, 
    case_sensitive: bool = True
) -> None
```

*   **`pattern`**: A string representing the regex pattern or a pre-compiled `re.Pattern` object.
*   **`message`**: An optional custom error message to display if validation fails. If provided, the string may contain a `{value}` placeholder, which will be replaced by the actual input provided by the user.
*   **`case_sensitive`**: A boolean indicating whether the regex match should be case-sensitive. Defaults to `True`.

#### Behavior
*   **Validation**: The `convert` method attempts to match the input against the provided pattern. The match is performed using `re.fullmatch` to ensure the entire input string conforms to the pattern.
*   **Error Handling**: If the input does not match the pattern, the method raises `click.BadParameter`.
    *   If `message` is provided, it uses that string (formatted with the input value).
    *   If `message` is `None`, it defaults to `'Invalid format'`.
*   **Case Sensitivity**: If `case_sensitive` is `False`, the `re.IGNORECASE` flag is applied to the regex matching process.

## Usage Examples

### 1. Basic Pattern Validation
Validates that an input is a simple alphanumeric string of 3-5 characters.

```python
import click
from click.types import RegexMatch

# Usage in a command
@click.command()
@click.option('--code', type=RegexMatch(r'[a-zA-Z0-9]{3,5}'))
def cli(code):
    click.echo(f"Code: {code}")

# Input 'abc1' -> Success
# Input 'ab'   -> Raises click.BadParameter: 'Invalid format'
```

### 2. Custom Error Message
Uses a custom message with the `{value}` placeholder.

```python
# Custom message
type_validator = RegexMatch(r'\d{4}', message="Value '{value}' is not a 4-digit year.")

@click.command()
@click.option('--year', type=type_validator)
def cli(year):
    click.echo(f"Year: {year}")

# Input '202' -> Raises click.BadParameter: "Value '202' is not a 4-digit year."
```

### 3. Case-Insensitive Matching
Matches hex color codes regardless of case.

```python
# Case-insensitive hex validator
hex_type = RegexMatch(r'#[0-9a-f]{6}', case_sensitive=False)

@click.command()
@click.option('--color', type=hex_type)
def cli(color):
    click.echo(f"Color: {color}")

# Input '#FFFFFF' -> Success
# Input '#ffffff' -> Success
```

## Edge Cases
*   **Empty Input**: If the input string is empty and the regex pattern does not explicitly allow empty strings (e.g., `r'.*'`), validation will fail and raise `click.BadParameter`.
*   **Pre-compiled Regex**: If a `re.Pattern` object is passed, the `case_sensitive` argument is ignored, as the flags are already baked into the compiled object.
*   **Partial Matching**: The implementation uses `re.fullmatch`. If a user provides a pattern that only matches a portion of the string (e.g., `r'\d+'`), the validation will fail unless the input consists *entirely* of digits.
