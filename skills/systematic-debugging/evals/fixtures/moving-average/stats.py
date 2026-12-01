"""Simple statistics helpers."""


def moving_average(values, window):
    """Return the list of averages of each consecutive `window`-sized slice."""
    if window <= 0:
        raise ValueError("window must be positive")
    result = []
    for i in range(len(values) - window):
        chunk = values[i:i + window]
        result.append(sum(chunk) / window)
    return result
