"""Parse page range expressions such as ``1,3,5-8``."""
def parse_page_range(range_str: str, total_pages: int) -> list[int]:
    """
    Converts '1,3,5-8' to [1,3,5,6,7,8] (1-indexed, user-facing)
    Ignores out-of-range pages silently filtered by caller.
    """
    pages = set()
    parts = range_str.replace(" ", "").split(",")
    
    for part in parts:
        if not part:
            continue
        if "-" in part:
            start, end = part.split("-")
            pages.update(range(int(start), int(end) + 1))
        else:
            pages.add(int(part))
    
    valid_pages = sorted([p for p in pages if 1 <= p <= total_pages])
    invalid_pages = sorted([p for p in pages if p < 1 or p > total_pages])
    
    return valid_pages, invalid_pages