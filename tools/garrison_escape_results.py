"""Checks for finished garrison results and their separate escape lists."""


def split_normal_escape_count(result: dict) -> int | None:
    """An exact combined count proves how many escapes were ordinary enemies."""
    normal, tokens = result.get('escapedIds'), result.get('escapedTokenIds')
    escaped = result.get('escaped')
    if (result.get('finished') is not True or type(escaped) is not int
            or not isinstance(normal, list) or not isinstance(tokens, list) or not tokens):
        return None
    ids = normal + tokens
    if len(ids) == escaped and all(type(item) is int and item > 0 for item in ids) and len(set(ids)) == escaped:
        return len(normal)
    return None


def retain_complete_escape_lists(prior: dict, merged: dict) -> dict:
    """Preserve an exact finish when a later observation only clears instances."""
    escaped = merged.get('escaped')
    normal = prior.get('escapedIds')
    if (prior.get('finished') is not True or type(escaped) is not int
            or prior.get('escaped') != escaped or not isinstance(normal, list)):
        return merged
    if split_normal_escape_count(prior) is not None:
        tokens = prior['escapedTokenIds']
        later_tokens = merged.get('escapedTokenIds')
        if _subset(later_tokens, tokens) and _subset(merged.get('escapedIds'), normal):
            return {**merged, 'escapedIds': normal, 'escapedTokenIds': tokens}
    elif (len(normal) == escaped and _subset(merged.get('escapedIds'), normal)
          and len(merged['escapedIds']) < len(normal)):
        return {**merged, 'escapedIds': normal}
    return merged


def _subset(candidate: object, known: list) -> bool:
    return (isinstance(candidate, list) and all(type(item) is int for item in candidate)
            and all(type(item) is int for item in known) and set(candidate) <= set(known))
