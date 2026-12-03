# Feature Specification: Dynamic Definition List Highlighting

This document defines the addition of the `highlight_terms` parameter to the `HelpFormatter.write_dl` method in `click.formatting`.

## Overview
The `HelpFormatter.write_dl` method is used to format definition lists (typically option flags and their descriptions). The `highlight_terms` parameter allows for the dynamic transformation of definition terms (the first element of each tuple in `rows`) before they are measured and written to the buffer. This is intended for applying ANSI styling or other visual markers to terms.

## Public API Contract

### `HelpFormatter.write_dl`
```python
def write_dl(
    self, 
    rows: cabc.Iterable[tuple[str, str]], 
    col_max: int = 30, 
    col_spacing: int = 2, 
    highlight_terms: cabc.Callable[[str], str] | None = None
) -> None
```

*   **`rows`**: An iterable of `(term, description)` tuples.
*   **`col_max`**: The maximum width of the term column.
*   **`col_spacing`**: The number of spaces between the term column and the description column.
*   **`highlight_terms`**: A callable that accepts a `str` (the term) and returns a `str` (the transformed term). If `None` (default), no transformation is applied.

### Behavior and Edge Cases
1.  **Transformation Timing**: The `highlight_terms` function is applied to each term *before* column width calculations are performed. The resulting string is used for both layout measurement and final output.
2.  **Default Behavior**: If `highlight_terms` is `None`, the method behaves exactly as in previous versions.
3.  **Empty/Identity Returns**: If `highlight_terms` returns an empty string or the original string, the formatter proceeds using that value.
4.  **Column Constraints**: If the transformed term length exceeds `col_max`, the formatter follows existing `click` wrapping logic for definition lists.
5.  **Exception Handling**: If `highlight_terms` raises an exception, the exception is not caught by `write_dl` and will propagate to the caller.

## Usage Examples

### Example 1: Applying ANSI Bold Styling
```python
from click.formatting import HelpFormatter

formatter = HelpFormatter()
# Highlight terms by wrapping them in ANSI bold codes
def bold(text: str) -> str:
    return f"\033[1m{text}\033[0m"

rows = [("--help", "Show this message and exit."), ("--version", "Show the version.")]
formatter.write_dl(rows, highlight_terms=bold)
# Output will contain bolded terms: "\033[1m--help\033[0m"
```

### Example 2: Prefixing Terms
```python
from click.formatting import HelpFormatter

formatter = HelpFormatter()
# Prefix terms with a bullet point
def bullet(text: str) -> str:
    return f"• {text}"

rows = [("start", "Begin process"), ("stop", "Halt process")]
formatter.write_dl(rows, highlight_terms=bullet)
# Output will display terms as "• start" and "• stop"
```

### Example 3: No Highlighting (Default)
```python
from click.formatting import HelpFormatter

formatter = HelpFormatter()
rows = [("key", "value")]
# No highlight_terms provided; standard behavior
formatter.write_dl(rows)
# Output remains unchanged from previous versions
```
