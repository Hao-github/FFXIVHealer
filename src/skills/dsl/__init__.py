"""Healing DSL package; shared conversion between external seconds and internal milliseconds."""

def ms(seconds):
    """Convert external seconds to integer milliseconds."""
    return round(seconds * 1000)
