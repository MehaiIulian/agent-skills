# fastjsonx changelog

## 3.0.0

### Breaking changes

- `loads(text, strict=...)`: the default of `strict` flipped from `False` to `True`.
  Trailing commas, single-quoted strings and `NaN` literals now raise
  `fastjsonx.DecodeError` unless you pass `strict=False`.
- `dumps(obj, sort_keys=...)`: the `sort_keys` parameter was removed. Output keys
  now always keep insertion order; sort the mapping yourself before calling
  `dumps` if you need stable ordering.

### Other changes

- 20% faster decoding of large arrays.
- Python 3.9 support dropped; requires Python >= 3.10.

## 2.5.0

- Deprecated `dumps(sort_keys=...)` (emits `DeprecationWarning`); it will be removed in 3.0.0.
- New `loads(..., max_depth=...)` guard.

## 2.4.1

- Fixed a crash on empty input.
