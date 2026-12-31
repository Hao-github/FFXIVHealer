import re


def str_to_timestamp(raw_time: str) -> float:
    match = re.fullmatch(r"(-?)(\d+):(\d+(?:\.\d+)?)", raw_time.strip())
    if not match:
        raise ValueError(f"Invalid time format: {raw_time}")
    negative, minutes, seconds = match.groups()
    total_seconds = int(minutes) * 60 + float(seconds)
    return -total_seconds if negative else total_seconds
