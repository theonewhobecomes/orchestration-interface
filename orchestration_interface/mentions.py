import re


def addressed_manager(text: str, aliases: list[str]) -> tuple[str | None, str]:
    match = re.match(r"^\s*@([A-Za-z0-9_-]+)(?=\s|:|$)\s*:?\s*(?P<body>.*)$", text, re.DOTALL)
    if match is None:
        return None, text

    addressed = match.group(1)
    canonical = next(
        (alias for alias in aliases if alias.lower() == addressed.lower()),
        None,
    )
    if canonical is None:
        return None, text

    return canonical, match.group("body").strip()
