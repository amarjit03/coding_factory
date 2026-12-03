# Feature Specification: Centralized ANSI Styling

This feature introduces a theme-based styling system to `click.termui`, allowing developers to define reusable style configurations and apply them consistently across CLI applications.

## New Public API

### `theme_style(name: str, message: t.Any, styles: dict[str, dict[str, t.Any]], **override_styles) -> str`
Wraps a message in ANSI codes based on a predefined theme.

- **`name`**: The key to look up in the `styles` dictionary.
- **`message`**: The content to style. Non-string inputs are converted to strings via `str()`.
- **`styles`**: A dictionary where keys are theme names and values are dictionaries of `click.style` keyword arguments (e.g., `{'fg': 'red', 'bold': True}`).
- **`**override_styles`**: Additional style arguments that merge with and override the theme definition.
- **Returns**: A string containing the ANSI-wrapped message.
- **Behavior**: If `name` is not found in `styles`, the message is returned unstyled.

### `secho_styled(name: str, message: t.Any, styles: dict[str, dict[str, t.Any]], file: t.IO[t.AnyStr] | None = None, nl: bool = True, err: bool = False, color: bool | None = None, **override_styles) -> None`
Prints a styled message to the terminal using a theme.

- **`name`, `message`, `styles`, `**override_styles`**: Same as `theme_style`.
- **`file`, `nl`, `err`, `color`**: Standard `click.secho` parameters.
- **Behavior**:
    - If `color` is `False`, the theme and overrides are ignored, and the message is printed as plain text.
    - If `name` is not found in `styles`, the message is printed without theme styling (but still respects `override_styles`).
    - If `styles` is empty, the message is printed as plain text.

## Usage Examples

### 1. Basic Theme Usage
```python
my_theme = {
    "error": {"fg": "red", "bold": True},
    "success": {"fg": "green"}
}

# Prints "Operation failed!" in bold red
secho_styled("error", "Operation failed!", my_theme)
```

### 2. Merging Overrides
```python
# Prints "Warning!" in yellow (from theme) but underlined (from override)
secho_styled("warning", "Warning!", my_theme, underline=True)
```

### 3. Graceful Degradation
```python
# Prints "Hello" as plain text because "unknown" is not in the theme
secho_styled("unknown", "Hello", my_theme)

# Prints "123" as plain text (non-string input handled)
theme_style("missing", 123, {})
```

## Implementation Requirements
- **Backward Compatibility**: Existing `secho` functionality must remain unchanged.
- **Error Handling**: Do not raise `KeyError` if a theme name is missing. Fall back to unstyled text or provided `**override_styles`.
- **Type Safety**: Ensure `message` is cast to `str` before processing.
- **Color Logic**: If `color=False` is passed to `secho_styled`, the output must be plain text regardless of the theme definition.
